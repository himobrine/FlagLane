#!/usr/bin/env python3
"""Append-only task event stream (state/events.jsonl).

The human-readable journal.md stays the primary record. This module adds the
structured P2 event stream consumed by the external scheduler and replay.

Usage:
    python3 scripts/events.py emit <solve> --event checkpoint --payload '{"note":"..."}'
    python3 scripts/events.py list <solve> [--json]
    python3 scripts/events.py validate <solve>
    python3 scripts/events.py replay <solve> [--json] [--out report.md]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ctf_common import now_iso, parse_iso, read_json, resolve_solve  # noqa: E402

EVENT_FIELDS = ("ts", "task_id", "event", "actor", "payload", "status")
CORE_EVENTS = ("tool_done", "timeout", "error", "rate_limit", "checkpoint")
EVENT_RE = re.compile(r"^[a-z][a-z0-9_.-]*$")


class EventError(ValueError):
    pass


def events_path(solve: Path) -> Path:
    return Path(solve) / "state" / "events.jsonl"


def validate_event(record: dict) -> list[str]:
    errors: list[str] = []
    for field in EVENT_FIELDS:
        if field not in record:
            errors.append(f"missing field: {field}")
    if errors:
        return errors
    if not isinstance(record["ts"], str) or parse_iso(record["ts"]) is None:
        errors.append("ts must be ISO-8601")
    if not isinstance(record["task_id"], str) or not record["task_id"]:
        errors.append("task_id must be a non-empty string")
    if not isinstance(record["event"], str) or not EVENT_RE.match(record["event"]):
        errors.append("event must match ^[a-z][a-z0-9_.-]*$")
    if not isinstance(record["actor"], str) or not record["actor"]:
        errors.append("actor must be a non-empty string")
    if not isinstance(record["payload"], dict):
        errors.append("payload must be a JSON object")
    if not isinstance(record["status"], str) or not record["status"]:
        errors.append("status must be a non-empty string")
    return errors


def emit_event(
    solve: Path,
    event: str,
    actor: str = "leader",
    payload: dict | None = None,
    status: str = "ok",
    task_id: str | None = None,
    now: str | None = None,
) -> dict:
    solve = Path(solve)
    if not EVENT_RE.match(event or ""):
        raise EventError(f"invalid event name: {event!r}")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise EventError("payload must be a dict")
    record = {
        "ts": now or now_iso(),
        "task_id": task_id or solve.name,
        "event": event,
        "actor": actor,
        "payload": payload,
        "status": status,
    }
    errors = validate_event(record)
    if errors:
        raise EventError("; ".join(errors))
    path = events_path(solve)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def load_events(solve: Path) -> tuple[list[dict], list[str]]:
    path = events_path(solve)
    events: list[dict] = []
    errors: list[str] = []
    if not path.is_file():
        return events, errors
    for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"line {lineno}: invalid JSON: {exc}")
            continue
        if not isinstance(record, dict):
            errors.append(f"line {lineno}: not a JSON object")
            continue
        errs = validate_event(record)
        if errs:
            errors.extend(f"line {lineno}: {e}" for e in errs)
            continue
        events.append(record)
    return events, errors


def validate_events(solve: Path) -> tuple[list[dict], list[str]]:
    return load_events(solve)


def replay(solve: Path) -> dict:
    solve = Path(solve)
    events, errors = load_events(solve)
    counts: dict[str, int] = {}
    for ev in events:
        counts[ev["event"]] = counts.get(ev["event"], 0) + 1

    facts = []
    index = solve / "facts" / "index.json"
    if index.is_file():
        try:
            data = read_json(index)
            facts = data.get("facts", []) if isinstance(data, dict) else []
        except Exception:
            facts = []

    revisions = sorted(p.name for p in (solve / "state").glob("revision-*.md")) if (solve / "state").is_dir() else []
    journal = solve / "journal.md"
    decisions_path = solve / "state" / "decisions.md"
    decisions: list[str] = []
    if decisions_path.is_file():
        decisions = [
            line.strip()
            for line in decisions_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
    return {
        "solve": solve.name,
        "task_id": solve.name,
        "events": events,
        "event_count": len(events),
        "counts": counts,
        "errors": errors,
        "facts": facts,
        "revisions": revisions,
        "decisions": decisions,
        "journal_present": journal.is_file(),
    }


def render_replay(result: dict) -> str:
    lines = [
        f"# Replay · {result['solve']}",
        "",
        f"- task_id: `{result['task_id']}`",
        f"- events: {result['event_count']}",
        f"- facts: {len(result['facts'])}",
        f"- revisions: {', '.join(result['revisions']) if result['revisions'] else '（无）'}",
        "",
        "## Event timeline",
        "",
    ]
    if result["errors"]:
        lines.append("### Errors")
        lines.append("")
        lines.extend(f"- {e}" for e in result["errors"])
        lines.append("")
    if not result["events"]:
        lines.append("（无事件）")
    else:
        for ev in result["events"]:
            payload = json.dumps(ev["payload"], ensure_ascii=False, sort_keys=True)
            lines.append(
                f"- `{ev['ts']}` **{ev['event']}** [{ev['status']}] "
                f"actor={ev['actor']} payload={payload}"
            )
    lines.append("")
    lines.append("## Decisions")
    lines.append("")
    if not result.get("decisions"):
        lines.append("（无决策记录）")
    else:
        lines.extend(f"- {d}" for d in result["decisions"])
    lines.append("")
    lines.append("## Facts (title/summary layer)")
    lines.append("")
    if not result["facts"]:
        lines.append("（无 fact）")
    else:
        for fact in result["facts"]:
            lines.append(
                f"- [{fact.get('id')}] {fact.get('status')} "
                f"{fact.get('title', '')} — {fact.get('summary', '')}"
            )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="task event stream")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("emit")
    p.add_argument("solve")
    p.add_argument("--event", required=True)
    p.add_argument("--actor", default="leader")
    p.add_argument("--status", default="ok")
    p.add_argument("--payload", default="{}", help="JSON object")
    p.add_argument("--task-id", default=None)

    p = sub.add_parser("list")
    p.add_argument("solve")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("validate")
    p.add_argument("solve")

    p = sub.add_parser("replay")
    p.add_argument("solve")
    p.add_argument("--json", action="store_true")
    p.add_argument("--out", default=None)

    args = ap.parse_args(argv)
    solve = resolve_solve(args.solve)
    if not solve.is_dir():
        print(f"[FAIL] 目录不存在：{solve}", file=sys.stderr)
        return 1

    if args.cmd == "emit":
        try:
            payload = json.loads(args.payload)
        except json.JSONDecodeError as exc:
            print(f"[FAIL] payload 不是合法 JSON：{exc}", file=sys.stderr)
            return 1
        try:
            record = emit_event(
                solve,
                args.event,
                actor=args.actor,
                payload=payload,
                status=args.status,
                task_id=args.task_id,
            )
        except EventError as exc:
            print(f"[FAIL] {exc}", file=sys.stderr)
            return 1
        print(json.dumps(record, ensure_ascii=False))
        return 0

    if args.cmd == "list":
        events, errors = load_events(solve)
        if args.json:
            print(json.dumps({"events": events, "errors": errors}, ensure_ascii=False, indent=2))
        else:
            for ev in events:
                print(
                    f"{ev['ts']}\t{ev['event']}\t{ev['actor']}\t{ev['status']}\t"
                    f"{json.dumps(ev['payload'], ensure_ascii=False)}"
                )
        return 1 if errors else 0

    if args.cmd == "validate":
        _, errors = validate_events(solve)
        if errors:
            for err in errors:
                print(f"[FAIL] {err}")
            return 1
        print("[ OK ] events schema valid")
        return 0

    result = replay(solve)
    text = render_replay(result)
    if args.out:
        out = Path(args.out).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"[ OK ] replay -> {out}")
    elif args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(text)
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
