#!/usr/bin/env python3
"""Human/agent login collaboration state machine (PRD F-20..F-25).

States:
    IDLE -> AGENT_LOGIN -> AWAITING_HUMAN -> HUMAN_LOGIN -> AGENT_RESUME
         -> LOGIN_COMPLETE / LOGIN_FAILED

State is persisted per platform under solves/_platform/<platform>/login_session.json.
State transitions are appended to solves/_platform/<platform>/collab.jsonl.
No credential material is ever written here.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent

STATES = (
    "IDLE",
    "AGENT_LOGIN",
    "AWAITING_HUMAN",
    "HUMAN_LOGIN",
    "AGENT_RESUME",
    "LOGIN_COMPLETE",
    "LOGIN_FAILED",
)
TRANSITIONS = {
    "IDLE": {"AGENT_LOGIN"},
    "AGENT_LOGIN": {"AWAITING_HUMAN", "LOGIN_COMPLETE", "LOGIN_FAILED"},
    "AWAITING_HUMAN": {"HUMAN_LOGIN", "LOGIN_FAILED"},
    "HUMAN_LOGIN": {"AGENT_RESUME", "LOGIN_FAILED"},
    "AGENT_RESUME": {"AWAITING_HUMAN", "LOGIN_COMPLETE", "LOGIN_FAILED"},
    "LOGIN_COMPLETE": {"AGENT_LOGIN"},
    "LOGIN_FAILED": {"AGENT_LOGIN"},
}
DEFAULT_TIMEOUT = 120.0


class LoginFlowError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _safe_platform(platform: str) -> str:
    name = str(platform or "").strip().lower()
    if not name or not all(ch.isalnum() or ch in "-_." for ch in name):
        raise LoginFlowError(f"非法平台名：{platform!r}")
    return name


def platform_dir(platform: str) -> Path:
    return ROOT / "solves" / "_platform" / _safe_platform(platform)


def state_path(platform: str) -> Path:
    return platform_dir(platform) / "login_session.json"


def collab_path(platform: str) -> Path:
    return platform_dir(platform) / "collab.jsonl"


def default_state(platform: str, session_id: str | None = None) -> dict:
    return {
        "version": 1,
        "platform": _safe_platform(platform),
        "session_id": session_id,
        "state": "IDLE",
        "hint": "",
        "trigger": "",
        "awaiting_since": None,
        "timeout_seconds": DEFAULT_TIMEOUT,
        "timeout_notified": False,
        "updated_at": now_iso(),
    }


def load_state(platform: str) -> dict:
    path = state_path(platform)
    if not path.is_file():
        return default_state(platform)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LoginFlowError(f"{path} 不可读：{exc}") from exc
    if not isinstance(data, dict):
        raise LoginFlowError(f"{path} 顶层必须是 object")
    base = default_state(platform)
    base.update(data)
    if base.get("state") not in STATES:
        raise LoginFlowError(f"非法登录状态：{base.get('state')!r}")
    return base


def save_state(platform: str, state: dict) -> None:
    path = state_path(platform)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _append_collab(platform: str, record: dict) -> None:
    path = collab_path(platform)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _transition(platform: str, to_state: str, *, trigger: str, actor: str,
                hint: str | None = None, reason: str = "",
                session_id: str | None = None,
                timeout_seconds: float | None = None) -> dict:
    if to_state not in STATES:
        raise LoginFlowError(f"非法目标状态：{to_state!r}")
    state = load_state(platform)
    if state.get("session_id") is None and session_id:
        state["session_id"] = session_id
    if session_id:
        state["session_id"] = session_id
    if timeout_seconds is not None:
        state["timeout_seconds"] = float(timeout_seconds)
    old = state["state"]

    # Idempotent terminal/duplicate calls: no duplicate collab event.
    if old == to_state and to_state in ("LOGIN_COMPLETE", "LOGIN_FAILED",
                                        "AWAITING_HUMAN", "AGENT_LOGIN"):
        return state
    if to_state not in TRANSITIONS.get(old, set()):
        raise LoginFlowError(f"非法迁移：{old} -> {to_state}（trigger={trigger}）")

    ts = now_iso()
    state["state"] = to_state
    state["updated_at"] = ts
    if to_state == "AWAITING_HUMAN":
        if not state.get("awaiting_since") or old != "AWAITING_HUMAN":
            state["awaiting_since"] = datetime.now().astimezone().isoformat(timespec="seconds")
        state["timeout_notified"] = False
        state["hint"] = hint or state.get("hint") or ""
        state["trigger"] = trigger
    else:
        if to_state in ("LOGIN_COMPLETE", "LOGIN_FAILED"):
            state["awaiting_since"] = None
            state["timeout_notified"] = False
        if hint is not None:
            state["hint"] = hint
        if to_state in ("AGENT_LOGIN", "HUMAN_LOGIN", "AGENT_RESUME"):
            state["trigger"] = trigger
    save_state(platform, state)
    _append_collab(platform, {
        "ts": ts,
        "platform": state["platform"],
        "session_id": state.get("session_id") or f"login-{state['platform']}",
        "from_state": old,
        "to_state": to_state,
        "trigger": trigger,
        "actor": actor,
        "hint": hint or "",
        "reason": reason,
    })
    return state


def begin(platform: str, *, session_id: str | None = None,
          timeout_seconds: float | None = None) -> dict:
    return _transition(platform, "AGENT_LOGIN", trigger="login_begin", actor="agent",
                       session_id=session_id, timeout_seconds=timeout_seconds)


def await_human(platform: str, *, trigger: str, hint: str,
                session_id: str | None = None,
                timeout_seconds: float | None = None) -> dict:
    return _transition(platform, "AWAITING_HUMAN", trigger=trigger or "human_required",
                       actor="agent", hint=hint, session_id=session_id,
                       timeout_seconds=timeout_seconds)


def human_done(platform: str, *, session_id: str | None = None) -> dict:
    """AWAITING_HUMAN -> HUMAN_LOGIN (human has started/completed action)."""
    return _transition(platform, "HUMAN_LOGIN", trigger="human_action_done",
                       actor="human", session_id=session_id)


def resume(platform: str, *, session_id: str | None = None) -> dict:
    """HUMAN_LOGIN -> AGENT_RESUME (agent takes back control)."""
    return _transition(platform, "AGENT_RESUME", trigger="agent_resume",
                       actor="agent", session_id=session_id)


def complete(platform: str, *, session_id: str | None = None) -> dict:
    return _transition(platform, "LOGIN_COMPLETE", trigger="login_success",
                       actor="agent", session_id=session_id)


def fail(platform: str, *, reason: str = "", session_id: str | None = None) -> dict:
    return _transition(platform, "LOGIN_FAILED", trigger="login_failed",
                       actor="agent", reason=reason, session_id=session_id)


def abort(platform: str, *, reason: str = "human_abort",
          session_id: str | None = None) -> dict:
    state = load_state(platform)
    if state["state"] in ("IDLE", "LOGIN_FAILED"):
        return state
    return _transition(platform, "LOGIN_FAILED", trigger=reason,
                       actor="human", reason=reason, session_id=session_id)


def timeout_status(platform: str, *, now: float | None = None,
                   log: bool = True) -> dict:
    """Return state plus human_timeout flag; stays in AWAITING_HUMAN (F-24)."""
    state = load_state(platform)
    out = dict(state)
    out["timed_out"] = False
    if state["state"] != "AWAITING_HUMAN":
        return out
    import time
    from ctf_common import parse_iso
    now_ts = time.time() if now is None else float(now)
    started = parse_iso(state.get("awaiting_since") or "")
    if started is None:
        return out
    elapsed = now_ts - started.timestamp()
    timeout_raw = state.get("timeout_seconds")
    timeout = DEFAULT_TIMEOUT if timeout_raw is None else float(timeout_raw)
    if elapsed >= timeout:
        out["timed_out"] = True
        out["elapsed_seconds"] = round(elapsed, 1)
        if log and not state.get("timeout_notified"):
            state["timeout_notified"] = True
            state["updated_at"] = now_iso()
            save_state(platform, state)
            _append_collab(platform, {
                "ts": now_iso(),
                "platform": state["platform"],
                "session_id": state.get("session_id") or f"login-{state['platform']}",
                "from_state": "AWAITING_HUMAN",
                "to_state": "AWAITING_HUMAN",
                "trigger": "human_timeout",
                "actor": "system",
                "hint": state.get("hint", ""),
                "reason": "HUMAN_TIMEOUT",
            })
    return out


# --------------------------------------------------------------------- cli


def _print_state(state: dict) -> None:
    line = f"状态：{state['state']}"
    if state.get("session_id"):
        line += f"  session_id={state['session_id']}"
    if state.get("timed_out"):
        line += "  HUMAN_TIMEOUT"
    print(line)
    if state.get("hint"):
        print(f"提示：{state['hint']}")
    print(f"trigger：{state.get('trigger', '')}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="login collaboration FSM")
    ap.add_argument("platform")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("status")
    p.add_argument("--json", action="store_true")
    p.add_argument("--timeout", type=float, default=None)  # accepted for compatibility; state keeps timeout
    p.add_argument("--no-timeout-log", action="store_true")

    p = sub.add_parser("begin")
    p.add_argument("--session-id", default=None)
    p.add_argument("--timeout", type=float, default=None)

    p = sub.add_parser("await-human")
    p.add_argument("--hint", default="")
    p.add_argument("--trigger", default="human_required")
    p.add_argument("--session-id", default=None)
    p.add_argument("--timeout", type=float, default=None)

    p = sub.add_parser("human-done")
    p.add_argument("--session-id", default=None)

    p = sub.add_parser("resume")
    p.add_argument("--session-id", default=None)

    p = sub.add_parser("complete")
    p.add_argument("--session-id", default=None)

    p = sub.add_parser("fail")
    p.add_argument("--reason", default="")
    p.add_argument("--session-id", default=None)

    p = sub.add_parser("abort")
    p.add_argument("--reason", default="human_abort")
    p.add_argument("--session-id", default=None)

    p = sub.add_parser("collab-log")
    p.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "status":
            state = load_state(args.platform)
            state = timeout_status(args.platform, log=not args.no_timeout_log)
            if args.timeout is not None:
                state["timeout_seconds"] = args.timeout
            if args.json:
                print(json.dumps(state, ensure_ascii=False, indent=2))
            else:
                _print_state(state)
            return 0
        if args.cmd == "begin":
            state = begin(args.platform, session_id=args.session_id,
                          timeout_seconds=args.timeout)
        elif args.cmd == "await-human":
            state = await_human(args.platform, trigger=args.trigger, hint=args.hint,
                                session_id=args.session_id, timeout_seconds=args.timeout)
        elif args.cmd == "human-done":
            state = human_done(args.platform, session_id=args.session_id)
        elif args.cmd == "resume":
            state = resume(args.platform, session_id=args.session_id)
        elif args.cmd == "complete":
            state = complete(args.platform, session_id=args.session_id)
        elif args.cmd == "fail":
            state = fail(args.platform, reason=args.reason, session_id=args.session_id)
        elif args.cmd == "abort":
            state = abort(args.platform, reason=args.reason, session_id=args.session_id)
        else:
            path = collab_path(args.platform)
            rows = []
            if path.is_file():
                rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                for row in rows:
                    print(f"{row['ts']} {row['from_state']} -> {row['to_state']} "
                          f"[{row['trigger']}] actor={row['actor']} session={row['session_id']}")
            return 0
        if args.json:
            print(json.dumps(state, ensure_ascii=False, indent=2))
        else:
            _print_state(state)
        return 0
    except LoginFlowError as exc:
        print(f"[FAIL] {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
