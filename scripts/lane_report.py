#!/usr/bin/env python3
"""Child-side lane reporting: summary.json, events.jsonl, progress.md.

Subagents write ONLY under solves/<name>/work/lane/<lane_id>/.
The leader later merges these files into state/ via lane_board.py.

Usage:
    python3 scripts/lane_report.py init --solve demo --lane demo-L1
    python3 scripts/lane_report.py summary --solve demo --lane demo-L1 \
        --status running --last-summary "probe SSTI" --confidence medium
    python3 scripts/lane_report.py event --solve demo --lane demo-L1 \
        --phase explore --message "tested {{7*7}}" --action "curl /?name=49"
    python3 scripts/lane_report.py progress --solve demo --lane demo-L1 --line "发现..."
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ctf_common import (
    atomic_write_text,
    load_config,
    now_iso,
    parse_iso,
    read_json,
    resolve_solve,
    write_json,
)

LANE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
STATUSES = ("queued", "running", "waiting", "parked", "aborted", "done", "failed")
CONFIDENCES = ("high", "medium", "low")
PHASES = (
    "triage",
    "direction",
    "tool",
    "explore",
    "finding",
    "stall",
    "loop",
    "human_verify",
    "missing_info",
    "report",
    "other",
)


class LaneError(ValueError):
    pass


def validate_lane_id(lane_id: str) -> str:
    lane_id = str(lane_id or "").strip()
    if not LANE_RE.match(lane_id):
        raise LaneError(f"非法 lane_id：{lane_id!r}（仅允许字母数字 . _ -，最长 64）")
    return lane_id


def lane_dir(solve: Path, lane_id: str) -> Path:
    return Path(solve) / "work" / "lane" / validate_lane_id(lane_id)


def summary_path(solve: Path, lane_id: str) -> Path:
    return lane_dir(solve, lane_id) / "summary.json"


def events_path(solve: Path, lane_id: str) -> Path:
    return lane_dir(solve, lane_id) / "events.jsonl"


def progress_path(solve: Path, lane_id: str) -> Path:
    return lane_dir(solve, lane_id) / "progress.md"


def summary_budget_chars() -> int:
    cfg = load_config()
    tokens = int(((cfg.get("scheduler") or {}).get("parallelism") or {}).get("summary_max_tokens", 200))
    return max(20, tokens) * 4


def truncate_summary(text: str, budget_chars: int | None = None) -> tuple[str, bool]:
    budget = budget_chars if budget_chars is not None else summary_budget_chars()
    text = " ".join(str(text or "").split())
    if len(text) <= budget:
        return text, False
    return text[: max(0, budget - 1)] + "…", True


def init_lane(
    solve: Path,
    lane_id: str,
    *,
    problem: str = "",
    resource_type: str = "unknown",
    session_id: str = "",
    status: str = "running",
    started_at: str | None = None,
) -> dict:
    solve = Path(solve)
    d = lane_dir(solve, lane_id)
    d.mkdir(parents=True, exist_ok=True)
    path = summary_path(solve, lane_id)
    existing = {}
    if path.is_file():
        try:
            existing = read_json(path)
        except Exception:
            existing = {}
    now = now_iso()
    summary = {
        "lane_id": lane_id,
        "problem": problem or solve.name,
        "resource_type": resource_type or existing.get("resource_type") or "unknown",
        "session_id": session_id or existing.get("session_id", ""),
        "status": status,
        "elapsed": int(existing.get("elapsed", 0) or 0),
        "last_summary": existing.get("last_summary", ""),
        "last_summary_truncated": bool(existing.get("last_summary_truncated", False)),
        "confidence": existing.get("confidence", "medium"),
        "needs_human": bool(existing.get("needs_human", False)),
        "phase": existing.get("phase", "triage"),
        "direction": existing.get("direction", ""),
        "started_at": started_at or existing.get("started_at") or now,
        "updated_at": now,
        "pointer": f"work/lane/{lane_id}/progress.md",
    }
    write_json(path, summary)
    if not events_path(solve, lane_id).exists():
        events_path(solve, lane_id).touch()
    if not progress_path(solve, lane_id).exists():
        atomic_write_text(progress_path(solve, lane_id), f"# lane {lane_id} progress\n\n")
    return summary


def read_summary(solve: Path, lane_id: str) -> dict:
    path = summary_path(solve, lane_id)
    if not path.is_file():
        raise LaneError(f"lane summary 不存在：{lane_id}（先 init）")
    try:
        data = read_json(path)
    except Exception as exc:
        raise LaneError(f"lane summary 不可读：{exc}")
    if not isinstance(data, dict):
        raise LaneError("lane summary 必须是 JSON object")
    return data


def update_summary(solve: Path, lane_id: str, **fields) -> dict:
    data = read_summary(solve, lane_id)
    if "status" in fields and fields["status"] is not None:
        if fields["status"] not in STATUSES:
            raise LaneError(f"status 必须是 {'/'.join(STATUSES)}")
        data["status"] = fields["status"]
    if "confidence" in fields and fields["confidence"] is not None:
        if fields["confidence"] not in CONFIDENCES:
            raise LaneError(f"confidence 必须是 {'/'.join(CONFIDENCES)}")
        data["confidence"] = fields["confidence"]
    if fields.get("last_summary") is not None:
        text, truncated = truncate_summary(fields["last_summary"])
        data["last_summary"] = text
        data["last_summary_truncated"] = truncated
    if fields.get("elapsed") is not None:
        data["elapsed"] = max(0, int(fields["elapsed"]))
    if fields.get("needs_human") is not None:
        data["needs_human"] = bool(fields["needs_human"])
    for key in ("phase", "direction", "session_id", "problem", "resource_type"):
        if fields.get(key):
            data[key] = str(fields[key])
    data["updated_at"] = now_iso()
    write_json(summary_path(solve, lane_id), data)
    return data


def append_event(
    solve: Path,
    lane_id: str,
    *,
    phase: str = "other",
    message: str = "",
    action: str = "",
    command: str = "",
    error: str = "",
    direction: str = "",
    ts: float | None = None,
) -> dict:
    phase = str(phase or "other").strip().lower()
    if phase not in PHASES:
        phase = "other"
    now = str(ts) if ts is not None else None
    if now is not None:
        # numeric epoch string; keep ISO for consistent parsing
        from datetime import datetime

        now = datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec="seconds")
    record = {
        "ts": now or now_iso(),
        "phase": phase,
        "message": str(message or "")[:1000],
    }
    for key, value in (("action", action), ("command", command), ("error", error), ("direction", direction)):
        if value:
            record[key] = str(value)[:1000]
        else:
            record[key] = ""
    path = events_path(solve, lane_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def append_progress(solve: Path, lane_id: str, line: str) -> None:
    path = progress_path(solve, lane_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        atomic_write_text(path, f"# lane {lane_id} progress\n\n")
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"- {now_iso()} {line}\n")


def read_events(solve: Path, lane_id: str) -> list[dict]:
    path = events_path(solve, lane_id)
    if not path.is_file():
        return []
    out: list[dict] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            out.append(record)
    return out


def event_epoch(record: dict) -> float | None:
    dt = parse_iso(str(record.get("ts") or ""))
    return dt.timestamp() if dt is not None else None


# ------------------------------------------------------------------------- cli


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="child-side lane reporting")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init")
    p.add_argument("--solve", required=True)
    p.add_argument("--lane", required=True)
    p.add_argument("--problem", default="")
    p.add_argument("--resource-type", default="unknown")
    p.add_argument("--session-id", default="")
    p.set_defaults(func=_cmd_init)

    p = sub.add_parser("summary")
    p.add_argument("--solve", required=True)
    p.add_argument("--lane", required=True)
    p.add_argument("--status", default=None)
    p.add_argument("--last-summary", default=None)
    p.add_argument("--confidence", default=None)
    p.add_argument("--needs-human", default=None)
    p.add_argument("--elapsed", type=int, default=None)
    p.add_argument("--phase", default=None)
    p.add_argument("--direction", default=None)
    p.set_defaults(func=_cmd_summary)

    p = sub.add_parser("event")
    p.add_argument("--solve", required=True)
    p.add_argument("--lane", required=True)
    p.add_argument("--phase", default="other")
    p.add_argument("--message", default="")
    p.add_argument("--action", default="")
    p.add_argument("--command", default="")
    p.add_argument("--error", default="")
    p.add_argument("--direction", default="")
    p.set_defaults(func=_cmd_event)

    p = sub.add_parser("progress")
    p.add_argument("--solve", required=True)
    p.add_argument("--lane", required=True)
    p.add_argument("--line", required=True)
    p.set_defaults(func=_cmd_progress)

    p = sub.add_parser("show")
    p.add_argument("--solve", required=True)
    p.add_argument("--lane", required=True)
    p.set_defaults(func=_cmd_show)
    return ap


def _cmd_init(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        data = init_lane(
            solve,
            args.lane,
            problem=args.problem,
            resource_type=args.resource_type,
            session_id=args.session_id,
        )
    except LaneError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def _cmd_summary(args) -> int:
    solve = resolve_solve(args.solve)
    needs_human = None
    if args.needs_human is not None:
        needs_human = str(args.needs_human).lower() in ("1", "true", "yes")
    try:
        data = update_summary(
            solve,
            args.lane,
            status=args.status,
            last_summary=args.last_summary,
            confidence=args.confidence,
            needs_human=needs_human,
            elapsed=args.elapsed,
            phase=args.phase,
            direction=args.direction,
        )
    except LaneError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def _cmd_event(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        rec = append_event(
            solve,
            args.lane,
            phase=args.phase,
            message=args.message,
            action=args.action,
            command=args.command,
            error=args.error,
            direction=args.direction,
        )
    except LaneError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(json.dumps(rec, ensure_ascii=False))
    return 0


def _cmd_progress(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        append_progress(solve, args.lane, args.line)
    except LaneError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"[ OK ] progress -> work/lane/{args.lane}/progress.md")
    return 0


def _cmd_show(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        data = read_summary(solve, args.lane)
    except LaneError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
