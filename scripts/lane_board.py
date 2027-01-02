#!/usr/bin/env python3
"""Leader-side lane board: merge child reports, render bounded status lines,
and detect drift / tunnel-vision signals.

Usage:
    python3 scripts/lane_board.py register --solve demo --lane demo-L1 --resource-type env \
        --parent root --direction web-ssti
    python3 scripts/lane_board.py register --solve demo --lane demo-L1-1 \
        --parent demo-L1 --direction flask-config
    python3 scripts/lane_board.py merge --solve demo
    python3 scripts/lane_board.py render --solve demo [--all]
    python3 scripts/lane_board.py tree --solve demo [--json]
    python3 scripts/lane_board.py subtree --solve demo --lane demo-L1
    python3 scripts/lane_board.py prune --solve demo --lane demo-L1 --reason "<why>" --by leader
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
import time_axis

THROTTLE_SECONDS = 30
TERMINAL_OVERRIDES = ("aborted", "parked")
TREE_STATUSES = ("active", "expanded", "pruned", "confirmed", "parked")
PRUNE_BLOCKED = ("pruned", "confirmed")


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


def _max_direction_depth() -> int:
    cfg = _sched_cfg()
    try:
        return max(1, int(cfg.get("max_direction_depth", 4)))
    except (TypeError, ValueError):
        return 4


def _resolve_tree_parent(
    lanes: dict,
    lane_id: str,
    parent: str | None,
    step: int | None,
    entry: dict,
    is_new: bool,
) -> tuple[str | None, int]:
    """Validate and resolve (parent_id, step) for a lane-tree node."""
    raw = str(parent).strip() if parent is not None else ""
    explicit = bool(raw)
    if raw.lower() in ("root", "none", "null"):
        parent_id: str | None = None
    elif raw:
        parent_id = lane_report.validate_lane_id(raw)
        if parent_id == lane_id:
            raise lane_report.LaneError(f"lane 不能以自己为父节点：{lane_id}")
        if parent_id not in lanes:
            raise lane_report.LaneError(f"父节点不存在：{parent_id}")
        parent_entry = lanes[parent_id] or {}
        if parent_entry.get("tree_status") in PRUNE_BLOCKED:
            raise lane_report.LaneError(
                f"父节点已 {parent_entry.get('tree_status')}，不能再派生：{parent_id}"
            )
        # reject cycles by walking ancestor chain
        seen = {lane_id}
        cur: str | None = parent_id
        while cur:
            if cur in seen:
                raise lane_report.LaneError(f"方向树成环：{lane_id} -> {parent_id}")
            seen.add(cur)
            cur = (lanes.get(cur) or {}).get("parent")
    else:
        if not is_new and "parent" in entry:
            parent_id = entry.get("parent")
        else:
            parent_id = None

    if not is_new and explicit and entry.get("parent") != parent_id:
        raise lane_report.LaneError(
            f"lane 已存在且父节点不同：{lane_id}（{entry.get('parent')} != {parent_id}）"
        )

    if parent_id is None:
        computed_step = 1
    else:
        parent_entry = lanes.get(parent_id) or {}
        try:
            computed_step = int(parent_entry.get("step", 1)) + 1
        except (TypeError, ValueError):
            computed_step = 2

    if step is not None and int(step) != computed_step:
        raise lane_report.LaneError(
            f"step 与父节点层级不一致：{lane_id} step={step} 应为 {computed_step}"
        )
    depth_cap = _max_direction_depth()
    if computed_step > depth_cap:
        raise lane_report.LaneError(
            f"方向树深度超限：{lane_id} step={computed_step} > max_direction_depth={depth_cap}"
        )
    return parent_id, computed_step


def register(
    solve: Path,
    lane_id: str,
    resource_type: str = "unknown",
    *,
    session_id: str = "",
    token: str = "",
    kind: str = "hypothesis",
    parent: str | None = None,
    step: int | None = None,
    direction: str = "",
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
    lanes = lanes_state["lanes"]
    now = now_iso()
    is_new = lane_id not in lanes
    entry = _get_lane_entry(lanes, lane_id)
    parent_id, computed_step = _resolve_tree_parent(lanes, lane_id, parent, step, entry, is_new)
    if parent_id is not None:
        parent_entry = _get_lane_entry(lanes, parent_id)
        children = parent_entry.setdefault("children", [])
        if lane_id not in children:
            children.append(lane_id)
        if parent_entry.get("tree_status", "active") == "active":
            parent_entry["tree_status"] = "expanded"
    entry.update(
        {
            "lane_id": lane_id,
            "problem": solve.name,
            "resource_type": resource_type or scheduling.get("resource_type") or "unknown",
            "kind": kind,
            "parent": parent_id,
            "step": computed_step,
            "updated_at": now,
        }
    )
    entry.setdefault("children", [])
    entry.setdefault("tree_status", "active")
    if direction:
        entry["direction"] = direction
    else:
        entry.setdefault("direction", "")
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
            lst = lanes_state["lanes"].get(lane_id) or {}
            lane = {
                "lane_id": lane_id,
                "problem": child.get("problem") or solve.name,
                "resource_type": child.get("resource_type")
                or lst.get("resource_type")
                or scheduling.get("resource_type")
                or "unknown",
                "status": child.get("status") or prev.get("status") or "running",
                "elapsed": int(child.get("elapsed", prev.get("elapsed", 0)) or 0),
                "last_summary": child.get("last_summary", prev.get("last_summary", "")),
                "last_summary_truncated": bool(child.get("last_summary_truncated", False)),
                "confidence": child.get("confidence", prev.get("confidence", "medium")),
                "needs_human": bool(prev.get("needs_human", False)),
                "phase": child.get("phase", prev.get("phase", "")),
                "direction": child.get("direction") or lst.get("direction") or prev.get("direction", ""),
                "parent": lst.get("parent", prev.get("parent")),
                "children": list(lst.get("children", prev.get("children") or [])),
                "step": int(lst.get("step", prev.get("step", 1)) or 1),
                "tree_status": lst.get("tree_status", prev.get("tree_status", "active")),
                "session_id": child.get("session_id") or prev.get("session_id", ""),
                "started_at": child.get("started_at") or prev.get("started_at", ""),
                "updated_at": child.get("updated_at") or prev.get("updated_at", ""),
                "pointer": f"work/lane/{lane_id}/progress.md",
            }
            for k in ("prune_reason", "pruned_by", "decided_at", "decided_by"):
                if lst.get(k) is not None:
                    lane[k] = lst[k]
                elif prev.get(k) is not None:
                    lane[k] = prev[k]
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

    # tree metadata lives in lanes.json (leader-owned); keep it authoritative
    for lane_id, lane in merged.items():
        lst = lanes_state["lanes"].get(lane_id) or {}
        if not lst:
            continue
        if "parent" in lst:
            lane["parent"] = lst.get("parent")
        if "children" in lst:
            lane["children"] = list(lst.get("children") or [])
        if "step" in lst:
            lane["step"] = int(lst.get("step", 1) or 1)
        if lst.get("direction"):
            lane["direction"] = lst["direction"]
        if lst.get("tree_status"):
            lane["tree_status"] = lst["tree_status"]
        for k in ("prune_reason", "pruned_by", "decided_at", "decided_by"):
            if lst.get(k) is not None:
                lane[k] = lst[k]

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


# ------------------------------------------------------------- direction tree


def _tree_nodes(solve: Path) -> tuple[dict[str, dict], list[str]]:
    solve = Path(solve)
    data = merge(solve)
    lanes_state = load_lanes_state(solve)
    summary = data.get("lanes") or {}
    all_ids = sorted(set(summary) | set(lanes_state["lanes"]))
    nodes: dict[str, dict] = {}
    for lid in all_ids:
        s = summary.get(lid) or {}
        l = lanes_state["lanes"].get(lid) or {}
        parent = l.get("parent", s.get("parent"))
        if parent not in all_ids:
            parent = None
        nodes[lid] = {
            "lane_id": lid,
            "parent": parent,
            "children": [],
            "step": int(l.get("step", s.get("step", 1)) or 1),
            "direction": str(l.get("direction") or s.get("direction") or ""),
            "tree_status": str(l.get("tree_status") or s.get("tree_status") or "active"),
            "status": str(s.get("status") or l.get("status") or "running"),
            "resource_type": str(s.get("resource_type") or l.get("resource_type") or "unknown"),
            "last_summary": str(s.get("last_summary") or ""),
            "prune_reason": l.get("prune_reason") or s.get("prune_reason"),
        }
    for lid, node in nodes.items():
        parent = node["parent"]
        if parent and parent in nodes and lid not in nodes[parent]["children"]:
            nodes[parent]["children"].append(lid)
    for node in nodes.values():
        node["children"].sort()
    roots = sorted(
        (lid for lid, node in nodes.items() if not node["parent"]),
        key=lambda lid: (nodes[lid]["step"], lid),
    )
    return nodes, roots


def tree_snapshot(solve: Path) -> dict:
    nodes, roots = _tree_nodes(solve)
    return {"generated_at": now_iso(), "roots": roots, "nodes": nodes}


def tree_lines(solve: Path) -> list[str]:
    nodes, roots = _tree_nodes(solve)
    lines: list[str] = []
    seen: set[str] = set()

    def walk(lane_id: str, level: int) -> None:
        if lane_id in seen or lane_id not in nodes:
            return
        seen.add(lane_id)
        node = nodes[lane_id]
        indent = "  " * level + ("└─ " if level else "")
        summary = node["last_summary"].replace("\n", " ")
        if len(summary) > 120:
            summary = summary[:117] + "..."
        direction = f" dir={node['direction']}" if node["direction"] else ""
        reason = f" reason={node['prune_reason']}" if node["prune_reason"] else ""
        tail = f" | {summary}" if summary else ""
        lines.append(
            f"{indent}[{lane_id}] step={node['step']} {node['tree_status']}/{node['status']} "
            f"{node['resource_type']}{direction}{reason}{tail}"
        )
        for child in node["children"]:
            walk(child, level + 1)

    for root in roots:
        walk(root, 0)
    # cycle/orphan safety: print unvisited nodes at root level
    for lid in sorted(nodes):
        if lid not in seen:
            walk(lid, 0)
    return lines


def subtree(solve: Path, lane_id: str) -> dict:
    solve = Path(solve)
    lane_id = lane_report.validate_lane_id(lane_id)
    nodes, _ = _tree_nodes(solve)
    if lane_id not in nodes:
        raise lane_report.LaneError(f"lane 不存在：{lane_id}")
    ordered: list[str] = []
    queue = [lane_id]
    seen: set[str] = set()
    while queue:
        cur = queue.pop(0)
        if cur in seen or cur not in nodes:
            continue
        seen.add(cur)
        ordered.append(cur)
        queue.extend(nodes[cur]["children"])
    return {"lane_id": lane_id, "nodes": ordered}


def prune(solve: Path, lane_id: str, reason: str, by: str = "leader") -> dict:
    """Leader-only branch pruning: mark node + all descendants pruned."""
    solve = Path(solve)
    if by != "leader":
        raise lane_report.LaneError("方向剪枝只能由 leader 判断并执行")
    reason = str(reason or "").strip()
    if not reason:
        raise lane_report.LaneError("剪枝必须提供 --reason（leader 的判断依据）")
    sub = subtree(solve, lane_id)
    ids = sub["nodes"]
    now = now_iso()
    lanes_state = load_lanes_state(solve)
    for lid in ids:
        entry = _get_lane_entry(lanes_state["lanes"], lid)
        entry["tree_status"] = "pruned"
        entry["prune_reason"] = reason
        entry["pruned_by"] = by
        entry["decided_by"] = by
        entry["decided_at"] = now
        entry.setdefault("updated_at", now)
    save_lanes_state(solve, lanes_state)
    data = merge(solve)
    for lid in ids:
        lane = (data.get("lanes") or {}).get(lid)
        if lane is not None:
            lane["tree_status"] = "pruned"
            lane["prune_reason"] = reason
            lane["pruned_by"] = by
            lane["decided_by"] = by
            lane["decided_at"] = now
    save_summary_state(solve, data)
    decisions = state_dir(solve) / "decisions.md"
    decisions.parent.mkdir(parents=True, exist_ok=True)
    with decisions.open("a", encoding="utf-8") as fh:
        fh.write(f"{now} action=prune lane={lane_id} by={by} reason={reason}\n")
    _emit(
        solve,
        "branch_pruned",
        {"lane_id": lane_id, "nodes": ids, "reason": reason, "by": by},
    )
    return {"lane_id": lane_id, "nodes": ids, "reason": reason, "by": by, "decided_at": now}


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
    effective = time_axis.solve_effective_seconds(solve)
    elapsed_for_resource = effective if effective is not None else elapsed
    if elapsed_for_resource > float(drift_cfg.get("resource_multiplier", 2.0)) * baseline_s and elapsed_for_resource > 0:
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

    # Reporting cadence / dead-time signals (speed observability).
    report_at = parse_iso(str(lane.get("updated_at") or lane.get("started_at") or ""))
    report_age = now_epoch - report_at.timestamp() if report_at is not None else None
    missing_report_s = float(drift_cfg.get("missing_report_seconds", 90))
    if str(lane.get("status") or "running") == "running" and report_age is not None and report_age > missing_report_s:
        signals.append("missing_report")

    event_times = [lane_report.event_epoch(ev) for ev in events]
    event_times = [t for t in event_times if t is not None]
    last_activity = event_times[-1] if event_times else (report_at.timestamp() if report_at is not None else None)
    silent_s = float(drift_cfg.get("silent_lane_seconds", 120))
    if str(lane.get("status") or "running") == "running" and last_activity is not None and now_epoch - last_activity > silent_s:
        signals.append("silent_lane")

    reread_threshold = int(drift_cfg.get("reread_threshold", 3))
    reread_counts: dict[str, int] = {}
    for ev in steps:
        raw = str(ev.get("command") or ev.get("action") or ev.get("message") or "")
        low = raw.lower()
        if "latest.md" in low or "index.json" in low:
            key = "latest.md" if "latest.md" in low else "index.json"
            reread_counts[key] = reread_counts.get(key, 0) + 1
    if reread_counts and max(reread_counts.values()) >= reread_threshold:
        signals.append("reread_state")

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
    gates_state = load_gates_state(solve)
    paused_human = {
        g.get("lane_id")
        for g in (gates_state.get("gates") or [])
        if g.get("status") == "open" and g.get("trigger") in ("human_verify", "human_info")
    }

    for lane_id, lane in sorted((data.get("lanes") or {}).items()):
        if lane.get("tree_status") in ("pruned", "confirmed"):
            continue
        if lane.get("status") in ("aborted", "done", "failed", "parked"):
            continue
        if lane_id in paused_human:
            continue
        last_summary = str(lane.get("last_summary") or "")
        if lane.get("status") == "waiting" and (
            "HUMAN_VERIFY_REQUIRED" in last_summary or "INFO_NEEDED" in last_summary
        ):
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
    p.add_argument("--parent", default=None, help="parent lane id; 'root' or omit for first layer")
    p.add_argument("--step", type=int, default=None, help="tree step (derived from parent if omitted)")
    p.add_argument("--direction", default="", help="short direction label for this node")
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

    p = sub.add_parser("tree")
    p.add_argument("--solve", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_tree)

    p = sub.add_parser("subtree")
    p.add_argument("--solve", required=True)
    p.add_argument("--lane", required=True)
    p.set_defaults(func=_cmd_subtree)

    p = sub.add_parser("prune")
    p.add_argument("--solve", required=True)
    p.add_argument("--lane", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--by", default="leader")
    p.set_defaults(func=_cmd_prune)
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
            parent=args.parent,
            step=args.step,
            direction=args.direction,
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


def _cmd_tree(args) -> int:
    solve = resolve_solve(args.solve)
    if args.json:
        print(json.dumps(tree_snapshot(solve), ensure_ascii=False, indent=2))
    else:
        for line in tree_lines(solve):
            print(line)
    return 0


def _cmd_subtree(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        data = subtree(solve, args.lane)
    except lane_report.LaneError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def _cmd_prune(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        data = prune(solve, args.lane, args.reason, by=args.by)
    except lane_report.LaneError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
