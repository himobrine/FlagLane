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

from ctf_common import (  # noqa: E402
    GATE_TIMEOUT_ACTIONS,
    GATE_TRIGGERS,
    ROOT,
    load_config,
    parse_iso,
    read_json,
    resolve_solve,
    validate_scheduler_config,
    write_json,
)
import events as events_mod  # noqa: E402
import lane_board  # noqa: E402
import model_probe  # noqa: E402
import sysload  # noqa: E402
import targets as targets_mod  # noqa: E402
import time_axis  # noqa: E402

DEFAULT_SCHEDULER = {
    "max_lanes_total": 4,
    "max_hypothesis_lanes": 3,
    "attachment_slots": 4,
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
        load_reader=None,
    ):
        self.state_path = Path(state_path).expanduser().resolve()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        full = load_config()
        self.cfg = {**DEFAULT_SCHEDULER, **(full.get("scheduler") or {})}
        if config:
            merged = dict(self.cfg)
            for key, value in config.items():
                if isinstance(value, dict) and isinstance(merged.get(key), dict):
                    merged[key] = {**merged[key], **value}
                else:
                    merged[key] = value
            self.cfg = merged
        validate_scheduler_config({"scheduler": self.cfg})
        self.model_pool = model_probe.ModelPool.from_config(full.get("model_probe") or {})
        self.runner = runner or SubprocessRunner(ROOT)
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self.load_reader = load_reader or sysload.read_system
        self.log_dir = Path(log_dir) if log_dir else self.state_path.parent / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.history_path = self.state_path.parent / "history.jsonl"
        self.state = self._load()
        self.handles: dict[str, object] = {}

    # ---- persistence -------------------------------------------------
    @staticmethod
    def _blank_state() -> dict:
        return {
            "version": 2,
            "next_id": 1,
            "tasks": [],
            "tokens": [],
            "next_token": 1,
            "env_leases": {},
            "load_samples": [],
            "load_gate": {"blocked_since": None},
            "gates": [],
            "next_gate": 1,
            "waiting": [],
        }

    def _load(self) -> dict:
        data = None
        if self.state_path.is_file():
            try:
                loaded = read_json(self.state_path)
                if isinstance(loaded, dict) and isinstance(loaded.get("tasks"), list):
                    data = loaded
            except Exception:
                data = None
        if data is None:
            return self._blank_state()
        blank = self._blank_state()
        for key, value in blank.items():
            data.setdefault(key, value)
        data["version"] = 2
        data.setdefault("next_id", len(data["tasks"]) + 1)
        data.setdefault("next_token", len(data.get("tokens") or []) + 1)
        data.setdefault("next_gate", len(data.get("gates") or []) + 1)
        return data

    def save(self) -> None:
        write_json(self.state_path, self.state)

    # ---- gate / token core -------------------------------------------
    def _resolve_solve_dir(self, solve: str) -> Path:
        return resolve_solve(solve)

    def _history(self, event: str, payload: dict, status: str = "ok") -> None:
        """Append-only scheduler history independent from the mutable state.json."""
        try:
            record = {
                "ts": _iso(self.clock()),
                "epoch": round(float(self.clock()), 3),
                "event": event,
                "status": status,
                "payload": payload,
            }
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            with self.history_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as exc:  # history logging must never kill the scheduler
            print(f"[WARN] scheduler history failed ({event}): {exc}", file=sys.stderr)

    def _emit_solve(self, solve_dir: Path, event: str, payload: dict, status: str = "ok") -> None:
        self._history(event, {"solve": solve_dir.name, **(payload or {})}, status=status)
        if not solve_dir.is_dir():
            return
        try:
            events_mod.emit_event(
                solve_dir,
                event,
                actor="scheduler",
                payload=payload,
                status=status,
                task_id=solve_dir.name,
                now=_iso(self.clock()),
            )
        except Exception as exc:
            print(f"[WARN] event emit failed ({event}): {exc}", file=sys.stderr)

    def _append_decision(self, solve_dir: Path, action: str, note: str = "", lane_id: str = "") -> None:
        if not solve_dir.is_dir():
            return
        state_dir = solve_dir / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        line = (
            f"- {_iso(self.clock())} t+0m action={action} "
            f"lane={lane_id or '-'} rule=gate note={note}\n"
        )
        with (state_dir / "decisions.md").open("a", encoding="utf-8") as fh:
            fh.write(line)

    def _load_lanes(self, solve_dir: Path) -> list[dict]:
        return list(self.state.get("tokens") or [])

    def _reclaim_expired(self, now: float) -> list[dict]:
        kept, expired = [], []
        for token in self.state.get("tokens") or []:
            if float(token.get("expires_at", 0) or 0) <= now:
                expired.append(token)
            else:
                kept.append(token)
        if not expired:
            return []
        self.state["tokens"] = kept
        for token in expired:
            solve_dir = Path(token.get("solve_dir") or self._resolve_solve_dir(token.get("solve", "")))
            granted_epoch = token.get("granted_epoch")
            if granted_epoch is None:
                parsed = parse_iso(str(token.get("granted_at") or ""))
                granted_epoch = parsed.timestamp() if parsed is not None else None
            held = max(0.0, now - float(granted_epoch)) if granted_epoch is not None else 0.0
            self._emit_solve(
                solve_dir,
                "gate_released",
                {
                    "token": token.get("token_id"),
                    "lane_id": token.get("lane_id"),
                    "reason": "expired",
                    "held_seconds": round(held, 3),
                },
            )
        self._rebuild_env_leases()
        self.save()
        return expired

    def _rebuild_env_leases(self) -> None:
        leases: dict[str, list[str]] = {}
        for token in self.state.get("tokens") or []:
            if token.get("resource_type") == "env":
                leases.setdefault(token["solve"], [])
                if token.get("lane_id") not in leases[token["solve"]]:
                    leases[token["solve"]].append(token.get("lane_id"))
        self.state["env_leases"] = leases

    def _active_tokens(self, now: float) -> list[dict]:
        self._reclaim_expired(now)
        return list(self.state.get("tokens") or [])

    def _sample_load(self, now: float, force: bool = False) -> None:
        para = self.cfg.get("parallelism") or {}
        sampler = para.get("load_sampler") or {}
        interval = float(sampler.get("interval_seconds", 5))
        window = float(sampler.get("window_seconds", 30))
        samples = list(self.state.get("load_samples") or [])
        samples = sysload.prune(samples, now, max(window * 2, interval * 2))
        last_ts = float(samples[-1]["ts"]) if samples else None
        if force or last_ts is None or now - last_ts >= interval or now < last_ts:
            samples.append(sysload.sample(reader=self.load_reader, now=now))
        self.state["load_samples"] = samples[-200:]

    def _model_throttled(self, now: float) -> bool:
        pool = self.model_pool
        if not getattr(pool, "candidates", None):
            return False
        try:
            return pool.next_available(now) is None
        except Exception:
            return False

    def _lane_breakdown(self, now: float) -> dict:
        """Active lanes split into attachment vs env/task (independent quotas)."""
        tokens = self._active_tokens(now)
        tok_task_ids = {t.get("task_id") for t in tokens if t.get("task_id")}
        untok = [
            t
            for t in self.state["tasks"]
            if t.get("status") == "running" and t.get("id") not in tok_task_ids
        ]
        lanes = list(tokens) + untok
        attachment = [l for l in lanes if l.get("resource_type") == "attachment"]
        other = [l for l in lanes if l.get("resource_type") != "attachment"]
        hyp = sum(1 for t in other if t.get("kind") == "hypothesis")
        dir_counts: dict[str, int] = {}
        for t in other:
            key = self._direction_name({"direction": t.get("direction") or "misc"})
            dir_counts[key] = dir_counts.get(key, 0) + 1
        return {
            "tokens": tokens,
            "total": len(other),
            "hyp": hyp,
            "dir_counts": dir_counts,
            "attachment": len(attachment),
        }

    def _lane_counts(self, now: float) -> tuple[int, int, dict[str, int], list[dict]]:
        b = self._lane_breakdown(now)
        return b["total"], b["hyp"], b["dir_counts"], b["tokens"]

    def _gate_decision(self, solve: str, resource_type: str, lane_id: str, now: float, force: bool = False) -> dict:
        """Pure gate evaluation without mutating tokens. Returns allowed/reason."""
        b = self._lane_breakdown(now)
        tokens = b["tokens"]
        if lane_id:
            # a lane already holding a token (e.g. renew path) is idempotent
            for token in tokens:
                if token.get("solve") == solve and token.get("lane_id") == lane_id:
                    return {"allowed": True, "token": token, "existing": True}
        if resource_type == "attachment":
            att_count = b["attachment"]
            max_att = int(self.cfg.get("attachment_slots", 4))
            if self._model_throttled(now):
                capped = min(max_att, int(self.cfg.get("throttle_max_lanes", 1)))
                if att_count >= capped:
                    return {"allowed": False, "wait_reason": "throttled"}
            if att_count >= max_att:
                return {"allowed": False, "wait_reason": "attachment_slots_full"}
            self._sample_load(now)
            para = self.cfg.get("parallelism") or {}
            load_gate = self.state.get("load_gate") or {}
            blocked_since = load_gate.get("blocked_since")
            verdict = sysload.evaluate(
                self.state.get("load_samples") or [],
                now,
                para,
                blocked_since=blocked_since,
            )
            self.state["load_gate"] = {"blocked_since": verdict.get("blocked_since")}
            if not verdict.get("allowed"):
                return {
                    "allowed": False,
                    "wait_reason": verdict.get("wait_reason") or "load_high",
                    "retry_after_seconds": verdict.get("retry_after_seconds", 0.0),
                }
            return {"allowed": True}
        total, hyp, dir_counts = b["total"], b["hyp"], b["dir_counts"]
        max_total = int(self.cfg.get("max_lanes_total", 4))
        if self._model_throttled(now):
            max_total = min(max_total, int(self.cfg.get("throttle_max_lanes", 1)))
            if total >= max_total:
                return {"allowed": False, "wait_reason": "throttled"}
        if total >= max_total:
            return {"allowed": False, "wait_reason": "max_lanes"}
        max_hyp = int(self.cfg.get("max_hypothesis_lanes", 3))
        kind = getattr(self, "_acquire_kind", "hypothesis")
        if kind == "hypothesis" and hyp >= max_hyp:
            return {"allowed": False, "wait_reason": "max_hypothesis"}
        direction = getattr(self, "_acquire_direction", "") or ""
        if direction:
            quota = self._quota(direction)
            if dir_counts.get(direction, 0) >= quota:
                return {"allowed": False, "wait_reason": "direction_quota"}
        if resource_type == "env":
            env_solves = {t.get("solve") for t in tokens if t.get("resource_type") == "env"}
            env_slots = int(self.cfg.get("env_slots", 1))
            if solve not in env_solves and len(env_solves) >= env_slots:
                return {"allowed": False, "wait_reason": "env_slots_full"}
        return {"allowed": True}

    def acquire(
        self,
        solve: str,
        resource_type: str,
        lane_id: str,
        *,
        kind: str = "hypothesis",
        direction: str = "",
        ttl_min: float | None = None,
        now: float | None = None,
        task_id: str | None = None,
    ) -> dict:
        now = float(now if now is not None else self.clock())
        solve_dir = self._resolve_solve_dir(solve)
        self._acquire_kind = kind
        self._acquire_direction = direction
        verdict = self._gate_decision(solve, resource_type, lane_id, now)
        if not verdict.get("allowed"):
            reason = verdict.get("wait_reason") or "max_lanes"
            waiting = list(self.state.get("waiting") or [])
            previous = next(
                (
                    w for w in waiting
                    if w.get("solve") == solve and w.get("lane_id") == lane_id
                ),
                None,
            )
            already = bool(previous and previous.get("wait_reason") == reason)
            first_at = (previous or {}).get("first_at") or (previous or {}).get("at") or _iso(now)
            wait_since = (previous or {}).get("wait_since")
            if wait_since is None:
                parsed = parse_iso(str(first_at)) if not isinstance(first_at, (int, float)) else None
                wait_since = parsed.timestamp() if parsed is not None else now
            waiting = [w for w in waiting if not (w.get("solve") == solve and w.get("lane_id") == lane_id)]
            waiting.append(
                {
                    "solve": solve,
                    "lane_id": lane_id,
                    "resource_type": resource_type,
                    "wait_reason": reason,
                    "at": _iso(now),
                    "first_at": first_at,
                    "last_at": _iso(now),
                    "wait_since": float(wait_since),
                }
            )
            self.state["waiting"] = waiting[-100:]
            self.save()
            if not already:
                self._emit_solve(
                    solve_dir,
                    "gate_waiting",
                    {
                        "lane_id": lane_id,
                        "resource_type": resource_type,
                        "wait_reason": reason,
                        "first_at": first_at,
                    },
                    status="error",
                )
                self._emit_solve(
                    solve_dir,
                    "gate_wait_start",
                    {
                        "lane_id": lane_id,
                        "resource_type": resource_type,
                        "wait_reason": reason,
                        "first_at": first_at,
                    },
                    status="error",
                )
            return {
                "granted": False,
                "token_id": None,
                "wait_reason": reason,
                "retry_after_seconds": verdict.get("retry_after_seconds", 0.0),
                "env_slot": {
                    "solve": solve,
                    "lanes": sorted({t.get("lane_id") for t in self.state["tokens"] if t.get("resource_type") == "env" and t.get("solve") == solve}),
                }
                if resource_type == "env"
                else None,
            }
        waiting_before = list(self.state.get("waiting") or [])
        wait_rec = next(
            (w for w in waiting_before if w.get("solve") == solve and w.get("lane_id") == lane_id),
            None,
        )
        wait_seconds = 0.0
        if wait_rec:
            first_at = wait_rec.get("first_at") or wait_rec.get("at")
            parsed = parse_iso(str(first_at or ""))
            wait_seconds = max(0.0, now - (parsed.timestamp() if parsed is not None else now))
        if verdict.get("existing"):
            token = verdict["token"]
            self.state["waiting"] = [w for w in waiting_before if not (w.get("solve") == solve and w.get("lane_id") == lane_id)]
            self.save()
            if wait_rec:
                self._emit_solve(
                    solve_dir,
                    "gate_wait_end",
                    {
                        "lane_id": lane_id,
                        "token": token.get("token_id"),
                        "resource_type": resource_type,
                        "wait_reason": wait_rec.get("wait_reason"),
                        "wait_seconds": round(wait_seconds, 3),
                    },
                )
            return {"granted": True, "token_id": token.get("token_id"), "wait_reason": None, "env_slot": None}
        n = int(self.state.get("next_token", 1))
        token_id = f"tok-{n:04d}"
        self.state["next_token"] = n + 1
        ttl = float(ttl_min if ttl_min is not None else self.cfg.get("lane_ttl_min", 20))
        token = {
            "token_id": token_id,
            "solve": solve,
            "solve_dir": str(solve_dir),
            "lane_id": lane_id,
            "resource_type": resource_type,
            "kind": kind,
            "direction": direction,
            "task_id": task_id,
            "granted_at": _iso(now),
            "granted_epoch": now,
            "wait_seconds": round(wait_seconds, 3),
            "expires_at": now + ttl * 60.0,
        }
        self.state["tokens"].append(token)
        self.state["waiting"] = [w for w in waiting_before if not (w.get("solve") == solve and w.get("lane_id") == lane_id)]
        self._rebuild_env_leases()
        self.save()
        self._emit_solve(
            solve_dir,
            "gate_granted",
            {
                "lane_id": lane_id,
                "token": token_id,
                "resource_type": resource_type,
                "wait_reason": None,
                "wait_seconds": round(wait_seconds, 3),
            },
        )
        if wait_rec:
            self._emit_solve(
                solve_dir,
                "gate_wait_end",
                {
                    "lane_id": lane_id,
                    "token": token_id,
                    "resource_type": resource_type,
                    "wait_reason": wait_rec.get("wait_reason"),
                    "wait_seconds": round(wait_seconds, 3),
                },
            )
        env_slot = {"solve": solve, "lanes": list((self.state.get("env_leases") or {}).get(solve, []))} if resource_type == "env" else None
        return {"granted": True, "token_id": token_id, "wait_reason": None, "env_slot": env_slot}

    def renew(self, token_id: str, ttl_min: float | None = None, now: float | None = None) -> dict:
        now = float(now if now is not None else self.clock())
        self._reclaim_expired(now)
        for token in self.state.get("tokens") or []:
            if token.get("token_id") == token_id:
                ttl = float(ttl_min if ttl_min is not None else self.cfg.get("lane_ttl_min", 20))
                old_expiry = token.get("expires_at")
                token["expires_at"] = now + ttl * 60.0
                token["renewed_at"] = _iso(now)
                token["renew_count"] = int(token.get("renew_count", 0) or 0) + 1
                self.save()
                solve_dir = Path(token.get("solve_dir") or self._resolve_solve_dir(token.get("solve", "")))
                self._emit_solve(
                    solve_dir,
                    "token_renewed",
                    {
                        "lane_id": token.get("lane_id"),
                        "token": token_id,
                        "resource_type": token.get("resource_type"),
                        "old_expires_at": old_expiry,
                        "expires_at": token["expires_at"],
                        "renew_count": token["renew_count"],
                    },
                )
                return {"renewed": True, "token_id": token_id, "expires_at": token["expires_at"]}
        return {"renewed": False, "token_id": token_id, "reason": "not_found"}

    def release(
        self,
        token_id: str,
        reason: str = "released",
        now: float | None = None,
        solve: str | None = None,
        lane_id: str | None = None,
        force: bool = False,
        check_targets: bool = True,
    ) -> dict:
        now = float(now if now is not None else self.clock())
        self._reclaim_expired(now)
        removed: list[dict] = []
        kept: list[dict] = []
        for token in self.state.get("tokens") or []:
            match = token.get("token_id") == token_id
            if token_id in ("*", "") and solve and lane_id:
                match = token.get("solve") == solve and token.get("lane_id") == lane_id
            if match:
                removed.append(token)
            else:
                kept.append(token)
        # env slot release is gated on target cleanup: do not let the next env
        # problem start while an agent-started target from this solve is active.
        if check_targets and not force and removed:
            checked: set[str] = set()
            pending_summary: list[dict] = []
            for token in removed:
                if token.get("resource_type") != "env":
                    continue
                solve_name = token.get("solve") or ""
                if solve_name in checked:
                    continue
                checked.add(solve_name)
                if any(t.get("resource_type") == "env" and t.get("solve") == solve_name for t in kept):
                    continue
                solve_dir = Path(token.get("solve_dir") or self._resolve_solve_dir(solve_name))
                try:
                    pending = targets_mod.pending_targets(solve_dir)
                except Exception as exc:
                    return {
                        "released": False,
                        "token_ids": [],
                        "blocked": True,
                        "wait_reason": "targets_error",
                        "error": str(exc),
                        "reason": reason,
                    }
                for rec in pending:
                    pending_summary.append({
                        "local_id": rec.get("local_id"),
                        "platform": rec.get("platform"),
                        "url": rec.get("url"),
                        "target_id": rec.get("target_id"),
                        "status": rec.get("status"),
                    })
            if pending_summary:
                return {
                    "released": False,
                    "token_ids": [],
                    "blocked": True,
                    "wait_reason": "active_targets",
                    "pending_targets": pending_summary,
                    "hint": "先销毁并验证靶机（targets.py mark-destroyed <solve> --target <id> --verified），再 release；确需强制放行加 --force",
                    "reason": reason,
                }
        self.state["tokens"] = kept
        self._rebuild_env_leases()
        if removed:
            self.save()
            for token in removed:
                solve_dir = Path(token.get("solve_dir") or self._resolve_solve_dir(token.get("solve", "")))
                granted_epoch = token.get("granted_epoch")
                if granted_epoch is None:
                    parsed = parse_iso(str(token.get("granted_at") or ""))
                    granted_epoch = parsed.timestamp() if parsed is not None else None
                held = max(0.0, now - float(granted_epoch)) if granted_epoch is not None else 0.0
                self._emit_solve(
                    solve_dir,
                    "gate_released",
                    {
                        "token": token.get("token_id"),
                        "lane_id": token.get("lane_id"),
                        "reason": reason,
                        "held_seconds": round(held, 3),
                    },
                )
        return {"released": bool(removed), "token_ids": [t.get("token_id") for t in removed], "reason": reason}

    def release_lane(self, solve: str, lane_id: str, reason: str = "released") -> dict:
        # Internal gate timeout/abort path: never block on target cleanup here,
        # otherwise a parked lane would leak its token forever.
        return self.release("*", reason=reason, solve=solve, lane_id=lane_id, force=True)

    def active_tokens_for(self, solve: str, lane_id: str | None = None) -> list[dict]:
        self._reclaim_expired(float(self.clock()))
        out = []
        for token in self.state.get("tokens") or []:
            if token.get("solve") != solve:
                continue
            if lane_id is not None and token.get("lane_id") != lane_id:
                continue
            out.append(token)
        return out

    # ---- gates -------------------------------------------------------
    def _gate_mirror(self, solve_dir: Path) -> None:
        if not solve_dir.is_dir():
            return
        gates = [g for g in self.state.get("gates") or [] if g.get("solve") == solve_dir.name]
        lane_board.save_gates_state(solve_dir, {"gates": gates})

    def gate_open(
        self,
        solve: str,
        lane_id: str,
        trigger: str = "stall",
        summary: str = "",
        now: float | None = None,
        url: str = "",
    ) -> dict:
        now = float(now if now is not None else self.clock())
        solve_dir = self._resolve_solve_dir(solve)
        gates = self.state.setdefault("gates", [])
        for gate in gates:
            if gate.get("solve") == solve and gate.get("lane_id") == lane_id and gate.get("status") == "open":
                return {"opened": False, "reason": "already_open", "gate": gate}
        gate_cfg = self.cfg.get("human_gate") or {}
        quota = int(gate_cfg.get("max_per_problem", 1))
        no_quota = ("human_initiated", "human_verify", "human_info")
        no_timeout = ("human_verify", "human_info")
        system_count = sum(
            1
            for g in gates
            if g.get("solve") == solve and g.get("trigger") not in no_quota and g.get("quota_counted", True)
        )
        if trigger not in no_quota and quota >= 0 and system_count >= quota:
            return {"opened": False, "reason": "quota_exceeded", "gate": None}
        n = int(self.state.get("next_gate", 1))
        gate_id = f"gate-{n:04d}"
        self.state["next_gate"] = n + 1
        timeout_min = float(gate_cfg.get("timeout_minutes", 15))
        gate = {
            "gate_id": gate_id,
            "solve": solve,
            "solve_dir": str(solve_dir),
            "lane_id": lane_id,
            "trigger": trigger if trigger in GATE_TRIGGERS + ("human_initiated",) else "stall",
            "summary": summary[:800],
            "url": str(url or "")[:800],
            "status": "open",
            "quota_counted": trigger not in no_quota,
            "opened_at": _iso(now),
            "timeout_at": None if trigger in no_timeout else _iso(now + timeout_min * 60.0),
            "decided_at": None,
            "decision": None,
            "note": "",
        }
        gates.append(gate)
        self._gate_mirror(solve_dir)
        self.save()
        lane_board.set_needs_human(solve_dir, lane_id, True)
        self._append_decision(solve_dir, "human_gate_opened", f"trigger={gate['trigger']} gate={gate_id}", lane_id=lane_id)
        self._emit_solve(
            solve_dir,
            "human_gate_opened",
            {"gate_id": gate_id, "lane_id": lane_id, "trigger": gate["trigger"], "summary": gate["summary"]},
            status="error",
        )
        return {"opened": True, "gate": gate}

    def _apply_timeout(self, gate: dict, now: float) -> None:
        gate_cfg = self.cfg.get("human_gate") or {}
        action = gate_cfg.get("timeout_action", "park")
        if action not in GATE_TIMEOUT_ACTIONS:
            action = "park"
        solve = gate["solve"]
        solve_dir = Path(gate.get("solve_dir") or self._resolve_solve_dir(solve))
        lane_id = gate["lane_id"]
        gate["status"] = "timeout"
        gate["decision"] = f"timeout_{action}"
        gate["decided_at"] = _iso(now)
        if action == "abort":
            lane_board.apply_gate_decision(solve_dir, lane_id, "abort", "gate_timeout", trigger="timeout")
            self.release_lane(solve, lane_id, reason="gate_timeout")
        elif action == "continue":
            lane_board.set_needs_human(solve_dir, lane_id, False)
            lane_board.reset_drift(solve_dir, lane_id)
            gate["decision"] = "timeout_continue"
        else:  # park
            lane_board.mark_lane(solve_dir, lane_id, "parked", reason="gate_timeout")
            self.release_lane(solve, lane_id, reason="gate_timeout")
            self._emit_solve(
                solve_dir,
                "lane_parked",
                {"lane_id": lane_id, "reason": "gate_timeout", "action": "park"},
                status="error",
            )
        self._append_decision(solve_dir, "gate_timeout", f"action={action} gate={gate['gate_id']}", lane_id=lane_id)
        self._emit_solve(
            solve_dir,
            "human_decision",
            {"gate_id": gate["gate_id"], "lane_id": lane_id, "decision": gate["decision"], "trigger": "timeout"},
        )
        self._gate_mirror(solve_dir)
        self.save()

    def gate_respond(
        self,
        solve: str,
        lane_id: str,
        decision: str,
        note: str = "",
        trigger: str = "human_initiated",
        now: float | None = None,
    ) -> dict:
        if decision not in ("continue", "redirect", "abort"):
            return {"ok": False, "reason": "invalid_decision"}
        now = float(now if now is not None else self.clock())
        solve_dir = self._resolve_solve_dir(solve)
        gates = self.state.setdefault("gates", [])
        gate = None
        for g in gates:
            if g.get("solve") == solve and g.get("lane_id") == lane_id and g.get("status") == "open":
                gate = g
                break
        if gate is None:
            n = int(self.state.get("next_gate", 1))
            gate = {
                "gate_id": f"gate-{n:04d}",
                "solve": solve,
                "solve_dir": str(solve_dir),
                "lane_id": lane_id,
                "trigger": "human_initiated" if trigger == "human_initiated" else trigger,
                "summary": "",
                "status": "open",
                "quota_counted": False,
                "opened_at": _iso(now),
                "timeout_at": None,
                "decided_at": None,
                "decision": None,
                "note": "",
            }
            self.state["next_gate"] = n + 1
            gates.append(gate)
        actual_trigger = gate.get("trigger") if gate.get("trigger") != "human_initiated" else "human_initiated"
        lane = lane_board.apply_gate_decision(solve_dir, lane_id, decision, note, trigger=actual_trigger)
        gate["status"] = "decided"
        gate["decision"] = decision
        gate["note"] = note
        gate["decided_at"] = _iso(now)
        if decision == "abort":
            self.release_lane(solve, lane_id, reason="human_abort")
        self._gate_mirror(solve_dir)
        self.save()
        self._append_decision(
            solve_dir,
            f"human_gate_{decision}",
            f"trigger={actual_trigger} gate={gate['gate_id']} note={note}",
            lane_id=lane_id,
        )
        self._emit_solve(
            solve_dir,
            "human_decision",
            {"gate_id": gate["gate_id"], "lane_id": lane_id, "decision": decision, "trigger": actual_trigger, "note": note},
        )
        tokens_left = self.active_tokens_for(solve, lane_id)
        return {
            "ok": True,
            "gate": gate,
            "lane": lane,
            "needs_acquire": decision in ("continue", "redirect") and not tokens_left,
        }

    def gate_check_timeouts(self, solve: str | None = None, now: float | None = None) -> list[dict]:
        now = float(now if now is not None else self.clock())
        applied = []
        for gate in self.state.get("gates") or []:
            if gate.get("status") != "open":
                continue
            if solve and gate.get("solve") != solve:
                continue
            timeout_at = gate.get("timeout_at")
            dt = parse_iso(str(timeout_at or ""))
            if dt is None or dt.timestamp() > now:
                continue
            self._apply_timeout(gate, now)
            applied.append(gate)
        return applied

    def gate_list(self, solve: str | None = None) -> list[dict]:
        return [g for g in self.state.get("gates") or [] if not solve or g.get("solve") == solve]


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
        now = float(self.clock())
        times = self._task_timing(task, now)
        wall_min = max(0, int(times["wall_seconds"] // 60))
        exec_min = max(0, int(times["effective_seconds"] // 60))
        blocked = max(0, int(times["blocked_seconds"]))
        line = (
            f"- {_iso(now)} t+{exec_min}m t_wall=+{wall_min}m t_exec=+{exec_min}m "
            f"blocked={blocked}s action={action} "
            f"task={task.get('id')} direction={task.get('direction')} "
            f"rule=scheduler note={note}\n"
        )
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)

    def _emit(self, task: dict, event: str, payload: dict | None = None, status: str = "ok") -> None:
        full_payload = {
            "task": task.get("id"),
            "direction": task.get("direction"),
            **(payload or {}),
        }
        self._history(event, {"solve": task.get("solve"), **full_payload}, status=status)
        solve_dir = self._solve_dir(task)
        if not solve_dir.is_dir():
            return
        try:
            events_mod.emit_event(
                solve_dir,
                event,
                actor="scheduler",
                payload=full_payload,
                status=status,
                task_id=task.get("task_id") or solve_dir.name,
                now=_iso(self.clock()),
            )
        except Exception as exc:  # event logging must never kill the scheduler
            print(f"[WARN] event emit failed ({event}): {exc}", file=sys.stderr)

    def _close_stage(self, task: dict, now: float) -> float:
        """Accumulate the currently open stage and return its elapsed seconds."""
        stage = task.get("stage")
        since = task.get("stage_since")
        elapsed = max(0.0, now - float(since)) if since is not None else 0.0
        if stage == "queued":
            task["queued_seconds"] = float(task.get("queued_seconds", 0.0) or 0.0) + elapsed
        elif stage == "blocked":
            task["blocked_seconds"] = float(task.get("blocked_seconds", 0.0) or 0.0) + elapsed
        elif stage == "running":
            task["exec_seconds"] = float(task.get("exec_seconds", 0.0) or 0.0) + elapsed
        return elapsed

    def _begin_stage(self, task: dict, stage: str, now: float, reason: str | None = None) -> float:
        closed = self._close_stage(task, now)
        task["stage"] = stage
        task["stage_since"] = now
        task["blocked_reason"] = reason if stage == "blocked" else None
        return closed

    def _task_timing(self, task: dict, now: float | None = None) -> dict:
        return time_axis.task_times(task, float(now if now is not None else self.clock()))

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
        resource_type: str | None = None,
    ) -> dict:
        now = float(self.clock())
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
            "created_at": _iso(now),
            "created_epoch": now,
            "started_at": None,
            "started_epoch": None,
            "ended_at": None,
            "cooldown_until": None,
            "resource_type": resource_type,
            "token_id": None,
            "queued_seconds": 0.0,
            "blocked_seconds": 0.0,
            "exec_seconds": 0.0,
            "stage": "queued",
            "stage_since": now,
            "blocked_reason": None,
        }
        self.state["tasks"].append(task)
        self.save()
        self._decision(task, "enqueue", f"kind={kind} lane={lane}")
        self._emit(task, "enqueue", {"kind": kind, "lane": lane, "stage": "queued"})
        self._emit(task, "queue_enter", {"kind": kind, "lane": lane, "attempt": 0})
        return task

    def _rendered_default(self) -> str:
        return str(self.cfg.get("command_template") or "")

    # ---- state machine ----------------------------------------------
    def _release_task_token(self, task: dict, reason: str) -> None:
        token_id = task.get("token_id")
        if token_id:
            self.release(token_id, reason=reason, now=float(self.clock()), force=True)
            task["token_id"] = None

    def _recover_orphans(self) -> None:
        for task in self.state["tasks"]:
            if task.get("status") == "running" and task.get("id") not in self.handles:
                pid = task.get("pid")
                if pid and _pid_alive(int(pid)) and hasattr(self.runner, "adopt"):
                    self.handles[task["id"]] = self.runner.adopt(int(pid))
                    continue
                now = float(self.clock())
                self._close_stage(task, now)
                task["stage"] = "ended"
                task["stage_since"] = now
                task["status"] = "failed"
                task["reason"] = "orphaned"
                task["ended_at"] = _iso(now)
                task["pid"] = None
                self._release_task_token(task, "orphaned")
                self._decision(task, "failed", "orphaned running task")
                self._emit(
                    task,
                    "error",
                    {
                        "reason": "orphaned",
                        "wall_seconds": round(self._task_timing(task, now)["wall_seconds"], 3),
                        "blocked_seconds": round(task.get("blocked_seconds", 0.0), 3),
                        "exec_seconds": round(task.get("exec_seconds", 0.0), 3),
                    },
                    status="error",
                )

    def tick(self) -> None:
        now = float(self.clock())
        self.gate_check_timeouts(now=now)
        self._reclaim_expired(now)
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
                    self._close_stage(task, now)
                    task["stage"] = "ended"
                    task["stage_since"] = now
                    timing = self._task_timing(task, now)
                    task["status"] = "parked"
                    task["reason"] = "timeout"
                    task["ended_at"] = _iso(now)
                    task["pid"] = None
                    self._release_task_token(task, "timeout")
                    self._decision(task, "park", "timeout")
                    self._emit(
                        task,
                        "timeout",
                        {
                            "seconds": timeout,
                            "wall_seconds": round(timing["wall_seconds"], 3),
                            "blocked_seconds": round(timing["blocked_seconds"], 3),
                            "exec_seconds": round(timing["exec_seconds"], 3),
                        },
                        status="error",
                    )
                continue

            self.runner.cleanup(handle)
            self.handles.pop(tid, None)
            task["returncode"] = int(rc)
            task["ended_at"] = _iso(now)
            task["pid"] = None
            tail = self._read_log_tail(task)
            self._close_stage(task, now)
            task["stage"] = "ended"
            task["stage_since"] = now
            timing = self._task_timing(task, now)
            timing_bits = {
                "wall_seconds": round(timing["wall_seconds"], 3),
                "blocked_seconds": round(timing["blocked_seconds"], 3),
                "exec_seconds": round(timing["exec_seconds"], 3),
            }

            if int(rc) == 0:
                task["status"] = "done"
                task["reason"] = None
                self._release_task_token(task, "done")
                self._decision(task, "lane_done", "exit=0")
                self._emit(
                    task,
                    "tool_done",
                    {"returncode": 0, "kind": task.get("kind"), **timing_bits},
                )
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
                cooldown_seconds = max(0.0, float(delay))
                if int(task.get("attempts", 0)) <= int(task.get("max_retries", 0)):
                    task["status"] = "cooldown"
                    task["reason"] = "rate_limit"
                    task["cooldown_until"] = now + cooldown_seconds
                    task["stage"] = "blocked"
                    task["stage_since"] = now
                    task["blocked_reason"] = "rate_limit"
                    self._release_task_token(task, "rate_limit")
                    self._decision(task, "rate_limit", f"cooldown={int(cooldown_seconds)}s")
                    self._emit(
                        task,
                        "cooldown_start",
                        {
                            "cooldown_seconds": cooldown_seconds,
                            "cooldown_until": task["cooldown_until"],
                            "reason": "rate_limit",
                            **timing_bits,
                        },
                        status="error",
                    )
                    self._emit(
                        task,
                        "rate_limit",
                        {"cooldown_seconds": cooldown_seconds, **timing_bits},
                        status="error",
                    )
                else:
                    task["status"] = "failed"
                    task["reason"] = "rate_limit"
                    self._release_task_token(task, "rate_limit")
                    self._decision(task, "failed", "rate_limit retries exhausted")
                    self._emit(
                        task,
                        "rate_limit",
                        {"retries_exhausted": True, **timing_bits},
                        status="error",
                    )
                continue

            if int(task.get("attempts", 0)) <= int(task.get("max_retries", 0)):
                task["status"] = "queued"
                task["reason"] = f"retry_exit_{rc}"
                task["stage"] = "queued"
                task["stage_since"] = now
                task["blocked_reason"] = None
                self._release_task_token(task, f"retry_exit_{rc}")
                self._decision(task, "retry", f"exit={rc}")
                self._emit(
                    task,
                    "error",
                    {"returncode": int(rc), "retry": True, **timing_bits},
                    status="error",
                )
                self._emit(
                    task,
                    "queue_enter",
                    {"reason": f"retry_exit_{rc}", "attempt": task.get("attempts")},
                )
            else:
                task["status"] = "failed"
                task["reason"] = f"exit_{rc}"
                self._release_task_token(task, f"exit_{rc}")
                self._decision(task, "failed", f"exit={rc}")
                self._emit(
                    task,
                    "error",
                    {"returncode": int(rc), **timing_bits},
                    status="error",
                )

    def _expire_cooldowns(self, now: float) -> None:
        for task in self.state["tasks"]:
            if task.get("status") != "cooldown":
                continue
            until = task.get("cooldown_until")
            if until is None or float(until) <= now:
                cooldown_seconds = self._close_stage(task, now)
                task["stage"] = "queued"
                task["stage_since"] = now
                task["blocked_reason"] = None
                task["status"] = "queued"
                task["cooldown_until"] = None
                task["reason"] = None
                self._decision(task, "cooldown_end", "")
                self._emit(
                    task,
                    "cooldown_end",
                    {
                        "cooldown_seconds": round(cooldown_seconds, 3),
                        "blocked_seconds": round(task.get("blocked_seconds", 0.0), 3),
                    },
                )
                self._emit(
                    task,
                    "queue_enter",
                    {"reason": "cooldown_end", "attempt": task.get("attempts")},
                )

    def _start_queued(self, now: float) -> None:
        b = self._lane_breakdown(now)
        total, hyp = b["total"], b["hyp"]
        dir_counts = dict(b["dir_counts"])
        att_total = b["attachment"]
        max_total = int(self.cfg.get("max_lanes_total", 4))
        max_hyp = int(self.cfg.get("max_hypothesis_lanes", 3))
        max_att = int(self.cfg.get("attachment_slots", 4))

        queued = [t for t in self.state["tasks"] if t.get("status") == "queued"]
        queued.sort(key=lambda t: (-int(t.get("priority", 0)), str(t.get("created_at", "")), str(t.get("id", ""))))

        for task in queued:
            is_attachment = task.get("resource_type") == "attachment"
            direction = self._direction_name(task)
            if is_attachment:
                if att_total >= max_att:
                    continue
            else:
                if total >= max_total:
                    continue
                if task.get("kind") == "hypothesis" and hyp >= max_hyp:
                    continue
                if dir_counts.get(direction, 0) >= self._quota(direction):
                    continue
            if int(task.get("attempts", 0)) > int(task.get("max_retries", 0)):
                self._close_stage(task, now)
                task["stage"] = "ended"
                task["stage_since"] = now
                task["status"] = "failed"
                task["reason"] = "retries_exhausted"
                task["ended_at"] = _iso(now)
                self._decision(task, "failed", "retries exhausted")
                self._emit(
                    task,
                    "error",
                    {
                        "reason": "retries_exhausted",
                        "queued_seconds": round(task.get("queued_seconds", 0.0), 3),
                        "blocked_seconds": round(task.get("blocked_seconds", 0.0), 3),
                        "exec_seconds": round(task.get("exec_seconds", 0.0), 3),
                    },
                    status="error",
                )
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
                self._close_stage(task, now)
                task["stage"] = "ended"
                task["stage_since"] = now
                task["status"] = "failed"
                task["reason"] = "no_command"
                task["ended_at"] = _iso(now)
                self._decision(task, "failed", "no command")
                self._emit(task, "error", {"reason": "no_command"}, status="error")
                continue

            if task.get("resource_type") in ("env", "attachment"):
                res = self.acquire(
                    task.get("solve"),
                    task["resource_type"],
                    task["id"],
                    kind=task.get("kind") or "task",
                    direction=direction,
                    ttl_min=(float(task.get("timeout_seconds") or 0) / 60.0) or None,
                    now=now,
                    task_id=task["id"],
                )
                if not res.get("granted"):
                    reason = str(res.get("wait_reason") or "unknown")
                    if task.get("stage") != "blocked" or task.get("blocked_reason") != reason:
                        prev_stage = task.get("stage")
                        self._begin_stage(task, "blocked", now, reason=reason)
                        if prev_stage == "queued":
                            self._emit(
                                task,
                                "queue_leave",
                                {
                                    "reason": reason,
                                    "queued_seconds": round(task.get("queued_seconds", 0.0), 3),
                                },
                            )
                    task["reason"] = res.get("wait_reason")
                    continue
                if task.get("stage") == "blocked":
                    self._close_stage(task, now)
                    task["stage"] = "queued"
                    task["stage_since"] = now
                    task["blocked_reason"] = None
                task["token_id"] = res.get("token_id")
                self.save()

            log_path = self.log_dir / f"{task['id']}.log"
            task["log"] = str(log_path)
            try:
                handle = self.runner.start(task, cmd, log_path)
            except Exception as exc:
                self._close_stage(task, now)
                task["stage"] = "ended"
                task["stage_since"] = now
                task["status"] = "failed"
                task["reason"] = f"spawn_error:{exc}"
                task["ended_at"] = _iso(now)
                self._release_task_token(task, "spawn_error")
                self._decision(task, "failed", f"spawn error: {exc}")
                self._emit(task, "error", {"reason": "spawn_error"}, status="error")
                continue

            self.handles[task["id"]] = handle
            queued_before = self._close_stage(task, now)
            task["stage"] = "running"
            task["stage_since"] = now
            task["blocked_reason"] = None
            task["status"] = "running"
            task["reason"] = None
            task["started_at"] = _iso(now)
            task["started_epoch"] = now
            task["attempts"] = int(task.get("attempts", 0)) + 1
            task["pid"] = getattr(handle, "pid", None)
            if is_attachment:
                att_total += 1
            else:
                total += 1
                dir_counts[direction] = dir_counts.get(direction, 0) + 1
                if task.get("kind") == "hypothesis":
                    hyp += 1
            self._emit(
                task,
                "queue_leave",
                {
                    "queued_seconds": round(task.get("queued_seconds", 0.0), 3),
                    "last_wait_seconds": round(queued_before, 3),
                    "attempt": task["attempts"],
                },
            )
            self._decision(task, "lane_start", f"attempt={task['attempts']} model={task.get('model') or '-'}")
            timing = self._task_timing(task, now)
            self._emit(
                task,
                "lane_start",
                {
                    "attempt": task["attempts"],
                    "model": task.get("model"),
                    "queued_seconds": round(timing["queued_seconds"], 3),
                    "blocked_seconds": round(timing["blocked_seconds"], 3),
                    "exec_seconds": round(timing["exec_seconds"], 3),
                },
            )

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
        resource_type=args.resource_type,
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
        payload = {
            "state_path": str(sched.state_path),
            "history_path": str(sched.history_path),
            "tasks": tasks,
            "tokens": sched.state.get("tokens") or [],
            "env_leases": sched.state.get("env_leases") or {},
            "waiting": sched.state.get("waiting") or [],
            "gates": sched.state.get("gates") or [],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if getattr(args, "view", False):
        solves: dict[str, Path] = {}
        for t in tasks:
            solves.setdefault(t.get("solve", ""), Path(t.get("solve_dir") or ""))
        for tok in sched.state.get("tokens") or []:
            solves.setdefault(tok.get("solve", ""), Path(tok.get("solve_dir") or ""))
        for gate in sched.state.get("gates") or []:
            solves.setdefault(gate.get("solve", ""), Path(gate.get("solve_dir") or ""))
        printed = False
        for solve_name, solve_dir in sorted(solves.items()):
            if not solve_name:
                continue
            path = solve_dir if solve_dir and solve_dir.is_dir() else sched._resolve_solve_dir(solve_name)
            if (path / "state" / "summary.json").is_file():
                for line in lane_board.render(path, all_lanes=bool(getattr(args, "all", False))):
                    print(line)
                    printed = True
        for w in sched.state.get("waiting") or []:
            print(f"[waiting] {w.get('solve')} {w.get('lane_id')} reason={w.get('wait_reason')}")
            printed = True
        if not printed:
            print("（没有可显示的 lane）")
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


def _cmd_acquire(args) -> int:
    sched = Scheduler(args.state)
    res = sched.acquire(
        args.solve,
        args.resource_type,
        args.lane_id,
        kind=args.kind,
        direction=args.direction,
        ttl_min=args.ttl_min,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_renew(args) -> int:
    sched = Scheduler(args.state)
    res = sched.renew(args.token, ttl_min=args.ttl_min)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_release(args) -> int:
    sched = Scheduler(args.state)
    res = sched.release(
        args.token,
        reason=args.reason,
        solve=args.solve or None,
        lane_id=args.lane_id or None,
        force=args.force,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_gate_open(args) -> int:
    sched = Scheduler(args.state)
    res = sched.gate_open(
        args.solve,
        args.lane,
        trigger=args.trigger,
        summary=args.summary,
        url=getattr(args, "url", ""),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_gate_respond(args) -> int:
    sched = Scheduler(args.state)
    res = sched.gate_respond(
        args.solve,
        args.lane,
        args.decision,
        note=args.note,
        trigger=args.trigger,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_gate_list(args) -> int:
    sched = Scheduler(args.state)
    gates = sched.gate_list(args.solve or None)
    print(json.dumps({"gates": gates}, ensure_ascii=False, indent=2))
    return 0


def _cmd_gate_check_timeouts(args) -> int:
    sched = Scheduler(args.state)
    applied = sched.gate_check_timeouts(solve=args.solve or None)
    print(json.dumps({"applied": applied}, ensure_ascii=False, indent=2))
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
    p.add_argument("--resource-type", default=None, choices=("env", "attachment"))
    p.set_defaults(func=_cmd_enqueue)

    p = sub.add_parser("run", parents=[common])
    p.add_argument("--once", action="store_true")
    p.add_argument("--max-seconds", type=float, default=None)
    p.add_argument("--poll", type=float, default=None)
    p.set_defaults(func=_cmd_run)

    p = sub.add_parser("status", parents=[common])
    p.add_argument("--json", action="store_true")
    p.add_argument("--view", action="store_true", help="render bounded status lines from state/summary.json")
    p.add_argument("--all", action="store_true", help="with --view: print unchanged lanes too")
    p.set_defaults(func=_cmd_status)

    p = sub.add_parser("acquire", parents=[common])
    p.add_argument("--solve", required=True)
    p.add_argument("--resource-type", required=True, choices=("env", "attachment"))
    p.add_argument("--lane-id", required=True)
    p.add_argument("--kind", default="hypothesis", choices=("hypothesis", "tool", "triage", "task"))
    p.add_argument("--direction", default="")
    p.add_argument("--ttl-min", type=float, default=None)
    p.set_defaults(func=_cmd_acquire)

    p = sub.add_parser("renew", parents=[common])
    p.add_argument("--token", required=True)
    p.add_argument("--ttl-min", type=float, default=None)
    p.set_defaults(func=_cmd_renew)

    p = sub.add_parser("release", parents=[common])
    p.add_argument("--token", required=True, help="token id，或用 '*' 配合 --solve/--lane-id 释放该 lane 全部令牌")
    p.add_argument("--reason", default="released")
    p.add_argument("--solve", default=None)
    p.add_argument("--lane-id", default=None)
    p.add_argument("--force", action="store_true", help="跳过活跃靶机检查强制释放 env 槽位")
    p.set_defaults(func=_cmd_release)

    p = sub.add_parser("gate", help="exception human gate")
    gsub = p.add_subparsers(dest="gate_cmd", required=True)

    gp = gsub.add_parser("open", parents=[common])
    gp.add_argument("--solve", required=True)
    gp.add_argument("--lane", required=True)
    gp.add_argument("--trigger", default="stall", choices=GATE_TRIGGERS + ("human_initiated",))
    gp.add_argument("--summary", default="")
    gp.add_argument("--url", default="", help="page URL needing human verification")
    gp.set_defaults(func=_cmd_gate_open)

    gp = gsub.add_parser("respond", parents=[common])
    gp.add_argument("--solve", required=True)
    gp.add_argument("--lane", required=True)
    gp.add_argument("--decision", required=True, choices=("continue", "redirect", "abort"))
    gp.add_argument("--note", default="")
    gp.add_argument("--trigger", default="human_initiated", choices=("human_initiated",) + GATE_TRIGGERS)
    gp.set_defaults(func=_cmd_gate_respond)

    gp = gsub.add_parser("list", parents=[common])
    gp.add_argument("--solve", default=None)
    gp.set_defaults(func=_cmd_gate_list)

    gp = gsub.add_parser("check-timeouts", parents=[common])
    gp.add_argument("--solve", default=None)
    gp.set_defaults(func=_cmd_gate_check_timeouts)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
