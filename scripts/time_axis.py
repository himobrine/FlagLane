#!/usr/bin/env python3
"""Unified wall / blocked / effective time accounting for FlagLane.

The same event stream (`state/events.jsonl`) is consumed by the scheduler,
lane board and session analyzer.  Keeping the arithmetic here avoids the
classic blind spot where `timebox`, task timeout and `decisions.md t+` use
three different clocks.

All functions are pure/read-only; they never mutate solve state.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


def parse_ts(value) -> float | None:
    """Parse ISO-8601 string (or epoch seconds/ms) into epoch seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        # opencode timestamps are milliseconds; event epochs are seconds.
        if abs(number) > 1e11:
            number /= 1000.0
        return number
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    clean = []
    for start, end in intervals:
        if start is None or end is None or end <= start:
            continue
        clean.append((float(start), float(end)))
    clean.sort()
    merged: list[tuple[float, float]] = []
    for start, end in clean:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _total(intervals: list[tuple[float, float]]) -> float:
    return sum(end - start for start, end in _merge_intervals(intervals))


def summarize_events(
    events: list[dict],
    *,
    start: float | None = None,
    end: float | None = None,
    now: float | None = None,
) -> dict:
    """Compute wall/blocked/effective/queue/exec from a solve event stream.

    Recognised intervals:
      blocked: gate_wait_start/gate_wait_end, legacy gate_waiting/gate_granted,
               cooldown_start/cooldown_end, legacy rate_limit(cooldown_seconds)
      queue:   queue_enter/queue_leave or legacy enqueue -> lane_start
      exec:    lane_start -> tool_done/timeout/error
    """
    rows = sorted(
        (e for e in events if isinstance(e, dict)),
        key=lambda e: parse_ts(e.get("ts")) or 0.0,
    )
    times = [parse_ts(e.get("ts")) for e in rows]
    times = [t for t in times if t is not None]
    if start is None:
        start = min(times) if times else None
    if end is None:
        end = max(times) if times else None
    if end is not None and now is not None:
        end = max(float(end), float(now))
    wall = max(0.0, float(end) - float(start)) if start is not None and end is not None else 0.0

    blocked_intervals: list[tuple[float, float]] = []
    queue_intervals: list[tuple[float, float]] = []
    exec_intervals: list[tuple[float, float]] = []
    waits: list[dict] = []

    gate_starts: dict[str, tuple[float, str]] = {}
    queue_starts: dict[str, float] = {}
    cooldown_starts: dict[str, float] = {}
    running_starts: dict[str, tuple[float, str]] = {}
    task_ids_by_lane: dict[str, str] = {}

    for ev in rows:
        ts = parse_ts(ev.get("ts"))
        if ts is None:
            continue
        name = str(ev.get("event") or "")
        payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
        task = str(payload.get("task") or payload.get("task_id") or ev.get("task_id") or "")
        lane = str(payload.get("lane_id") or payload.get("lane") or "")
        lane_key = lane or task
        if lane and task:
            task_ids_by_lane[lane] = task

        if name in ("gate_wait_start", "gate_waiting"):
            rec = (ts, str(payload.get("wait_reason") or payload.get("reason") or "unknown"))
            if lane_key not in gate_starts:
                gate_starts[lane_key] = rec
        elif name in ("gate_wait_end", "gate_granted"):
            if lane_key in gate_starts:
                begin, reason = gate_starts.pop(lane_key)
                seconds = float(payload.get("wait_seconds", max(0.0, ts - begin)) or 0.0)
                blocked_intervals.append((begin, ts if ts >= begin else begin))
                waits.append({
                    "lane_id": lane_key,
                    "reason": reason,
                    "seconds": round(seconds, 3),
                    "start": begin,
                    "end": ts if ts >= begin else begin,
                })
        elif name == "cooldown_start":
            cooldown_starts[task or lane_key] = ts
        elif name == "cooldown_end":
            key = task or lane_key
            if key in cooldown_starts:
                begin = cooldown_starts.pop(key)
                blocked_intervals.append((begin, ts))
        elif name == "rate_limit":
            cd = payload.get("cooldown_seconds")
            if cd and not payload.get("retries_exhausted"):
                try:
                    blocked_intervals.append((ts, ts + float(cd)))
                except (TypeError, ValueError):
                    pass
        elif name in ("queue_enter", "enqueue"):
            key = task or lane_key
            if key and key not in queue_starts:
                queue_starts[key] = ts
        elif name in ("queue_leave", "lane_start"):
            key = task or lane_key
            if key in queue_starts:
                begin = queue_starts.pop(key)
                queue_intervals.append((begin, ts))
            if name == "lane_start" and task:
                running_starts[task] = (ts, lane)
        elif name in ("tool_done", "timeout", "error"):
            key = task or lane_key
            if key in running_starts:
                begin, _lane = running_starts.pop(key)
                exec_intervals.append((begin, ts))

    blocked = _total(blocked_intervals)
    queue = _total(queue_intervals)
    execute = _total(exec_intervals)
    effective = max(0.0, wall - blocked) if wall else 0.0
    return {
        "start": start,
        "end": end,
        "wall_seconds": round(wall, 3),
        "blocked_seconds": round(blocked, 3),
        "queue_seconds": round(queue, 3),
        "exec_seconds": round(execute, 3),
        "effective_seconds": round(effective, 3),
        "waits": waits,
        "blocked_intervals": blocked_intervals,
    }


def load_solve_events(solve: Path) -> list[dict]:
    path = Path(solve) / "state" / "events.jsonl"
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def solve_time_summary(solve: Path, *, now: float | None = None) -> dict:
    events = load_solve_events(solve)
    return summarize_events(events, now=now)


def solve_effective_seconds(solve: Path, *, now: float | None = None) -> float | None:
    """Effective seconds if the solve has scheduler timing events, else None."""
    events = load_solve_events(solve)
    names = {str(e.get("event") or "") for e in events}
    timing = {
        "gate_wait_start", "gate_wait_end", "gate_waiting", "gate_granted",
        "lane_start", "queue_enter", "queue_leave", "cooldown_start", "cooldown_end",
    }
    if not (names & timing):
        return None
    return summarize_events(events, now=now)["effective_seconds"]


def task_times(task: dict, now: float) -> dict:
    """Derive wall/blocked/exec for a scheduler task, including open stages."""
    created = task.get("created_epoch")
    if created is None:
        created = parse_ts(task.get("created_at"))
    wall = max(0.0, now - float(created)) if created is not None else 0.0
    blocked = float(task.get("blocked_seconds", 0) or 0)
    if task.get("stage") == "blocked":
        since = task.get("stage_since")
        if since is not None:
            blocked += max(0.0, now - float(since))
    queued = float(task.get("queued_seconds", 0) or 0)
    if task.get("stage") == "queued":
        since = task.get("stage_since")
        if since is not None:
            queued += max(0.0, now - float(since))
    execute = float(task.get("exec_seconds", 0) or 0)
    if task.get("stage") == "running":
        since = task.get("stage_since")
        if since is not None:
            execute += max(0.0, now - float(since))
    effective = max(0.0, wall - blocked)
    return {
        "wall_seconds": wall,
        "blocked_seconds": blocked,
        "queued_seconds": queued,
        "exec_seconds": execute,
        "effective_seconds": effective,
    }
