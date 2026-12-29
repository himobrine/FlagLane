#!/usr/bin/env python3
"""External scheduler for CTF lanes (timebox, direction quota, cooldown/retry).

State lives in a JSON file (default work/scheduler/state.json). The scheduler
drives an opaque shell command per task; callers typically put `opencode run
--session ...` or a wrapper script there. No network access is required by the
scheduler itself.

Usage:
    python3 scripts/ctf_scheduler.py enqueue --solve demo --direction web \
        --kind hypothesis --lane 1 --command 'sleep 1; echo ok'
    python3 scripts/ctf_scheduler.py run --once
    python3 scripts/ctf_scheduler.py run
    python3 scripts/ctf_scheduler.py status [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ctf_common import ROOT, load_config, parse_iso, read_json, resolve_solve, write_json  # noqa: E402
import events as events_mod  # noqa: E402
import model_probe  # noqa: E402

DEFAULT_SCHEDULER = {
    "max_lanes_total": 4,
    "max_hypothesis_lanes": 3,
    "default_task_timeout_min": 20,
    "default_lane_timeout_min": 3,
    "max_retries": 1,
    "cooldown_seconds": 60,
    "default_direction_quota": 2,
    "direction_quota": {
        "web": 2,
        "pwn": 2,
        "reverse": 2,
        "crypto": 2,
        "forensics": 2,
        "misc": 2,
    },
    "poll_seconds": 0.2,
    "command_template": "",
}

RATE_LIMIT_RE = re.compile(r"(?i)(rate[- ]?limit|too many requests|\b429\b)")
RETRY_AFTER_RE = re.compile(r"(?i)retry[-_ ]?after\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)")


def _iso(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts if ts is not None else time.time()).astimezone()
    return dt.isoformat(timespec="seconds")


class _ProcHandle:
    def __init__(self, proc: subprocess.Popen, log_fh):
        self.proc = proc
        self.log_fh = log_fh
        self.pid = proc.pid


class _AdoptedHandle:
    """Handle for a task started by an earlier scheduler process (pid persisted)."""

    def __init__(self, pid: int):
        self.pid = int(pid)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (TypeError, ValueError, OSError):
        return False


class SubprocessRunner:
    """Start one shell command per task and poll/terminate it."""

    def __init__(self, cwd: Path | None = None):
        self.cwd = str(cwd or ROOT)

    def start(self, task: dict, command: str, log_path: Path):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        fh = log_path.open("ab")
        try:
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=self.cwd,
                stdout=fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except Exception:
            fh.close()
            raise
        return _ProcHandle(proc, fh)

    def poll(self, handle) -> int | None:
        if isinstance(handle, _AdoptedHandle):
            # The original process is gone; its exit code is unavailable.
            return None if _pid_alive(handle.pid) else 0
        return handle.proc.poll()

    def adopt(self, pid: int):
        return _AdoptedHandle(pid)

    def stop(self, handle) -> None:
        if isinstance(handle, _AdoptedHandle):
            try:
                os.killpg(os.getpgid(handle.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                try:
                    os.kill(handle.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            return
        proc = handle.proc
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass

    def cleanup(self, handle) -> None:
        if isinstance(handle, _AdoptedHandle):
            return
        try:
            if not handle.log_fh.closed:
                handle.log_fh.close()
        except Exception:
            pass


class Scheduler:
    def __init__(
        self,
        state_path: Path,
        config: dict | None = None,
        runner=None,
        clock=None,
        sleep=None,
        log_dir: Path | None = None,
    ):
        self.state_path = Path(state_path).expanduser().resolve()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        full = load_config()
        self.cfg = {**DEFAULT_SCHEDULER, **(full.get("scheduler") or {})}
        if config:
            self.cfg.update(config)
        self.model_pool = model_probe.ModelPool.from_config(full.get("model_probe") or {})
        self.runner = runner or SubprocessRunner(ROOT)
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self.log_dir = Path(log_dir) if log_dir else self.state_path.parent / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.state = self._load()
        self.handles: dict[str, object] = {}

    # ---- persistence -------------------------------------------------
    def _load(self) -> dict:
        if self.state_path.is_file():
            try:
                data = read_json(self.state_path)
                if isinstance(data, dict) and isinstance(data.get("tasks"), list):
                    data.setdefault("next_id", len(data["tasks"]) + 1)
                    return data
            except Exception:
                pass
        return {"version": 1, "next_id": 1, "tasks": []}

    def save(self) -> None:
        write_json(self.state_path, self.state)

    # ---- helpers -----------------------------------------------------
    def _task(self, task_id: str) -> dict | None:
        for t in self.state["tasks"]:
            if t.get("id") == task_id:
                return t
        return None

    def _solve_dir(self, task: dict) -> Path:
        raw = task.get("solve_dir") or resolve_solve(task.get("solve", ""))
        return Path(raw)

    def _decision(self, task: dict, action: str, note: str = "") -> None:
        solve_dir = self._solve_dir(task)
        if not solve_dir.is_dir():
            return
        state_dir = solve_dir / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        path = state_dir / "decisions.md"
        created = parse_iso(task.get("created_at") or "")
        elapsed = 0
        if created is not None:
            now_dt = datetime.fromtimestamp(self.clock()).astimezone()
            elapsed = max(0, int((now_dt - created).total_seconds() // 60))
        line = (
            f"- {_iso(self.clock())} t+{elapsed}m action={action} "
            f"task={task.get('id')} direction={task.get('direction')} "
            f"rule=scheduler note={note}\n"
        )
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)

    def _emit(self, task: dict, event: str, payload: dict | None = None, status: str = "ok") -> None:
        solve_dir = self._solve_dir(task)
        if not solve_dir.is_dir():
            return
        try:
            events_mod.emit_event(
                solve_dir,
                event,
                actor="scheduler",
                payload={
                    "task": task.get("id"),
                    "direction": task.get("direction"),
                    **(payload or {}),
                },
                status=status,
                task_id=task.get("task_id") or solve_dir.name,
                now=_iso(self.clock()),
            )
        except Exception as exc:  # event logging must never kill the scheduler
            print(f"[WARN] event emit failed ({event}): {exc}", file=sys.stderr)

    def _read_log_tail(self, task: dict, limit: int = 4000) -> str:
        log = task.get("log")
        if not log:
            return ""
        p = Path(log)
        if not p.is_file():
            return ""
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return text[-limit:]

    def _quota(self, direction: str) -> int:
        quotas = self.cfg.get("direction_quota") or {}
        return int(quotas.get(direction, self.cfg.get("default_direction_quota", 2)))

    @staticmethod
    def _render_command(template: str, task: dict) -> str:
        if not template:
            return ""
        fields = {
            "task_id": task.get("id", ""),
            "solve": task.get("solve", ""),
            "solve_dir": task.get("solve_dir") or "",
            "direction": task.get("direction", ""),
            "lane": task.get("lane", ""),
            "model": task.get("model") or "",
            "hypothesis": task.get("hypothesis", ""),
        }
        out = template
        for key, value in fields.items():
            out = out.replace("{" + key + "}", str(value))
        return out

    @staticmethod
    def _direction_name(task: dict) -> str:
        return str(task.get("direction") or "misc").lower()

    # ---- enqueue -----------------------------------------------------
    def enqueue(
        self,
        solve: str,
        direction: str,
        kind: str = "hypothesis",
        lane: int = 1,
        hypothesis: str = "",
        command: str | None = None,
        timeout_seconds: float | None = None,
        priority: int = 0,
        model: str | None = None,
        max_retries: int | None = None,
        solve_dir: str | None = None,
    ) -> dict:
        n = int(self.state.get("next_id", 1))
        task_id = f"t-{n:04d}"
        self.state["next_id"] = n + 1
        if timeout_seconds is None:
            minute_key = (
                "default_lane_timeout_min"
                if kind in ("hypothesis", "tool", "triage")
                else "default_task_timeout_min"
            )
            timeout_seconds = float(self.cfg.get(minute_key, 3 if minute_key.endswith("lane_timeout_min") else 20)) * 60
        resolved_dir = solve_dir or str(resolve_solve(solve))
        template = command if command is not None else self._rendered_default()
        task = {
            "id": task_id,
            "task_id": task_id,
            "solve": solve,
            "solve_dir": resolved_dir,
            "direction": direction,
            "kind": kind,
            "lane": int(lane),
            "hypothesis": hypothesis,
            "command": template,
            "timeout_seconds": float(timeout_seconds),
            "priority": int(priority),
            "model": model,
            "max_retries": int(self.cfg.get("max_retries", 1) if max_retries is None else max_retries),
            "attempts": 0,
            "status": "queued",
            "reason": None,
            "pid": None,
            "returncode": None,
            "log": None,
            "created_at": _iso(self.clock()),
            "started_at": None,
            "started_epoch": None,
            "ended_at": None,
            "cooldown_until": None,
        }
        self.state["tasks"].append(task)
        self.save()
        self._decision(task, "enqueue", f"kind={kind} lane={lane}")
        self._emit(task, "enqueue", {"kind": kind, "lane": lane})
        return task

    def _rendered_default(self) -> str:
        return str(self.cfg.get("command_template") or "")

    # ---- state machine ----------------------------------------------
    def _recover_orphans(self) -> None:
        for task in self.state["tasks"]:
            if task.get("status") == "running" and task.get("id") not in self.handles:
                pid = task.get("pid")
                if pid and _pid_alive(int(pid)) and hasattr(self.runner, "adopt"):
                    self.handles[task["id"]] = self.runner.adopt(int(pid))
                    continue
                task["status"] = "failed"
                task["reason"] = "orphaned"
                task["ended_at"] = _iso(self.clock())
                task["pid"] = None
                self._decision(task, "failed", "orphaned running task")
                self._emit(task, "error", {"reason": "orphaned"}, status="error")

    def tick(self) -> None:
        now = float(self.clock())
        self._finish_running(now)
        self._expire_cooldowns(now)
        self._start_queued(now)
        self.save()

    def _finish_running(self, now: float) -> None:
        for task in list(self.state["tasks"]):
            tid = task.get("id")
            if task.get("status") != "running":
                continue
            handle = self.handles.get(tid)
            if handle is None:
                continue  # recovered elsewhere
            rc = self.runner.poll(handle)
            if rc is None:
                started = task.get("started_epoch")
                timeout = float(task.get("timeout_seconds") or 0)
                if started is not None and timeout > 0 and now - float(started) >= timeout:
                    self.runner.stop(handle)
                    self.runner.cleanup(handle)
                    self.handles.pop(tid, None)
                    task["status"] = "parked"
                    task["reason"] = "timeout"
                    task["ended_at"] = _iso(now)
                    task["pid"] = None
                    self._decision(task, "park", "timeout")
                    self._emit(task, "timeout", {"seconds": timeout}, status="error")
                continue

            self.runner.cleanup(handle)
            self.handles.pop(tid, None)
            task["returncode"] = int(rc)
            task["ended_at"] = _iso(now)
            task["pid"] = None
            tail = self._read_log_tail(task)

            if int(rc) == 0:
                task["status"] = "done"
                task["reason"] = None
                self._decision(task, "lane_done", "exit=0")
                self._emit(task, "tool_done", {"returncode": 0, "kind": task.get("kind")})
                continue

            rate_limited = int(rc) == 429 or bool(RATE_LIMIT_RE.search(tail))
            if rate_limited:
                delay = None
                m = RETRY_AFTER_RE.search(tail)
                if m:
                    delay = float(m.group(1))
                model = task.get("model")
                if model:
                    try:
                        delay = self.model_pool.mark_rate_limited(model, now=now, retry_after=delay)
                        # store absolute until (mark_rate_limited returns until)
                        delay = max(0.0, float(delay) - now)
                    except Exception:
                        pass
                    if self.model_pool.candidates:
                        nxt = self.model_pool.next_available(now)
                        if nxt and nxt != model:
                            task["model"] = nxt
                            self._decision(task, "model_switch", f"{model} -> {nxt}")
                if delay is None:
                    base = float(self.cfg.get("cooldown_seconds", 60))
                    delay = base * (2 ** max(0, int(task.get("attempts", 1)) - 1))
                if int(task.get("attempts", 0)) <= int(task.get("max_retries", 0)):
                    task["status"] = "cooldown"
                    task["reason"] = "rate_limit"
                    task["cooldown_until"] = now + max(0.0, float(delay))
                    self._decision(task, "rate_limit", f"cooldown={int(max(0.0, float(delay)))}s")
                    self._emit(task, "rate_limit", {"cooldown_seconds": max(0.0, float(delay))}, status="error")
                else:
                    task["status"] = "failed"
                    task["reason"] = "rate_limit"
                    self._decision(task, "failed", "rate_limit retries exhausted")
                    self._emit(task, "rate_limit", {"retries_exhausted": True}, status="error")
                continue

            if int(task.get("attempts", 0)) <= int(task.get("max_retries", 0)):
                task["status"] = "queued"
                task["reason"] = f"retry_exit_{rc}"
                self._decision(task, "retry", f"exit={rc}")
                self._emit(task, "error", {"returncode": int(rc), "retry": True}, status="error")
            else:
                task["status"] = "failed"
                task["reason"] = f"exit_{rc}"
                self._decision(task, "failed", f"exit={rc}")
                self._emit(task, "error", {"returncode": int(rc)}, status="error")

    def _expire_cooldowns(self, now: float) -> None:
        for task in self.state["tasks"]:
            if task.get("status") != "cooldown":
                continue
            until = task.get("cooldown_until")
            if until is None or float(until) <= now:
                task["status"] = "queued"
                task["cooldown_until"] = None
                task["reason"] = None
                self._decision(task, "cooldown_end", "")
                self._emit(task, "cooldown_end", {})

    def _start_queued(self, now: float) -> None:
        running = [t for t in self.state["tasks"] if t.get("status") == "running"]
        total = len(running)
        hyp = sum(1 for t in running if t.get("kind") == "hypothesis")
        dir_counts: dict[str, int] = {}
        for t in running:
            key = self._direction_name(t)
            dir_counts[key] = dir_counts.get(key, 0) + 1

        max_total = int(self.cfg.get("max_lanes_total", 4))
        max_hyp = int(self.cfg.get("max_hypothesis_lanes", 3))

        queued = [t for t in self.state["tasks"] if t.get("status") == "queued"]
        queued.sort(key=lambda t: (-int(t.get("priority", 0)), str(t.get("created_at", "")), str(t.get("id", ""))))

        for task in queued:
            if total >= max_total:
                break
            if task.get("kind") == "hypothesis" and hyp >= max_hyp:
                continue
            direction = self._direction_name(task)
            if dir_counts.get(direction, 0) >= self._quota(direction):
                continue
            if int(task.get("attempts", 0)) > int(task.get("max_retries", 0)):
                task["status"] = "failed"
                task["reason"] = "retries_exhausted"
                task["ended_at"] = _iso(now)
                self._decision(task, "failed", "retries exhausted")
                self._emit(task, "error", {"reason": "retries_exhausted"}, status="error")
                continue

            model = task.get("model")
            if model and self.model_pool.candidates and not self.model_pool.is_available(model, now):
                nxt = self.model_pool.next_available(now)
                if not nxt:
                    continue
                task["model"] = nxt
                self._decision(task, "model_switch", f"{model} -> {nxt}")

            cmd = self._render_command(task.get("command") or "", task)
            if not cmd:
                task["status"] = "failed"
                task["reason"] = "no_command"
                task["ended_at"] = _iso(now)
                self._decision(task, "failed", "no command")
                self._emit(task, "error", {"reason": "no_command"}, status="error")
                continue

            log_path = self.log_dir / f"{task['id']}.log"
            task["log"] = str(log_path)
            try:
                handle = self.runner.start(task, cmd, log_path)
            except Exception as exc:
                task["status"] = "failed"
                task["reason"] = f"spawn_error:{exc}"
                task["ended_at"] = _iso(now)
                self._decision(task, "failed", f"spawn error: {exc}")
                self._emit(task, "error", {"reason": "spawn_error"}, status="error")
                continue

            self.handles[task["id"]] = handle
            task["status"] = "running"
            task["reason"] = None
            task["started_at"] = _iso(now)
            task["started_epoch"] = now
            task["attempts"] = int(task.get("attempts", 0)) + 1
            task["pid"] = getattr(handle, "pid", None)
            total += 1
            dir_counts[direction] = dir_counts.get(direction, 0) + 1
            if task.get("kind") == "hypothesis":
                hyp += 1
            self._decision(task, "lane_start", f"attempt={task['attempts']} model={task.get('model') or '-'}")
            self._emit(task, "lane_start", {"attempt": task["attempts"], "model": task.get("model")})

    def run_loop(
        self,
        once: bool = False,
        max_seconds: float | None = None,
        poll_seconds: float | None = None,
    ) -> None:
        self._recover_orphans()
        start = float(self.clock())
        interval = float(poll_seconds if poll_seconds is not None else self.cfg.get("poll_seconds", 0.2))
        while True:
            self.tick()
            if once:
                break
            active = any(t.get("status") in ("running", "cooldown", "queued") for t in self.state["tasks"])
            if not active:
                break
            if max_seconds is not None and float(self.clock()) - start >= max_seconds:
                break
            self.sleep(interval)


def _default_state_path() -> Path:
    env = os.environ.get("CTF_SCHEDULER_STATE")
    if env:
        return Path(env).expanduser().resolve()
    return ROOT / "work" / "scheduler" / "state.json"


def _cmd_enqueue(args) -> int:
    sched = Scheduler(args.state)
    task = sched.enqueue(
        solve=args.solve,
        direction=args.direction,
        kind=args.kind,
        lane=args.lane,
        hypothesis=args.hypothesis,
        command=args.command,
        timeout_seconds=args.timeout_min * 60 if args.timeout_min is not None else None,
        priority=args.priority,
        model=args.model,
        max_retries=args.max_retries,
        solve_dir=args.solve_dir,
    )
    print(json.dumps(task, ensure_ascii=False, indent=2))
    return 0


def _cmd_run(args) -> int:
    sched = Scheduler(args.state)
    sched.run_loop(once=args.once, max_seconds=args.max_seconds, poll_seconds=args.poll)
    return 0


def _cmd_status(args) -> int:
    sched = Scheduler(args.state)
    tasks = sched.state["tasks"]
    if args.json:
        print(json.dumps({"state_path": str(sched.state_path), "tasks": tasks}, ensure_ascii=False, indent=2))
        return 0
    if not tasks:
        print("（队列为空）")
        return 0
    for t in tasks:
        print(
            f"{t.get('id')}\t{t.get('status')}\t{t.get('direction')}\t"
            f"{t.get('kind')}\tattempts={t.get('attempts')}/{t.get('max_retries')}\t"
            f"{t.get('solve')}\treason={t.get('reason') or '-'}"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--state", default=str(_default_state_path()), help="scheduler state json path")

    ap = argparse.ArgumentParser(description="external CTF lane scheduler")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("enqueue", parents=[common])
    p.add_argument("--solve", required=True)
    p.add_argument("--direction", required=True)
    p.add_argument("--kind", default="hypothesis", choices=("hypothesis", "tool", "triage", "task"))
    p.add_argument("--lane", type=int, default=1)
    p.add_argument("--hypothesis", default="")
    p.add_argument("--command", default=None)
    p.add_argument("--timeout-min", type=float, default=None)
    p.add_argument("--priority", type=int, default=0)
    p.add_argument("--model", default=None)
    p.add_argument("--max-retries", type=int, default=None)
    p.add_argument("--solve-dir", default=None)
    p.set_defaults(func=_cmd_enqueue)

    p = sub.add_parser("run", parents=[common])
    p.add_argument("--once", action="store_true")
    p.add_argument("--max-seconds", type=float, default=None)
    p.add_argument("--poll", type=float, default=None)
    p.set_defaults(func=_cmd_run)

    p = sub.add_parser("status", parents=[common])
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_status)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
