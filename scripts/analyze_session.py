#!/usr/bin/env python3
"""Analyze opencode session timelines for FlagLane speed blindness (H1-H5).

Read-only.  Supports both `opencode session export <id>` JSON (v2 schema,
`messages[].content[]`, tools carry `time.created/completed`) and direct
SQLite reads from `~/.local/share/opencode/opencode.db`.

It also understands the two on-disk tool representations:
  * older sessions: tool parts inside `session_message.data.content[]`
  * newer sessions: tool parts inside `session_part`

Usage:
    python3 scripts/analyze_session.py --since 2026-12-26
    python3 scripts/analyze_session.py --session ses_xxx --json
    python3 scripts/analyze_session.py --export session.json --json --out report.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import statistics
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import time_axis  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = Path.home() / ".local/share/opencode/opencode.db"
DEFAULT_SOLVES = ROOT / "solves"
TIMING_EVENTS = {
    "gate_waiting", "gate_wait_start", "gate_wait_end", "gate_granted",
    "gate_released", "queue_enter", "queue_leave", "lane_start",
    "tool_done", "timeout", "error", "cooldown_start", "cooldown_end",
    "rate_limit", "token_renewed",
}


# ----------------------------------------------------------------- parsing


def _json(raw):
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return {}


def _tool_record(*, name, state, tm, call_id, default_tc):
    state = state if isinstance(state, dict) else {}
    tm = tm if isinstance(tm, dict) else {}
    tc = time_axis.parse_ts(tm.get("created")) or time_axis.parse_ts(default_tc)
    done = (
        time_axis.parse_ts(tm.get("completed"))
        or time_axis.parse_ts(tm.get("ran"))
        or tc
    )
    if tc is None:
        return None
    return {
        "call_id": str(call_id or f"{name}:{tc}"),
        "name": name or "tool",
        "input": state.get("input") if isinstance(state.get("input"), dict) else {},
        "metadata": state.get("metadata") if isinstance(state.get("metadata"), dict) else {},
        "status": state.get("status"),
        "tc": float(tc),
        "done": float(done if done is not None else tc),
    }


def _add_part_tools(tools: dict, msg, default_tc):
    for p in msg.get("content") or msg.get("parts") or []:
        if not isinstance(p, dict) or p.get("type") != "tool":
            continue
        rec = _tool_record(
            name=p.get("name"),
            state=p.get("state"),
            tm=p.get("time"),
            call_id=p.get("id") or p.get("callID") or p.get("call_id"),
            default_tc=default_tc,
        )
        if rec is None:
            continue
        # Prefer the richer duplicate when both storage formats exist.
        prev = tools.get(rec["call_id"])
        if prev is None or (not prev["input"] and rec["input"]):
            tools[rec["call_id"]] = rec


def parse_export(data: dict) -> dict:
    info = data.get("info") if isinstance(data.get("info"), dict) else {}
    sid = str(info.get("id") or data.get("id") or "export")
    created = time_axis.parse_ts((info.get("time") or {}).get("created"))
    updated = time_axis.parse_ts((info.get("time") or {}).get("updated")) or created
    session = {
        "id": sid,
        "parent_id": info.get("parentID") or info.get("parent_id"),
        "agent": info.get("agent") or "",
        "slug": info.get("slug") or "",
        "title": info.get("title") or "",
        "created": created,
        "updated": updated,
        "messages": [],
        "tools": {},
    }
    tools: dict[str, dict] = {}
    for raw in data.get("messages") or []:
        if not isinstance(raw, dict):
            continue
        meta = raw.get("info") if isinstance(raw.get("info"), dict) else raw
        mtype = meta.get("type") or ("assistant" if meta.get("role") == "assistant" else "")
        tm = meta.get("time") if isinstance(meta.get("time"), dict) else {}
        tc = time_axis.parse_ts(tm.get("created"))
        if tc is None:
            tc = session["created"]
        session["messages"].append({"time": tc, "type": mtype})
        _add_part_tools(tools, raw, tc)
    session["tools"] = tools
    return session


def _decode_message(sid: str, seq: int, typ: str, tc, raw: str, tools: dict, messages: list):
    d = _json(raw)
    if not isinstance(d, dict):
        return
    t = time_axis.parse_ts(tc)
    messages.append({"time": t, "type": typ})
    if typ != "assistant":
        return
    for p in d.get("content") or []:
        if not isinstance(p, dict) or p.get("type") != "tool":
            continue
        rec = _tool_record(
            name=p.get("name"),
            state=p.get("state"),
            tm=p.get("time"),
            call_id=p.get("id") or f"{sid}:{seq}:{p.get('name')}",
            default_tc=tc,
        )
        if rec is None:
            continue
        prev = tools.get(rec["call_id"])
        if prev is None or (not prev["input"] and rec["input"]):
            tools[rec["call_id"]] = rec


def _decode_part(sid: str, ordinal: int, call_id, tc, tu, raw: str, tools: dict):
    d = _json(raw)
    if not isinstance(d, dict) or d.get("type", "tool") != "tool":
        return
    tm = dict(d.get("time") or {})
    if not (tm.get("completed") or tm.get("ran")) and tu is not None:
        tm["completed"] = tu
    rec = _tool_record(
        name=d.get("name"),
        state=d.get("state"),
        tm=tm,
        call_id=d.get("id") or call_id or f"{sid}:{ordinal}",
        default_tc=tc,
    )
    if rec is None:
        return
    prev = tools.get(rec["call_id"])
    if prev is None or (not prev["input"] and rec["input"]):
        tools[rec["call_id"]] = rec


def load_db_sessions(
    db_path: Path,
    *,
    since: float | None = None,
    until: float | None = None,
    ctf_only: bool = True,
    session_filter: str | None = None,
    ids: set[str] | None = None,
    exclude: set[str] | None = None,
) -> dict[str, dict]:
    if not Path(db_path).is_file():
        raise SystemExit(f"[FAIL] opencode DB 不存在：{db_path}")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    clauses, params = [], []
    if ids is not None:
        if not ids:
            return {}
        clauses.append("id in (%s)" % ",".join("?" * len(ids)))
        params.extend(sorted(ids))
    if since is not None:
        clauses.append("time_created >= ?")
        params.append(int(since * 1000))
    if until is not None:
        clauses.append("time_created <= ?")
        params.append(int(until * 1000))
    sql = (
        "select id,parent_id,agent,slug,title,time_created,time_updated "
        "from session_v2" + ((" where " + " and ".join(clauses)) if clauses else "") +
        " order by time_created"
    )
    sessions: dict[str, dict] = {}
    for row in con.execute(sql, params):
        agent = row["agent"] or ""
        if ctf_only and not agent.startswith("ctf-"):
            continue
        if exclude and row["id"] in exclude:
            continue
        if session_filter:
            needle = session_filter.lower()
            hay = " ".join(str(row[k] or "") for k in ("id", "slug", "title", "agent")).lower()
            if needle not in hay:
                continue
        sessions[row["id"]] = {
            "id": row["id"],
            "parent_id": row["parent_id"],
            "agent": agent,
            "slug": row["slug"] or "",
            "title": row["title"] or "",
            "created": time_axis.parse_ts(row["time_created"]),
            "updated": time_axis.parse_ts(row["time_updated"]),
            "messages": [],
            "tools": {},
        }

    all_ids = list(sessions)
    for i in range(0, len(all_ids), 200):
        chunk = all_ids[i:i + 200]
        ph = ",".join("?" * len(chunk))
        for sid, seq, typ, tc, raw in con.execute(
            f"select session_id,seq,type,time_created,data from session_message "
            f"where session_id in ({ph}) order by session_id,seq",
            chunk,
        ):
            if sid in sessions:
                _decode_message(sid, seq, typ, tc, raw, sessions[sid]["tools"], sessions[sid]["messages"])
        for sid, ordinal, typ, call_id, tc, tu, raw in con.execute(
            f"select session_id,ordinal,type,call_id,time_created,time_updated,data "
            f"from session_part where session_id in ({ph}) and type='tool'",
            chunk,
        ):
            if sid in sessions:
                _decode_part(sid, ordinal, call_id, tc, tu, raw, sessions[sid]["tools"])
    con.close()
    return sessions


def enrich_from_db(session: dict, db_path: Path, *, ctf_only: bool = False) -> dict[str, dict]:
    """Load parent/children of an exported session (if present in the DB)."""
    if not Path(db_path).is_file():
        return {session["id"]: session}
    sid = session["id"]
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    related = {sid}
    rows = con.execute("select id,parent_id from session_v2 where id=? or parent_id=?", (sid, sid)).fetchall()
    for rid, pid in rows:
        if pid and pid in related and rid != sid:
            related.add(rid)
        if rid == sid and pid:
            related.add(pid)
    # one more hop for grandchildren of the parent
    for rid in list(related):
        for (child,) in con.execute("select id from session_v2 where parent_id=?", (rid,)):
            related.add(child)
    con.close()
    extra = load_db_sessions(db_path, ids=related, ctf_only=ctf_only)
    extra[sid] = session
    return extra


# ----------------------------------------------------------------- metrics


def _tools(session: dict) -> list[dict]:
    return sorted(session.get("tools", {}).values(), key=lambda t: (t["tc"], t["call_id"]))


def _message_times(session: dict) -> list[float]:
    return [m["time"] for m in session.get("messages", []) if m.get("time") is not None and m.get("type") != "idle"]


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    return sorted(values)[min(len(values) - 1, int(len(values) * p))]


def _stats(values: list[float]) -> dict:
    if not values:
        return {"count": 0, "median": None, "p90": None, "max": None, "mean": None}
    return {
        "count": len(values),
        "median": round(statistics.median(values), 3),
        "p90": round(_pct(values, 0.9), 3),
        "max": round(max(values), 3),
        "mean": round(statistics.mean(values), 3),
    }


def _is_report_tool(tool: dict) -> bool:
    blob = json.dumps(tool.get("input", {}), ensure_ascii=False)
    return "progress.md" in blob or "lane_report.py" in blob


def analyze_sessions(
    sessions: dict[str, dict],
    *,
    decision_threshold: float = 30.0,
    silence_threshold: float = 60.0,
    max_gap: float = 600.0,
) -> dict:
    leaders = {sid: s for sid, s in sessions.items() if s.get("agent") == "ctf-leader"}
    children_by_parent: dict[str, list[dict]] = {}
    for s in sessions.values():
        pid = s.get("parent_id")
        if pid:
            children_by_parent.setdefault(pid, []).append(s)
    all_children = [s for s in sessions.values() if s.get("parent_id")]

    # H2: child last activity -> leader next tool call
    h2_all: list[dict] = []
    for lid, leader in leaders.items():
        ltools = _tools(leader)
        for child in children_by_parent.get(lid, []):
            times = _message_times(child)
            tools = _tools(child)
            if tools:
                times.append(max(t["done"] for t in tools))
            if not times:
                continue
            last = max(times)
            nxt = next((t["tc"] for t in ltools if t["tc"] > last), None)
            if nxt is None:
                continue
            gap = max(0.0, nxt - last)
            h2_all.append({
                "leader": lid,
                "child": child["id"],
                "title": leader.get("title", ""),
                "gap_seconds": round(gap, 3),
                "outlier": gap > max_gap,
            })
    h2_valid = [x["gap_seconds"] for x in h2_all if not x["outlier"]]
    h2_outliers = [x for x in h2_all if x["outlier"]]

    # H3: subagent silence between tool calls + reporting cadence.
    # Include standalone non-leader exports (a single subagent session has no parent).
    h3_sessions = [
        s for s in sessions.values()
        if s.get("parent_id") or (s.get("agent") and s.get("agent") != "ctf-leader")
    ] or list(sessions.values())
    h3_all: list[dict] = []
    child_rows: list[dict] = []
    report_children = 0
    for child in h3_sessions:
        tools = _tools(child)
        gaps = []
        for a, b in zip(tools, tools[1:]):
            gap = max(0.0, b["tc"] - a["done"])
            item = {"child": child["id"], "gap_seconds": round(gap, 3), "outlier": gap > max_gap}
            h3_all.append(item)
            gaps.append(gap)
        valid = [g for g in gaps if g <= max_gap]
        report_count = sum(1 for t in tools if _is_report_tool(t))
        if report_count:
            report_children += 1
        child_rows.append({
            "id": child["id"],
            "agent": child.get("agent", ""),
            "title": child.get("title", ""),
            "tools": len(tools),
            "max_gap_seconds": round(max(valid), 3) if valid else None,
            "gaps_over_60s": sum(1 for g in valid if g >= 60),
            "gaps_over_120s": sum(1 for g in valid if g >= 120),
            "report_tools": report_count,
        })
    h3_valid = [x["gap_seconds"] for x in h3_all if not x["outlier"]]
    child_with_tools = sum(1 for r in child_rows if r["tools"] >= 2)

    # repeated reads / consecutive duplicate tools
    reads: dict[str, dict[str, int]] = {}
    duplicate_calls = 0
    total_calls = 0
    for sid, s in sessions.items():
        tools = _tools(s)
        total_calls += len(tools)
        per_path: dict[str, int] = {}
        prev_key = None
        for t in tools:
            if t["name"] == "read":
                path = str(t.get("input", {}).get("path") or "")
                if path:
                    per_path[path] = per_path.get(path, 0) + 1
            key = (t["name"], json.dumps(t.get("input", {}), ensure_ascii=False, sort_keys=True))
            if key == prev_key:
                duplicate_calls += 1
            prev_key = key
        if per_path:
            reads[sid] = per_path
    reread_sessions = {}
    reread_calls = 0
    for sid, per_path in reads.items():
        hits = {p: n for p, n in per_path.items() if n >= 3}
        if hits:
            reread_sessions[sid] = hits
            reread_calls += sum(hits.values())

    return {
        "session_counts": {
            "total": len(sessions),
            "leaders": len(leaders),
            "children": len(all_children),
            "children_with_tools": child_with_tools,
        },
        "tool_calls": total_calls,
        "h2": {
            "pairs": len(h2_valid),
            "outliers": len(h2_outliers),
            "stats": _stats(h2_valid),
            "share_over_30s": round(sum(1 for x in h2_valid if x >= 30) / len(h2_valid), 4) if h2_valid else None,
            "share_over_60s": round(sum(1 for x in h2_valid if x >= 60) / len(h2_valid), 4) if h2_valid else None,
            "count_over_60s": sum(1 for x in h2_valid if x >= 60),
            "count_over_120s": sum(1 for x in h2_valid if x >= 120),
            "worst": sorted(h2_all, key=lambda x: x["gap_seconds"], reverse=True)[:10],
        },
        "h3": {
            "gaps": len(h3_valid),
            "outliers": len(h3_all) - len(h3_valid),
            "stats": _stats(h3_valid),
            "threshold": silence_threshold,
            "count_over_threshold": sum(1 for x in h3_valid if x >= silence_threshold),
            "count_over_120s": sum(1 for x in h3_valid if x >= 120),
            "children_with_gap_over_60s": sum(1 for r in child_rows if r["gaps_over_60s"] > 0),
            "children": len(h3_sessions),
            "children_with_report": report_children,
            "report_coverage": round(report_children / len(h3_sessions), 4) if h3_sessions else None,
            "worst_children": sorted(
                [r for r in child_rows if r["max_gap_seconds"] is not None],
                key=lambda r: r["max_gap_seconds"], reverse=True,
            )[:10],
            "per_child": child_rows,
        },
        "repeats": {
            "total_tool_calls": total_calls,
            "consecutive_duplicates": duplicate_calls,
            "sessions_with_reread_ge3": len(reread_sessions),
            "reread_calls": reread_calls,
            "top_rereads": sorted(
                (
                    {"session": sid, "path": p, "count": n}
                    for sid, hits in reread_sessions.items() for p, n in hits.items()
                ),
                key=lambda x: x["count"], reverse=True,
            )[:15],
        },
    }


# ------------------------------------------------------- solve-side metrics


def _parse_decisions(path: Path) -> dict:
    rows = []
    if not path.is_file():
        return {"timed_lines": 0, "wall_span_min": None, "tplus_span_min": None, "divergence_min": None}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"\s*-?\s*(\d{4}-\d\d-\d\dT\S+)\s+t\+(\d+)m", line)
        if not m:
            continue
        ts = time_axis.parse_ts(m.group(1))
        if ts is None:
            continue
        rows.append((ts, int(m.group(2))))
    if len(rows) < 2:
        return {"timed_lines": len(rows), "wall_span_min": None, "tplus_span_min": None, "divergence_min": None}
    rows.sort()
    wall = (rows[-1][0] - rows[0][0]) / 60.0
    tplus = float(rows[-1][1] - rows[0][1])
    return {
        "timed_lines": len(rows),
        "wall_span_min": round(wall, 2),
        "tplus_span_min": round(tplus, 2),
        "divergence_min": round(wall - tplus, 2),
    }


def analyze_solves(solves_root: Path, *, since: float | None = None) -> dict:
    events_count: dict[str, int] = {}
    waits: list[dict] = []
    unpaired = 0
    solved_times: dict[str, dict] = {}
    divergences = []
    if not solves_root or not Path(solves_root).is_dir():
        return {
            "solves_root": str(solves_root) if solves_root else "",
            "solves_with_events": 0,
            "events": {},
            "gate_waits": {"count": 0, "unpaired": 0, "stats": _stats([])},
            "blocked": {"solves_with_waits": 0, "wall_seconds": 0.0, "blocked_seconds": 0.0, "effective_seconds": 0.0},
            "decisions": {"checked": 0, "divergent": 0, "top": []},
        }
    for p in Path(solves_root).glob("*/state/events.jsonl"):
        solve = p.parent.parent
        evs = []
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            ts = time_axis.parse_ts(ev.get("ts"))
            if since is not None and ts is not None and ts < since:
                continue
            evs.append(ev)
        if not evs:
            continue
        events_count[solve.name] = len(evs)
        for ev in evs:
            name = ev.get("event")
            payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
            if name in ("gate_waiting", "gate_wait_start"):
                lane = payload.get("lane_id")
                paired = any(
                    e.get("event") in ("gate_wait_end", "gate_granted")
                    and (e.get("payload") or {}).get("lane_id") == lane
                    and (time_axis.parse_ts(e.get("ts")) or 0) >= (time_axis.parse_ts(ev.get("ts")) or 0)
                    for e in evs
                )
                if not paired:
                    unpaired += 1
        summary = time_axis.summarize_events(evs)
        for w in summary["waits"]:
            waits.append({"solve": solve.name, **w})
    for d in Path(solves_root).glob("*/state/decisions.md"):
        info = _parse_decisions(d)
        if info["timed_lines"]:
            solved_times[d.parent.parent.name] = info
            if info["divergence_min"] is not None and abs(info["divergence_min"]) >= 5:
                divergences.append({"solve": d.parent.parent.name, **info})
    for p in Path(solves_root).glob("*/state/events.jsonl"):
        if p.parent.parent.name not in events_count:
            continue
        evs = time_axis.load_solve_events(p.parent.parent)
        ts = time_axis.parse_ts(evs[0].get("ts")) if evs else None
        if since is not None and ts is not None and ts < since:
            continue
        summary = time_axis.summarize_events(evs)
        key = p.parent.parent.name
        if key not in solved_times:
            solved_times[key] = {"timed_lines": 0, "wall_span_min": None, "tplus_span_min": None, "divergence_min": None}
        solved_times[key].update({
            "wall_seconds": summary["wall_seconds"],
            "blocked_seconds": summary["blocked_seconds"],
            "effective_seconds": summary["effective_seconds"],
            "queue_seconds": summary["queue_seconds"],
            "exec_seconds": summary["exec_seconds"],
        })
    event_names: dict[str, int] = {}
    for p in Path(solves_root).glob("*/state/events.jsonl"):
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                ev = json.loads(line)
            except Exception:
                continue
            ts = time_axis.parse_ts(ev.get("ts"))
            if since is not None and ts is not None and ts < since:
                continue
            name = str(ev.get("event") or "")
            if name:
                event_names[name] = event_names.get(name, 0) + 1
    wait_values = [w["seconds"] for w in waits]
    solves_with_waits = {w["solve"] for w in waits}
    total_wall = sum(v.get("wall_seconds", 0.0) or 0.0 for v in solved_times.values())
    total_blocked = sum(v.get("blocked_seconds", 0.0) or 0.0 for v in solved_times.values())
    return {
        "solves_root": str(solves_root),
        "solves_with_events": len(events_count),
        "events": event_names,
        "gate_waits": {
            "count": len(waits),
            "unpaired": unpaired,
            "stats": _stats(wait_values),
            "top": sorted(waits, key=lambda w: w["seconds"], reverse=True)[:10],
        },
        "blocked": {
            "solves_with_waits": len(solves_with_waits),
            "wall_seconds": round(total_wall, 3),
            "blocked_seconds": round(total_blocked, 3),
            "effective_seconds": round(max(0.0, total_wall - total_blocked), 3),
        },
        "decisions": {
            "checked": len(solved_times),
            "divergent": len(divergences),
            "top": sorted(divergences, key=lambda x: abs(x["divergence_min"]), reverse=True)[:10],
        },
    }


# ------------------------------------------------------------- verdicts


def build_verdicts(session_metrics: dict, solve_metrics: dict, *, decision_threshold: float, silence_threshold: float) -> dict:
    h2 = session_metrics["h2"]
    h3 = session_metrics["h3"]
    waits = solve_metrics["gate_waits"]
    dec = solve_metrics["decisions"]
    # H1: blocked time exists in scheduler events but no runtime timebox consumption.
    if solve_metrics["solves_with_events"] == 0:
        h1 = {"verdict": "数据不足", "evidence": "没有调度器事件；需要在 FlagLane 侧补 timebox/blocked 埋点"}
    elif waits["count"] > 0 or dec["divergent"] > 0:
        h1 = {
            "verdict": "证实",
            "evidence": (
                f"存在 {waits['count']} 次闸门等待（最大 {waits['stats']['max']}s）"
                f"与 {dec['divergent']} 个 decisions t+ 和墙钟偏差 ≥5min 的题；"
                "timebox 配置未在运行时被消费，阻塞时间与有效执行时间未分开"
            ),
        }
    else:
        h1 = {"verdict": "数据不足", "evidence": "有调度事件但没有可配对的阻塞时长或 decisions 偏差"}

    if h2["pairs"] == 0:
        h2v = {"verdict": "数据不足", "evidence": "没有可配对的父子会话交接"}
    elif (h2["stats"]["median"] or 0) >= decision_threshold or (h2["share_over_60s"] or 0) >= 0.1:
        h2v = {
            "verdict": "证实",
            "evidence": f"{h2['pairs']} 次交接，中位 {h2['stats']['median']}s，≥60s 占 {h2['share_over_60s']:.1%}",
        }
    else:
        h2v = {"verdict": "证伪", "evidence": f"中位 {h2['stats']['median']}s 低于阈值 {decision_threshold}s"}

    if h3["children"] == 0:
        h3v = {"verdict": "数据不足", "evidence": "没有子会话"}
    elif h3["count_over_threshold"] > 0 and (
        h3["count_over_threshold"] / max(1, h3["gaps"]) >= 0.01 or (h3["report_coverage"] or 0) < 0.5
    ):
        h3v = {
            "verdict": "证实",
            "evidence": (
                f"≥{int(silence_threshold)}s 静默 {h3['count_over_threshold']} 次；"
                f"有上报工具的子会话 {h3['children_with_report']}/{h3['children']} "
                f"({(h3['report_coverage'] or 0):.1%})"
            ),
        }
    else:
        h3v = {"verdict": "证伪" if h3["gaps"] else "数据不足", "evidence": "未见显著静默或上报缺失"}

    h4 = {
        "verdict": "数据不足",
        "evidence": "timebox 为全局固定档位，无 category 映射；需按类别记录有效执行时间后才能判定错配",
    }

    if waits["count"] > 0:
        h5 = {
            "verdict": "证实",
            "evidence": (
                f"闸门等待 {waits['count']} 次，中位 {waits['stats']['median']}s，"
                f"最大 {waits['stats']['max']}s；未配对等待 {waits['unpaired']}"
            ),
        }
    elif solve_metrics["solves_with_events"] > 0:
        h5 = {"verdict": "证伪", "evidence": "本批调度事件中未出现闸门等待"}
    else:
        h5 = {"verdict": "数据不足", "evidence": "没有调度器事件"}

    return {
        "H1": h1,
        "H2": h2v,
        "H3": h3v,
        "H4": h4,
        "H5": h5,
    }


# ---------------------------------------------------------------- report


def render_markdown(result: dict) -> str:
    sc = result["session_counts"]
    h2 = result["h2"]
    h3 = result["h3"]
    lines = [
        "# FlagLane 速度偏盲会话诊断",
        "",
        f"- 生成时间: {result['generated_at']}",
        f"- 时间范围: {result.get('range') or '未限定'}",
        f"- 会话: {sc['total']}（leader {sc['leaders']} / 子会话 {sc['children']}，"
        f"有工具的子会话 {sc['children_with_tools']}），工具调用 {result['tool_calls']}",
        "",
        "## H1–H5 判定",
        "",
        "| 假设 | 判定 | 证据 |",
        "|---|---|---|",
    ]
    for hid, item in result["hypotheses"].items():
        lines.append(f"| {hid} | **{item['verdict']}** | {item['evidence']} |")
    lines.extend([
        "",
        "## H2 leader 决策间隔",
        "",
        f"- 有效交接 {h2['pairs']} 次（过滤跨夜/超长间隔 {h2['outliers']} 次）",
        f"- 中位 {h2['stats']['median']}s，p90 {h2['stats']['p90']}s，最大 {h2['stats']['max']}s",
        f"- ≥30s 占比 {h2['share_over_30s']}，≥60s 占比 {h2['share_over_60s']}",
        "",
    ])
    if h2["worst"]:
        lines.append("| leader | child | gap(s) | outlier |")
        lines.append("|---|---|---:|---|")
        for row in h2["worst"][:8]:
            lines.append(f"| {row['title'][:36]} | {row['child']} | {row['gap_seconds']} | {row['outlier']} |")
        lines.append("")
    lines.extend([
        "## H3 子 agent 静默与上报",
        "",
        f"- 工具间隔 {h3['gaps']} 个（过滤超长间隔 {h3['outliers']} 个）",
        f"- 中位 {h3['stats']['median']}s，p90 {h3['stats']['p90']}s，最大 {h3['stats']['max']}s",
        f"- ≥{int(h3['threshold'])}s: {h3['count_over_threshold']} 次；≥120s: {h3['count_over_120s']} 次",
        f"- 上报工具覆盖: {h3['children_with_report']}/{h3['children']} "
        f"({(h3['report_coverage'] or 0):.1%})",
        "",
    ])
    if h3["worst_children"]:
        lines.append("| child | agent | tools | max gap(s) | >60s | report |")
        lines.append("|---|---|---:|---:|---:|---:|")
        for row in h3["worst_children"][:8]:
            lines.append(
                f"| {row['title'][:32]} | {row['agent']} | {row['tools']} | "
                f"{row['max_gap_seconds']} | {row['gaps_over_60s']} | {row['report_tools']} |"
            )
        lines.append("")
    rep = result["repeats"]
    lines.extend([
        "## 重复操作",
        "",
        f"- 连续相同 tool call: {rep['consecutive_duplicates']}/{rep['total_tool_calls']}",
        f"- 同一路径读取 ≥3 次的会话: {rep['sessions_with_reread_ge3']}，"
        f"涉及调用 {rep['reread_calls']} 次",
        "",
    ])
    if rep["top_rereads"]:
        lines.append("| session | path | count |")
        lines.append("|---|---|---:|")
        for row in rep["top_rereads"][:8]:
            lines.append(f"| {row['session']} | {row['path'][-55:]} | {row['count']} |")
        lines.append("")
    solves = result["solves"]
    lines.extend([
        "## 调度器/解题事件",
        "",
        f"- 有 events.jsonl 的题: {solves['solves_with_events']}",
        f"- 闸门等待: {solves['gate_waits']['count']} 次（未配对 {solves['gate_waits']['unpaired']}），"
        f"中位 {solves['gate_waits']['stats']['median']}s，最大 {solves['gate_waits']['stats']['max']}s",
        f"- 阻塞时间汇总: wall={solves['blocked']['wall_seconds']}s, "
        f"blocked={solves['blocked']['blocked_seconds']}s, "
        f"effective={solves['blocked']['effective_seconds']}s",
        f"- decisions t+ 与墙钟偏差 ≥5min 的题: {solves['decisions']['divergent']}",
        "",
    ])
    lines.append("## 判定说明")
    lines.append("")
    lines.append(f"- 会话侧 H2/H3 阈值: decision={result['thresholds']['decision_seconds']}s, "
                 f"silence={result['thresholds']['silence_seconds']}s, max_gap={result['thresholds']['max_gap_seconds']}s")
    lines.append("- 原始数据只读；跨夜/长暂停间隔（> max_gap）计入 outlier，不污染中位数。")
    lines.append("")
    return "\n".join(lines)


# ------------------------------------------------------------------- CLI


def _date_epoch(value: str | None, *, end_of_day: bool = False) -> float | None:
    if not value:
        return None
    raw = value.strip()
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        raise SystemExit(f"[FAIL] 日期格式应为 YYYY-MM-DD 或 ISO-8601：{value}")
    if len(raw) == 10 and end_of_day:
        dt = dt.replace(hour=23, minute=59, second=59)
    return dt.timestamp()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="analyze opencode sessions for speed blindness")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--session", default=None, help="session id/slug/title 片段")
    ap.add_argument("--export", default=None, help="opencode session export JSON file")
    ap.add_argument("--since", default=None, help="YYYY-MM-DD")
    ap.add_argument("--until", default=None, help="YYYY-MM-DD")
    ap.add_argument("--all-agents", action="store_true", help="include non-ctf sessions")
    ap.add_argument("--exclude", default=os.environ.get("OPENCODE_SESSION_ID", ""),
                    help="session id to exclude (default current OPENCODE_SESSION_ID)")
    ap.add_argument("--solves-root", default=str(DEFAULT_SOLVES))
    ap.add_argument("--no-solves", action="store_true")
    ap.add_argument("--no-db", action="store_true", help="with --export: do not enrich children from DB")
    ap.add_argument("--max-gap-seconds", type=float, default=600.0)
    ap.add_argument("--decision-threshold", type=float, default=30.0)
    ap.add_argument("--silence-threshold", type=float, default=60.0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    since = _date_epoch(args.since)
    until = _date_epoch(args.until, end_of_day=True)
    exclude = {args.exclude} if args.exclude else set()

    if args.export:
        path = Path(args.export).expanduser()
        if not path.is_file():
            raise SystemExit(f"[FAIL] 导出文件不存在：{path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        session = parse_export(data)
        sessions = {session["id"]: session}
        if not args.no_db:
            extra = enrich_from_db(session, Path(args.db), ctf_only=False)
            for sid, s in extra.items():
                if sid not in sessions:
                    sessions[sid] = s
    else:
        if args.session:
            all_sessions = load_db_sessions(
                Path(args.db),
                since=since,
                until=until,
                ctf_only=not args.all_agents,
                exclude=exclude,
            )
            needle = args.session.lower()
            matched = {
                sid for sid, s in all_sessions.items()
                if needle in " ".join(str(s.get(k) or "") for k in ("id", "slug", "title", "agent")).lower()
            }
            selected = set(matched)
            changed = True
            while changed:
                changed = False
                for sid, s in all_sessions.items():
                    if s.get("parent_id") in selected and sid not in selected:
                        selected.add(sid)
                        changed = True
            sessions = {sid: all_sessions[sid] for sid in selected}
        else:
            sessions = load_db_sessions(
                Path(args.db),
                since=since,
                until=until,
                ctf_only=not args.all_agents,
                exclude=exclude,
            )

    metrics = analyze_sessions(
        sessions,
        decision_threshold=args.decision_threshold,
        silence_threshold=args.silence_threshold,
        max_gap=args.max_gap_seconds,
    )
    solve_metrics = (
        {"solves_root": "", "solves_with_events": 0, "events": {},
         "gate_waits": {"count": 0, "unpaired": 0, "stats": _stats([]), "top": []},
         "blocked": {"solves_with_waits": 0, "wall_seconds": 0.0, "blocked_seconds": 0.0, "effective_seconds": 0.0},
         "decisions": {"checked": 0, "divergent": 0, "top": []}}
        if args.no_solves
        else analyze_solves(Path(args.solves_root), since=since)
    )
    verdicts = build_verdicts(
        metrics,
        solve_metrics,
        decision_threshold=args.decision_threshold,
        silence_threshold=args.silence_threshold,
    )
    result = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "range": (f"{args.since or 'start'} ~ {args.until or 'now'}") if (args.since or args.until) else None,
        "thresholds": {
            "decision_seconds": args.decision_threshold,
            "silence_seconds": args.silence_threshold,
            "max_gap_seconds": args.max_gap_seconds,
        },
        **metrics,
        "solves": solve_metrics,
        "hypotheses": verdicts,
    }

    if args.json:
        text = json.dumps(result, ensure_ascii=False, indent=2)
    else:
        text = render_markdown(result)
    if args.out:
        out = Path(args.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + ("\n" if not text.endswith("\n") else ""), encoding="utf-8")
        print(f"[ OK ] report -> {out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
