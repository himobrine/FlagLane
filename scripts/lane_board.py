#!/usr/bin/env python3
"""Leader-side lane board: merge child reports, render bounded status lines,
and detect drift / tunnel-vision signals.

Usage:
    python3 scripts/lane_board.py register --solve demo --lane demo-L1 --resource-type env
    python3 scripts/lane_board.py merge --solve demo
    python3 scripts/lane_board.py render --solve demo [--all]
    python3 scripts/lane_board.py check-drift --solve demo [--dry-run]
    python3 scripts/lane_board.py reset-drift --solve demo --lane demo-L1
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from datetime import datetime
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
import events as events_mod
import lane_report

THROTTLE_SECONDS = 30
TERMINAL_OVERRIDES = ("aborted", "parked")


def _now_epoch(now: str | None = None) -> float:
    if now:
        dt = parse_iso(now)
        if dt is not None:
            return dt.timestamp()
    return datetime.now().astimezone().timestamp()


def _now_iso_arg(now: str | None = None) -> str:
    return now or now_iso()


def _sched_cfg() -> dict:
    return load_config().get("scheduler") or {}


def _drift_cfg() -> dict:
    return _sched_cfg().get("drift") or {}


def _para_cfg() -> dict:
    return _sched_cfg().get("parallelism") or {}


def state_dir(solve: Path) -> Path:
    return Path(solve) / "state"


def _read(path: Path, default):
    if not path.is_file():
        return default
    try:
        data = read_json(path)
        return data if isinstance(data, type(default)) else default
    except Exception:
        return default


def load_scheduling(solve: Path) -> dict:
    return _read(state_dir(solve) / "scheduling.json", {})


def load_summary_state(solve: Path) -> dict:
    data = _read(state_dir(solve) / "summary.json", {})
    data.setdefault("lanes", {})
    return data


def load_lanes_state(solve: Path) -> dict:
    data = _read(state_dir(solve) / "lanes.json", {})
    data.setdefault("lanes", {})
    return data


def load_gates_state(solve: Path) -> dict:
    data = _read(state_dir(solve) / "gates.json", {})
    data.setdefault("gates", [])
    return data


def save_summary_state(solve: Path, data: dict) -> None:
    write_json(state_dir(solve) / "summary.json", data)


def save_lanes_state(solve: Path, data: dict) -> None:
    write_json(state_dir(solve) / "lanes.json", data)


def save_gates_state(solve: Path, data: dict) -> None:
    write_json(state_dir(solve) / "gates.json", data)


def fact_count(solve: Path) -> int:
    index = _read(Path(solve) / "facts" / "index.json", {})
    facts = index.get("facts")
    if isinstance(facts, list):
        return len(facts)
    return 0


def _get_lane_entry(lanes: dict, lane_id: str) -> dict:
    entry = lanes.setdefault(lane_id, {})
    entry.setdefault("drift", {})
    return entry


def _emit(solve: Path, event: str, payload: dict, actor: str = "leader", status: str = "ok") -> None:
    try:
        events_mod.emit_event(solve, event, actor=actor, payload=payload, status=status)
    except Exception as exc:  # event logging must never break the board
        print(f"[WARN] event emit failed ({event}): {exc}", file=sys.stderr)


# ----------------------------------------------------------------- register


def register(
    solve: Path,
    lane_id: str,
    resource_type: str = "unknown",
    *,
    session_id: str = "",
    token: str = "",
    kind: str = "hypothesis",
) -> dict:
    solve = Path(solve)
    lane_id = lane_report.validate_lane_id(lane_id)
    state_dir(solve).mkdir(parents=True, exist_ok=True)
    scheduling = load_scheduling(solve)
    if resource_type in ("env", "attachment") and not scheduling.get("resource_type"):
        scheduling["resource_type"] = resource_type
    scheduling.setdefault("problem", solve.name)
    if not scheduling.get("resource_type"):
        scheduling["resource_type"] = resource_type or "unknown"
    write_json(state_dir(solve) / "scheduling.json", scheduling)

    lanes_state = load_lanes_state(solve)
    now = now_iso()
    entry = _get_lane_entry(lanes_state["lanes"], lane_id)
    entry.update(
        {
            "lane_id": lane_id,
            "problem": solve.name,
            "resource_type": resource_type or scheduling.get("resource_type") or "unknown",
            "kind": kind,
            "updated_at": now,
        }
    )
    if session_id:
        entry["session_id"] = session_id
    if token:
        entry["token"] = token
    entry.setdefault("created_at", now)
    drift = entry.setdefault("drift", {})
    drift.setdefault("fact_baseline", fact_count(solve))
    events = lane_report.read_events(solve, lane_id)
    drift.setdefault("event_cursor", len(events))
    drift.setdefault("push_count", 0)
    drift.setdefault("level", "none")
    drift.setdefault("signals", [])
    save_lanes_state(solve, lanes_state)

    if not lane_report.summary_path(solve, lane_id).is_file():
        lane_report.init_lane(
            solve,
            lane_id,
            problem=solve.name,
            resource_type=entry["resource_type"],
            session_id=session_id,
        )
    data = merge(solve)
    return data["lanes"].get(lane_id, {})


# ------------------------------------------------------------------- merge


def _events_to_progress(solve: Path) -> str:
    lines = ["# merged lane progress（来自 work/lane/*/events.jsonl，供钻取）", ""]
    lane_root = Path(solve) / "work" / "lane"
    if not lane_root.is_dir():
        return "\n".join(lines) + "\n"
    for lane_dir in sorted(p for p in lane_root.iterdir() if p.is_dir()):
        lane_id = lane_dir.name
        events = lane_report.read_events(solve, lane_id)
        last: dict[tuple[str, str], float] = {}
        for ev in events:
            ts = lane_report.event_epoch(ev)
            key = (str(ev.get("phase", "")), str(ev.get("message", "")))
            if ts is not None and key in last and ts - last[key] < THROTTLE_SECONDS:
                continue
            if ts is not None:
                last[key] = ts
            bits = [f"- {ev.get('ts', '')} [{lane_id}] {ev.get('phase', 'other')}"]
            if ev.get("message"):
                bits.append(str(ev["message"]))
            for k in ("action", "command", "error", "direction"):
                if ev.get(k):
                    bits.append(f"{k}={ev[k]}")
            lines.append(" ".join(bits))
    return "\n".join(lines) + "\n"


def merge(solve: Path) -> dict:
    solve = Path(solve)
    scheduling = load_scheduling(solve)
    existing = load_summary_state(solve)
    old_lanes = existing.get("lanes") or {}
    lanes_state = load_lanes_state(solve)
    lane_root = Path(solve) / "work" / "lane"
    merged: dict[str, dict] = dict(old_lanes)

    if lane_root.is_dir():
        for lane_dir in sorted(p for p in lane_root.iterdir() if p.is_dir()):
            lane_id = lane_dir.name
            sp = lane_dir / "summary.json"
            if not sp.is_file():
                continue
            try:
                child = read_json(sp)
            except Exception:
                continue
            if not isinstance(child, dict):
                continue
            prev = dict(merged.get(lane_id) or {})
            lane = {
                "lane_id": lane_id,
                "problem": child.get("problem") or solve.name,
                "resource_type": child.get("resource_type")
                or (lanes_state["lanes"].get(lane_id) or {}).get("resource_type")
                or scheduling.get("resource_type")
                or "unknown",
                "status": child.get("status") or prev.get("status") or "running",
                "elapsed": int(child.get("elapsed", prev.get("elapsed", 0)) or 0),
                "last_summary": child.get("last_summary", prev.get("last_summary", "")),
                "last_summary_truncated": bool(child.get("last_summary_truncated", False)),
                "confidence": child.get("confidence", prev.get("confidence", "medium")),
                "needs_human": bool(prev.get("needs_human", False)),
                "phase": child.get("phase", prev.get("phase", "")),
                "direction": child.get("direction", prev.get("direction", "")),
                "session_id": child.get("session_id") or prev.get("session_id", ""),
                "started_at": child.get("started_at") or prev.get("started_at", ""),
                "updated_at": child.get("updated_at") or prev.get("updated_at", ""),
                "pointer": f"work/lane/{lane_id}/progress.md",
            }
            if child.get("needs_human"):
                lane["needs_human"] = True
            # respect leader terminal override unless child wrote after it
            override = prev.get("status_override")
            if override in TERMINAL_OVERRIDES:
                override_at = parse_iso(str(prev.get("override_at") or ""))
                child_at = parse_iso(str(child.get("updated_at") or ""))
                if override == "aborted" or override_at is None or child_at is None or child_at <= override_at:
                    lane["status"] = override
                    lane["reason"] = prev.get("reason", "")
                    lane["status_override"] = override
                    lane["override_at"] = prev.get("override_at")
                else:
                    lane.pop("status_override", None)
            if "drift" in prev:
                lane["drift"] = prev["drift"]
            merged[lane_id] = lane

    data = {
        "generated_at": now_iso(),
        "problem": solve.name,
        "resource_type": scheduling.get("resource_type") or "unknown",
        "lanes": merged,
    }
    save_summary_state(solve, data)
    atomic_write_text(state_dir(solve) / "progress.md", _events_to_progress(solve))
    return data


# ------------------------------------------------------------------ render


def _effective_resource_type(solve: Path, lanes_data: dict, summary_lane: dict) -> str:
    return str(
        summary_lane.get("resource_type")
        or lanes_data["lanes"].get(summary_lane.get("lane_id", ""), {}).get("resource_type")
        or (load_scheduling(solve).get("resource_type"))
        or "unknown"
    )


def render(solve: Path, all_lanes: bool = False) -> list[str]:
    solve = Path(solve)
    data = merge(solve)
    budget = lane_report.summary_budget_chars()
    display_path = state_dir(solve) / "display.json"
    display = _read(display_path, {})
    last_sig = display.get("signatures") or {}
    lanes_state = load_lanes_state(solve)
    lines: list[str] = []
    new_sig: dict[str, str] = {}
    for lane_id, lane in sorted(data["lanes"].items()):
        drift = lane.get("drift") or {}
        elapsed = int(lane.get("elapsed", 0) or 0)
        summary, truncated = lane_report.truncate_summary(lane.get("last_summary", ""), budget)
        if truncated:
            summary += f" (see {lane.get('pointer', '')})"
        rt = _effective_resource_type(solve, lanes_state, lane)
        drift_bits = ""
        if drift.get("level") and drift.get("level") != "none":
            drift_bits = f" drift={drift.get('level')}({','.join(drift.get('signals') or [])})"
        sig = json.dumps(
            [
                lane.get("status"),
                summary,
                bool(lane.get("needs_human")),
                drift.get("level"),
                drift.get("signals") or [],
                elapsed // 60,
            ],
            ensure_ascii=False,
        )
        new_sig[lane_id] = sig
        if not all_lanes and last_sig.get(lane_id) == sig:
            continue
        mark = " needs_human!" if lane.get("needs_human") else ""
        line = (
            f"[{lane_id}] {lane.get('problem', solve.name)} {rt} {lane.get('status', 'running')} "
            f"elapsed={elapsed}s | {summary}{drift_bits}{mark}"
        )
        lines.append(line)
    display["signatures"] = new_sig
    write_json(display_path, display)
    return lines


# -------------------------------------------------------------- drift check


def _norm_action(ev: dict) -> str:
    raw = ev.get("command") or ev.get("action") or ev.get("message") or ""
    return re.sub(r"\s+", " ", str(raw).strip().lower())


def _error_fingerprint(ev: dict) -> str:
    raw = str(ev.get("error") or "").strip().lower()
    if not raw:
        return ""
    raw = re.sub(r"[0-9a-f]{6,}", "<hex>", raw)
    raw = re.sub(r"\d+", "<n>", raw)
    return re.sub(r"\s+", " ", raw)


def _median_completed_elapsed(data: dict) -> float:
    vals = [
        float(lane.get("elapsed", 0) or 0)
        for lane in (data.get("lanes") or {}).values()
        if lane.get("status") == "done" and float(lane.get("elapsed", 0) or 0) > 0
    ]
    return float(statistics.median(vals)) if vals else 0.0


def _lane_signals(solve: Path, lane_id: str, lane: dict, entry: dict, fact_n: int, baseline_s: float, now_epoch: float) -> tuple[list[str], dict, int]:
    """Return (signals, drift_state, total_event_count)."""
    drift_cfg = _drift_cfg()
    cfg = _sched_cfg()
    drift = dict(entry.get("drift") or {})
    events = lane_report.read_events(solve, lane_id)
    cursor = int(drift.get("event_cursor", 0) or 0)
    steps = events[cursor:]
    fact_baseline = int(drift.get("fact_baseline", 0) or 0)
    new_fact = fact_n > fact_baseline

    signals: list[str] = []
    if not new_fact:
        if len(steps) >= int(drift_cfg.get("no_new_fact_progress_events", 5)):
            signals.append("stall")
        repeat_th = int(drift_cfg.get("loop_repeat_threshold", 3))
        # repeated action / command signature
        norm = [_norm_action(ev) for ev in steps if _norm_action(ev)]
        if norm:
            run = 1
            best = 1
            for prev, cur in zip(norm, norm[1:]):
                run = run + 1 if cur == prev else 1
                best = max(best, run)
            if best >= repeat_th:
                signals.append("loop_repeat")
        # repeated error fingerprint
        errs = [fp for fp in (_error_fingerprint(ev) for ev in steps) if fp]
        if errs:
            counts: dict[str, int] = {}
            for fp in errs:
                counts[fp] = counts.get(fp, 0) + 1
            if max(counts.values()) >= max(2, repeat_th):
                signals.append("loop_error")
        # direction oscillation without new fact
        dirs = [str(ev.get("direction")) for ev in steps if ev.get("direction")]
        transitions = sum(1 for a, b in zip(dirs, dirs[1:]) if a != b)
        if transitions >= int(drift_cfg.get("oscillation_rounds", 2)) * 2:
            signals.append("oscillation")
    if str(lane.get("confidence") or "").lower() == "low":
        signals.append("confidence_low")
    elapsed = float(lane.get("elapsed", 0) or 0)
    if elapsed > float(drift_cfg.get("resource_multiplier", 2.0)) * baseline_s and elapsed > 0:
        signals.append("resource")

    if new_fact:
        drift = {
            "fact_baseline": fact_n,
            "event_cursor": len(events),
            "push_count": 0,
            "level": "none",
            "signals": [],
            "first_seen": None,
            "last_push_at": None,
            "pushed_event_cursor": None,
        }
        return [], drift, len(events)

    drift.setdefault("fact_baseline", fact_baseline)
    drift["no_new_fact_steps"] = len(steps)
    return signals, drift, len(events)


def check_drift(solve: Path, now: str | None = None, dry_run: bool = False) -> dict:
    solve = Path(solve)
    data = merge(solve)
    lanes_state = load_lanes_state(solve)
    cfg = _sched_cfg()
    drift_cfg = _drift_cfg()
    fact_n = fact_count(solve)
    baseline_s = max(
        _median_completed_elapsed(data),
        float(cfg.get("default_lane_timeout_min", 3)) * 60.0,
    )
    now_epoch = _now_epoch(now)
    actions: list[dict] = []
    report: dict[str, dict] = {}

    for lane_id, lane in sorted((data.get("lanes") or {}).items()):
        if lane.get("status") in ("aborted", "done", "failed", "parked"):
            continue
        entry = _get_lane_entry(lanes_state["lanes"], lane_id)
        entry.update(
            {
                "lane_id": lane_id,
                "problem": solve.name,
                "resource_type": lane.get("resource_type") or "unknown",
            }
        )
        signals, drift, total_events = _lane_signals(solve, lane_id, lane, entry, fact_n, baseline_s, now_epoch)
        prev_level = (entry.get("drift") or {}).get("level", "none")
        push_count = int(drift.get("push_count", 0) or 0)
        level = "none"
        action = None
        if signals:
            if push_count >= 1:
                pushed_cursor = int(drift.get("pushed_event_cursor") or 0)
                if total_events > pushed_cursor or prev_level == "medium":
                    level = "medium"
                    action = "open_gate"
                else:
                    level = "light"
                    action = "waiting"
            else:
                level = "light"
                action = "light_push"
                drift["push_count"] = 1
                drift["last_push_at"] = _now_iso_arg(now)
                drift["pushed_event_cursor"] = total_events
        else:
            drift.setdefault("push_count", 0)
            drift["signals"] = []
            drift["level"] = "none"
            if drift.get("first_seen"):
                drift["first_seen"] = None
        if signals:
            drift["signals"] = sorted(set(signals))
            drift["level"] = level
            if not drift.get("first_seen"):
                drift["first_seen"] = _now_iso_arg(now)
        entry["drift"] = drift
        lane["drift"] = drift
        report[lane_id] = {
            "level": level,
            "signals": sorted(set(signals)),
            "action": action,
            "push_count": drift.get("push_count", 0),
            "no_new_fact_steps": drift.get("no_new_fact_steps", 0),
            "fact_baseline": drift.get("fact_baseline", fact_n),
        }
        if action:
            actions.append({"lane_id": lane_id, "action": action, "level": level, "signals": sorted(set(signals))})
        if not dry_run:
            if action == "light_push":
                _write_push(solve, lane_id, signals)
                _emit(
                    solve,
                    "lane_stalled",
                    {"lane_id": lane_id, "level": "light", "signals": sorted(set(signals)), "action": "light_push"},
                    status="error",
                )
            elif action == "open_gate" and prev_level != "medium":
                _emit(
                    solve,
                    "lane_stalled",
                    {"lane_id": lane_id, "level": "medium", "signals": sorted(set(signals)), "action": "open_gate"},
                    status="error",
                )

    if not dry_run:
        save_summary_state(solve, data)
        save_lanes_state(solve, lanes_state)
    return {"generated_at": _now_iso_arg(now), "actions": actions, "lanes": report}


def _write_push(solve: Path, lane_id: str, signals: list[str]) -> None:
    path = lane_report.lane_dir(solve, lane_id) / "push.md"
    sigs = ", ".join(sorted(set(signals)))
    directive = (
        f"检测到走偏信号（{sigs}）。停止重复当前探针：先用一条命令确认是否已有可复用的 FACT，"
        "再换一个尚未尝试的方向；若 2 步内仍无新 FACT，将被标记为需要人工介入。"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"- {now_iso()} [light_push] {directive}\n")


def reset_drift(solve: Path, lane_id: str, fact_n: int | None = None) -> dict:
    solve = Path(solve)
    lanes_state = load_lanes_state(solve)
    entry = _get_lane_entry(lanes_state["lanes"], lane_id)
    events = lane_report.read_events(solve, lane_id)
    drift = {
        "fact_baseline": fact_count(solve) if fact_n is None else int(fact_n),
        "event_cursor": len(events),
        "push_count": 0,
        "level": "none",
        "signals": [],
        "first_seen": None,
        "last_push_at": None,
        "pushed_event_cursor": None,
        "no_new_fact_steps": 0,
    }
    entry["drift"] = drift
    save_lanes_state(solve, lanes_state)
    data = load_summary_state(solve)
    if lane_id in (data.get("lanes") or {}):
        data["lanes"][lane_id]["drift"] = drift
        save_summary_state(solve, data)
    return drift


# ----------------------------------------------------------- gate helpers


def write_steer(solve: Path, lane_id: str, note: str) -> Path:
    path = lane_report.lane_dir(solve, lane_id) / "steer.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"- {now_iso()} [human_redirect] {note.strip() or '（无补充说明）'}\n")
    return path


def set_needs_human(solve: Path, lane_id: str, flag: bool) -> None:
    solve = Path(solve)
    data = load_summary_state(solve)
    lane = (data.get("lanes") or {}).get(lane_id)
    if lane is not None:
        lane["needs_human"] = bool(flag)
        save_summary_state(solve, data)


def mark_lane(solve: Path, lane_id: str, status: str, reason: str = "") -> dict:
    solve = Path(solve)
    data = load_summary_state(solve)
    if not data.get("lanes"):
        data = merge(solve)
    lane = (data.get("lanes") or {}).setdefault(lane_id, {"lane_id": lane_id, "problem": solve.name})
    lane["status"] = status
    lane["needs_human"] = False
    if reason:
        lane["reason"] = reason
    if status in TERMINAL_OVERRIDES:
        lane["status_override"] = status
        lane["override_at"] = now_iso()
    else:
        lane.pop("status_override", None)
    save_summary_state(solve, data)
    lanes_state = load_lanes_state(solve)
    entry = _get_lane_entry(lanes_state["lanes"], lane_id)
    entry["status"] = status
    if reason:
        entry["reason"] = reason
    save_lanes_state(solve, lanes_state)
    return lane


def apply_gate_decision(solve: Path, lane_id: str, decision: str, note: str = "", trigger: str = "system") -> dict:
    """Apply leader-side effects for a gate decision. Returns lane after update."""
    solve = Path(solve)
    if decision == "abort":
        lane = mark_lane(solve, lane_id, "aborted", reason=note or "human_abort")
        _emit(
            solve,
            "lane_aborted",
            {"lane_id": lane_id, "reason": note or "human_abort", "trigger": trigger},
            status="error",
        )
        return lane
    if decision == "redirect":
        path = write_steer(solve, lane_id, note)
        import factgraph  # local import to avoid module cycle at import time

        rev = factgraph.add_revision(
            solve,
            note or "人工换向",
            lane=lane_id,
            trigger="human_redirect",
            by="leader",
        )
        reset_drift(solve, lane_id)
        lane = mark_lane(solve, lane_id, "running", reason="")
        lane["steer"] = str(path.relative_to(solve))
        lane["revision"] = rev.name
        data = load_summary_state(solve)
        data["lanes"][lane_id] = lane
        save_summary_state(solve, data)
        return lane
    # continue
    reset_drift(solve, lane_id)
    return mark_lane(solve, lane_id, "running", reason="")


# ------------------------------------------------------------------------- cli


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="leader-side lane board")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("register")
    p.add_argument("--solve", required=True)
    p.add_argument("--lane", required=True)
    p.add_argument("--resource-type", default="unknown", choices=("env", "attachment", "unknown"))
    p.add_argument("--session-id", default="")
    p.add_argument("--token", default="")
    p.add_argument("--kind", default="hypothesis")
    p.set_defaults(func=_cmd_register)

    p = sub.add_parser("merge")
    p.add_argument("--solve", required=True)
    p.set_defaults(func=_cmd_merge)

    p = sub.add_parser("render")
    p.add_argument("--solve", required=True)
    p.add_argument("--all", action="store_true")
    p.set_defaults(func=_cmd_render)

    p = sub.add_parser("check-drift")
    p.add_argument("--solve", required=True)
    p.add_argument("--now", default=None)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=_cmd_check_drift)

    p = sub.add_parser("reset-drift")
    p.add_argument("--solve", required=True)
    p.add_argument("--lane", required=True)
    p.set_defaults(func=_cmd_reset_drift)
    return ap


def _cmd_register(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        data = register(
            solve,
            args.lane,
            args.resource_type,
            session_id=args.session_id,
            token=args.token,
            kind=args.kind,
        )
    except lane_report.LaneError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def _cmd_merge(args) -> int:
    solve = resolve_solve(args.solve)
    data = merge(solve)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def _cmd_render(args) -> int:
    solve = resolve_solve(args.solve)
    for line in render(solve, all_lanes=args.all):
        print(line)
    return 0


def _cmd_check_drift(args) -> int:
    solve = resolve_solve(args.solve)
    report = check_drift(solve, now=args.now, dry_run=args.dry_run)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _cmd_reset_drift(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        drift = reset_drift(solve, args.lane)
    except lane_report.LaneError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(json.dumps(drift, ensure_ascii=False, indent=2))
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
