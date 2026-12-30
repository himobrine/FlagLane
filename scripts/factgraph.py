#!/usr/bin/env python3
"""Typed fact graph for CTF solves.

The leader is the only writer: subagents report `FACT` blocks and the leader calls
this script. Every mutation rebuilds `facts/index.json` atomically, so agents can
always search the title/summary layer without parsing the whole directory.

Usage:
    python3 scripts/factgraph.py init   solves/<name>
    python3 scripts/factgraph.py add    solves/<name> --type vuln --title ... --summary ...
    python3 scripts/factgraph.py invalidate solves/<name> vuln-001 --reason ... --evidence ...
    python3 scripts/factgraph.py recheck solves/<name> loot-002 --verdict keep|drop --note ...
    python3 scripts/factgraph.py supersede solves/<name> vuln-001 --by vuln-002
    python3 scripts/factgraph.py checkpoint solves/<name> --note ...
    python3 scripts/factgraph.py rollback solves/<name> --checkpoint state/checkpoint-....md
    python3 scripts/factgraph.py index  solves/<name>
    python3 scripts/factgraph.py check  solves/<name> [--strict]
    python3 scripts/factgraph.py list   solves/<name> [--type vuln] [--status needs_recheck]
    python3 scripts/factgraph.py tree   solves/<name>
    python3 scripts/factgraph.py brief  solves/<name> --tag framework:flask
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import deque
from pathlib import Path

from ctf_common import (
    CONF_BASES,
    CONF_LEVELS,
    FACT_TYPES,
    STATUSES,
    atomic_write_text,
    load_config,
    now_iso,
    parse_iso,
    read_json,
    resolve_solve,
    solves_root,
    split_values,
    stamp,
    unique_path,
    write_json,
)

REQUIRED = (
    "id",
    "type",
    "title",
    "summary",
    "confidence",
    "parent_ids",
    "status",
    "created_by",
    "created_at",
    "updated_at",
)
INDEX_FIELDS = ("id", "type", "status", "title", "summary", "tags", "confidence", "updated_at")


class FactError(Exception):
    pass


# --------------------------------------------------------------------------- io


def _emit_event(solve: Path, event: str, payload: dict, status: str = "ok") -> None:
    """Best-effort structured event; never break the fact graph on logging errors."""
    try:
        import events as events_mod

        events_mod.emit_event(
            solve, event, actor="leader", payload=payload, status=status
        )
    except Exception:
        pass


def facts_dir(solve: Path) -> Path:
    return solve / "facts"


def state_dir(solve: Path) -> Path:
    return solve / "state"


def load_facts(solve: Path) -> dict[str, dict]:
    facts: dict[str, dict] = {}
    fd = facts_dir(solve)
    if not fd.is_dir():
        return facts
    for path in sorted(fd.glob("*.json")):
        if path.name == "index.json":
            continue
        try:
            obj = read_json(path)
        except (OSError, json.JSONDecodeError) as exc:
            raise FactError(f"{path.name}: 不是合法 JSON（{exc}）") from exc
        if not isinstance(obj, dict):
            raise FactError(f"{path.name}: 顶层必须是 object")
        fid = obj.get("id") or path.stem
        if path.stem != fid:
            raise FactError(f"{path.name}: 文件名与 id={fid} 不一致")
        facts[fid] = obj
    return facts


def save_fact(solve: Path, fact: dict) -> Path:
    path = facts_dir(solve) / f"{fact['id']}.json"
    write_json(path, fact)
    return path


def rebuild_index(solve: Path, facts: dict[str, dict] | None = None) -> Path:
    facts = load_facts(solve) if facts is None else facts
    entries = []
    for fid in sorted(facts):
        f = facts[fid]
        entry = {k: f.get(k) for k in INDEX_FIELDS}
        entry["confidence"] = (f.get("confidence") or {}).get("level")
        entries.append(entry)
    index = {"generated_at": now_iso(), "facts": entries}
    path = facts_dir(solve) / "index.json"
    write_json(path, index)
    return path


def init_solve(solve: Path) -> None:
    facts_dir(solve).mkdir(parents=True, exist_ok=True)
    state_dir(solve).mkdir(parents=True, exist_ok=True)
    index = facts_dir(solve) / "index.json"
    if not index.exists():
        write_json(index, {"generated_at": "", "facts": []})


# -------------------------------------------------------------------- helpers


def _next_id(facts: dict[str, dict], fact_type: str) -> str:
    pattern = re.compile(rf"^{re.escape(fact_type)}-(\d+)$")
    highest = 0
    for fid in facts:
        m = pattern.match(fid)
        if m:
            highest = max(highest, int(m.group(1)))
    return f"{fact_type}-{highest + 1:03d}"


def _normalise_parents(values) -> list[str]:
    return [p for p in split_values(values) if p]


def _validate_parents(facts: dict[str, dict], parents: list[str], self_id: str = "") -> None:
    for parent in parents:
        if parent == self_id:
            raise FactError(f"{self_id}: 不能依赖自己")
        if parent not in facts:
            raise FactError(f"parent_ids 引用了不存在的 fact：{parent}")
        if facts[parent].get("status") == "invalidated":
            raise FactError(f"parent fact 已失效，不能作为新 fact 的依据：{parent}")


def _descendants(facts: dict[str, dict], root: str) -> list[str]:
    children: dict[str, list[str]] = {}
    for fid, f in facts.items():
        for parent in f.get("parent_ids") or []:
            children.setdefault(parent, []).append(fid)
    seen: list[str] = []
    visited: set[str] = set()
    queue = deque(children.get(root, []))
    while queue:
        fid = queue.popleft()
        if fid in visited:
            continue
        visited.add(fid)
        seen.append(fid)
        queue.extend(children.get(fid, []))
    return seen


def _mark_needs_recheck(facts: dict[str, dict], root: str) -> list[str]:
    affected: list[str] = []
    reason = f"upstream:{root}"
    for fid in _descendants(facts, root):
        fact = facts[fid]
        if fact.get("status") in ("invalidated", "superseded"):
            continue
        reasons = fact.setdefault("recheck_reasons", [])
        if reason not in reasons:
            reasons.append(reason)
        fact["status"] = "needs_recheck"
        fact["updated_at"] = now_iso()
        affected.append(fid)
    return affected


def _facts_from_ids(facts: dict[str, dict], ids: list[str]) -> list[dict]:
    return [facts[fid] for fid in ids if fid in facts]


def write_revision(
    solve: Path,
    *,
    trigger: str,
    invalidated: dict | None,
    affected: list[str],
    reopened: list[str],
    by: str,
    facts: dict[str, dict],
) -> Path:
    state_dir(solve).mkdir(parents=True, exist_ok=True)
    path = unique_path(state_dir(solve), f"revision-{stamp()}")
    revision_id = path.stem
    lines = [
        f"# REVISION ORDER {revision_id}",
        "",
        f"- 触发：{trigger}",
        f"- by：{by}",
        f"- 生成时间：{now_iso()}",
    ]
    if invalidated:
        lines.append(f"- 失效 fact：{invalidated['id']}（{invalidated.get('title', '')}）")
    else:
        lines.append("- 失效 fact：无（路径级回滚）")
    lines += ["", "## needs_recheck（必须逐条复核）", ""]
    if affected:
        for fact in _facts_from_ids(facts, affected):
            reasons = ", ".join(fact.get("recheck_reasons") or [])
            lines.append(f"- [ ] {fact['id']} — {fact.get('title', '')}（原因：{reasons or 'upstream'}）")
    else:
        lines.append("- 无（本 fact 没有下游）")
    lines += ["", "## 因该 fact 被排除、现需重新评估的路径", ""]
    if reopened:
        lines += [f"- [ ] {item}" for item in reopened]
    else:
        lines.append("- 无记录（重新检查时补充）")
    lines += [
        "",
        "## 对当前 lane 的指令",
        "",
        "1. 第一动作：读 `state/latest.md`，不要从旧 `journal.md` 重新推演。",
        "2. 逐条复核上面的 fact，给出 keep|drop，由 leader 执行：",
        f"   `python3 scripts/factgraph.py recheck {solve.name} <fact-id> --verdict keep|drop --note \"...\"`",
        "3. 复核完成前，不得把 `needs_recheck` 的 fact 当作已确认前提。",
        "4. 复核结论写进报告，由 leader 落盘；不要直接改 `facts/`。",
        "",
    ]
    atomic_write_text(path, "\n".join(lines))
    return path


def add_revision(
    solve: Path,
    note: str,
    *,
    lane: str = "",
    trigger: str = "human_redirect",
    by: str = "leader",
) -> Path:
    """Write a human-correction REVISION ORDER without invalidating a fact."""
    solve = Path(solve)
    state_dir(solve).mkdir(parents=True, exist_ok=True)
    path = unique_path(state_dir(solve), f"revision-{stamp()}")
    lines = [
        f"# REVISION ORDER {path.stem}",
        "",
        f"- 触发：{trigger}",
        f"- by：{by}",
        f"- 生成时间：{now_iso()}",
        f"- lane：{lane or '-'}",
        "",
        "## 人工修正指令",
        "",
        (note or "").strip() or "（无补充说明）",
        "",
        "## 后续 lane 要求",
        "",
        "1. 第一动作：读 `state/latest.md` 与 `facts/index.json`（只读 title/summary 层）。",
        "2. 紧扣上面的修正指令，不要重复之前已判定走偏的方向。",
        "3. 有新发现时按 FACT 块回传，由 leader 落盘；不要直接改 `facts/` 或 `state/`。",
        "",
    ]
    atomic_write_text(path, "\n".join(lines))
    _emit_event(solve, "revision_added", {"revision": path.name, "lane": lane or "", "trigger": trigger})
    return path


# ------------------------------------------------------------------ mutations


def _validate_refs(refs: list[str]) -> None:
    for ref in refs:
        if not ref:
            continue
        if "://" in ref or ref.startswith("/") or ".." in ref:
            raise FactError(f"refs 只能指向本题 artifacts/ 下的文件，收到：{ref}")
        if not ref.startswith("artifacts/"):
            raise FactError(f"refs 必须以 artifacts/ 开头（长证据放 artifacts/），收到：{ref}")


def add_fact(
    solve: Path,
    fact_type: str,
    title: str,
    summary: str,
    *,
    parents=None,
    tags=None,
    confidence: str = "medium",
    basis: str = "inference",
    doc: str = "",
    refs=None,
    by: str = "leader",
) -> dict:
    if fact_type not in FACT_TYPES:
        raise FactError(f"type 必须是 {'/'.join(FACT_TYPES)}")
    if confidence not in CONF_LEVELS:
        raise FactError(f"confidence 必须是 {'/'.join(CONF_LEVELS)}")
    if basis not in CONF_BASES:
        raise FactError(f"basis 必须是 {'/'.join(CONF_BASES)}")
    title = (title or "").strip()
    summary = (summary or "").strip()
    if not title:
        raise FactError("title 不能为空")
    if not summary:
        raise FactError("summary 不能为空")
    cfg = load_config()
    if len(doc.encode("utf-8")) > int(cfg["fact_doc_max_bytes"]):
        raise FactError(f"doc 超过 {cfg['fact_doc_max_bytes']} 字节，长证据请放 refs 指向 artifacts/")
    init_solve(solve)
    facts = load_facts(solve)
    parents = _normalise_parents(parents)
    _validate_parents(facts, parents)
    refs = split_values(refs)
    _validate_refs(refs)
    fid = _next_id(facts, fact_type)
    now = now_iso()
    fact = {
        "id": fid,
        "type": fact_type,
        "title": title,
        "summary": summary,
        "doc": doc,
        "refs": refs,
        "confidence": {"level": confidence, "basis": basis},
        "parent_ids": parents,
        "tags": split_values(tags),
        "status": "active",
        "created_by": by,
        "created_at": now,
        "updated_at": now,
    }
    save_fact(solve, fact)
    rebuild_index(solve)
    _emit_event(solve, "fact_added", {"fact_id": fid, "type": fact_type})
    return fact


def invalidate_fact(
    solve: Path,
    fact_id: str,
    reason: str,
    evidence: str,
    *,
    reopened=None,
    by: str = "leader",
    confidence_after: str = "low",
) -> tuple[Path, list[str]]:
    if confidence_after not in CONF_LEVELS:
        raise FactError(f"confidence_after 必须是 {'/'.join(CONF_LEVELS)}")
    facts = load_facts(solve)
    if fact_id not in facts:
        raise FactError(f"fact 不存在：{fact_id}")
    fact = facts[fact_id]
    if fact.get("status") == "invalidated":
        raise FactError(f"{fact_id} 已经失效，不要重复失效")
    before = (fact.get("confidence") or {}).get("level", "medium")
    fact.setdefault("invalidations", []).append(
        {
            "at": now_iso(),
            "by": by,
            "reason": reason,
            "evidence": evidence,
            "confidence_before": before,
            "confidence_after": confidence_after,
            "reopened_paths": list(reopened or []),
        }
    )
    fact["confidence"] = {"level": confidence_after, "basis": "inference"}
    fact["status"] = "invalidated"
    fact["updated_at"] = now_iso()
    affected = _mark_needs_recheck(facts, fact_id)
    revision = write_revision(
        solve,
        trigger=f"invalidate {fact_id}",
        invalidated=fact,
        affected=affected,
        reopened=list(reopened or []),
        by=by,
        facts=facts,
    )
    save_fact(solve, fact)
    for fid in affected:
        save_fact(solve, facts[fid])
    rebuild_index(solve, facts)
    _emit_event(
        solve,
        "fact_invalidated",
        {"fact_id": fact_id, "revision": revision.name, "affected": affected},
    )
    return revision, affected


def recheck_fact(
    solve: Path,
    fact_id: str,
    verdict: str,
    note: str,
    *,
    by: str = "leader",
) -> tuple[str, Path | None]:
    if verdict not in ("keep", "drop"):
        raise FactError("verdict 必须是 keep|drop")
    facts = load_facts(solve)
    if fact_id not in facts:
        raise FactError(f"fact 不存在：{fact_id}")
    fact = facts[fact_id]
    if fact.get("status") != "needs_recheck":
        raise FactError(f"{fact_id} 的状态是 {fact.get('status')}，不是 needs_recheck")
    fact.setdefault("rechecks", []).append(
        {"at": now_iso(), "by": by, "verdict": verdict, "note": note}
    )
    if verdict == "keep":
        fact["status"] = "active"
        fact["recheck_reasons"] = []
        fact["updated_at"] = now_iso()
        save_fact(solve, fact)
        rebuild_index(solve, facts)
        _emit_event(solve, "fact_rechecked", {"fact_id": fact_id, "verdict": "keep"})
        return "keep", None
    # drop == the downstream fact is wrong too: persist the verdict, then cascade.
    save_fact(solve, fact)
    revision, _ = invalidate_fact(
        solve,
        fact_id,
        reason=f"recheck drop：{note}",
        evidence=note,
        by=by,
        confidence_after="low",
    )
    _emit_event(solve, "fact_rechecked", {"fact_id": fact_id, "verdict": "drop", "revision": revision.name})
    return "drop", revision


def supersede_fact(solve: Path, old_id: str, new_id: str, *, by: str = "leader") -> dict:
    facts = load_facts(solve)
    if old_id not in facts or new_id not in facts:
        raise FactError("old/new fact 必须都存在")
    old = facts[old_id]
    old["status"] = "superseded"
    old["superseded_by"] = new_id
    old["updated_at"] = now_iso()
    old.setdefault("supersessions", []).append({"at": now_iso(), "by": by, "by_fact": new_id})
    save_fact(solve, old)
    rebuild_index(solve, facts)
    _emit_event(solve, "fact_superseded", {"fact_id": old_id, "by_fact": new_id})
    return old


def checkpoint(solve: Path, note: str = "") -> Path:
    latest = state_dir(solve) / "latest.md"
    if not latest.is_file():
        raise FactError(f"缺少 {latest}，先写 STATE 再 checkpoint")
    cfg = load_config()
    text = latest.read_text(encoding="utf-8", errors="replace")
    lines = len(text.splitlines())
    if lines > int(cfg["state_max_lines"]):
        raise FactError(f"STATE 有 {lines} 行，超过上限 {cfg['state_max_lines']}，先压缩")
    path = unique_path(state_dir(solve), f"checkpoint-{stamp()}")
    header = f"<!-- checkpoint {now_iso()} note: {note or '-'} lines: {lines} -->\n"
    atomic_write_text(path, header + text)
    _emit_event(solve, "checkpoint", {"file": path.name, "note": note})
    return path


def rollback_to_checkpoint(
    solve: Path,
    checkpoint_path: Path,
    *,
    reason: str = "",
    by: str = "leader",
) -> tuple[Path, list[str]]:
    if not checkpoint_path.is_file():
        raise FactError(f"checkpoint 不存在：{checkpoint_path}")
    text = checkpoint_path.read_text(encoding="utf-8", errors="replace")
    if text.startswith("<!-- checkpoint"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
    state_dir(solve).mkdir(parents=True, exist_ok=True)
    atomic_write_text(state_dir(solve) / "latest.md", text)
    facts = load_facts(solve)
    cutoff = checkpoint_path.stat().st_mtime
    affected: list[str] = []
    for fid, fact in facts.items():
        if fact.get("status") in ("invalidated", "superseded"):
            continue
        created = parse_iso(fact.get("created_at", ""))
        if created is None:
            continue
        if created.timestamp() > cutoff:
            reasons = fact.setdefault("recheck_reasons", [])
            tag = f"path_rollback:{checkpoint_path.stem}"
            if tag not in reasons:
                reasons.append(tag)
            fact["status"] = "needs_recheck"
            fact["updated_at"] = now_iso()
            affected.append(fid)
    revision = write_revision(
        solve,
        trigger=f"path rollback -> {checkpoint_path.name}" + (f"（{reason}）" if reason else ""),
        invalidated=None,
        affected=affected,
        reopened=[],
        by=by,
        facts=facts,
    )
    for fid in affected:
        save_fact(solve, facts[fid])
    rebuild_index(solve, facts)
    _emit_event(solve, "rollback", {"revision": revision.name, "affected": affected})
    return revision, affected


# ------------------------------------------------------------------ validation


def _revision_coverage(solve: Path) -> tuple[set[str], list[str]]:
    covered: set[str] = set()
    listed: list[str] = []
    sd = state_dir(solve)
    if not sd.is_dir():
        return covered, listed
    item = re.compile(r"^\s*-\s*\[[ xX]\]\s*([a-z]+-\d+)\b")
    for path in sorted(sd.glob("revision-*.md")):
        in_section = False
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("## "):
                in_section = line.strip().lower().startswith("## needs_recheck")
                continue
            if not in_section:
                continue
            m = item.match(line)
            if m:
                covered.add(m.group(1))
                listed.append(m.group(1))
    return covered, listed


def _find_cycle(facts: dict[str, dict]) -> list[str] | None:
    color: dict[str, int] = {}

    def dfs(node: str, stack: list[str]) -> list[str] | None:
        color[node] = 1
        for parent in facts[node].get("parent_ids") or []:
            if parent not in facts:
                continue
            if color.get(parent) == 1:
                return stack + [parent]
            if color.get(parent, 0) == 0:
                found = dfs(parent, stack + [parent])
                if found:
                    return found
        color[node] = 2
        return None

    for fid in facts:
        if color.get(fid, 0) == 0:
            found = dfs(fid, [fid])
            if found:
                return found
    return None


def check_graph(solve: Path, *, strict: bool = False, cfg: dict | None = None) -> tuple[list[str], list[str]]:
    """Return (errors, warnings). Never prints; callers own presentation."""
    cfg = cfg or load_config()
    errors: list[str] = []
    warnings: list[str] = []
    fd, sd = facts_dir(solve), state_dir(solve)
    facts: dict[str, dict] = {}

    if not fd.is_dir():
        msg = "facts/ 不存在（未启用 typed fact graph）"
        (errors if strict else warnings).append(msg)
    else:
        try:
            facts = load_facts(solve)
        except FactError as exc:
            errors.append(str(exc))
            facts = {}
        if not (fd / "index.json").is_file():
            errors.append("facts/index.json 缺失（运行 factgraph.py index）")

    for fid, fact in facts.items():
        for key in REQUIRED:
            if key not in fact:
                errors.append(f"{fid}: 缺少必填字段 {key}")
        if fact.get("type") not in FACT_TYPES:
            errors.append(f"{fid}: type={fact.get('type')} 非法")
        if fact.get("status") not in STATUSES:
            errors.append(f"{fid}: status={fact.get('status')} 非法")
        conf = fact.get("confidence")
        if not isinstance(conf, dict) or conf.get("level") not in CONF_LEVELS:
            errors.append(f"{fid}: confidence.level 必须是 {'/'.join(CONF_LEVELS)}")
        elif conf.get("basis") not in CONF_BASES:
            errors.append(f"{fid}: confidence.basis 必须是 {'/'.join(CONF_BASES)}")
        if not str(fact.get("title", "")).strip():
            errors.append(f"{fid}: title 为空")
        if not str(fact.get("summary", "")).strip():
            errors.append(f"{fid}: summary 为空")
        parents = fact.get("parent_ids")
        if not isinstance(parents, list):
            errors.append(f"{fid}: parent_ids 必须是数组")
            parents = []
        for parent in parents:
            if parent not in facts:
                errors.append(f"{fid}: parent_ids 指向不存在的 {parent}")
        if fact.get("status") == "invalidated":
            inv = fact.get("invalidations") or []
            if not inv:
                errors.append(f"{fid}: status=invalidated 但没有 invalidation 记录")
            for record in inv:
                for key in ("at", "by", "reason", "evidence"):
                    if not record.get(key):
                        errors.append(f"{fid}: invalidation 记录缺少 {key}")
        if fact.get("status") == "superseded" and fact.get("superseded_by") not in facts:
            errors.append(f"{fid}: superseded 但 superseded_by 不是现存 fact")
        if fact.get("status") == "needs_recheck":
            reasons = fact.get("recheck_reasons") or []
            if not reasons:
                errors.append(f"{fid}: needs_recheck 但没有 recheck_reasons")
        tags = fact.get("tags")
        if tags is not None and not isinstance(tags, list):
            errors.append(f"{fid}: tags 必须是数组")
        doc = fact.get("doc") or ""
        if isinstance(doc, str) and len(doc.encode("utf-8")) > int(cfg["fact_doc_max_bytes"]):
            errors.append(f"{fid}: doc 超过 {cfg['fact_doc_max_bytes']} 字节，长证据放 refs")
        for key in ("created_at", "updated_at"):
            if parse_iso(fact.get(key, "")) is None:
                errors.append(f"{fid}: {key} 不是 ISO 时间")

    cycle = _find_cycle(facts)
    if cycle:
        errors.append("parent_ids 存在环：" + " -> ".join(cycle))

    index_path = fd / "index.json"
    if facts and index_path.is_file():
        try:
            index = read_json(index_path)
            entries = {e.get("id"): e for e in index.get("facts", [])}
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"index.json 不可读：{exc}")
            entries = {}
        if set(entries) != set(facts):
            errors.append("index.json 与 facts/*.json 不一致（运行 factgraph.py index）")
        else:
            for fid, fact in facts.items():
                entry = entries[fid]
                for key in ("title", "summary", "status"):
                    if entry.get(key) != fact.get(key):
                        errors.append(f"{fid}: index.json 的 {key} 已过期（运行 index）")
                        break

    covered, listed = _revision_coverage(solve)
    pending = {fid for fid, f in facts.items() if f.get("status") == "needs_recheck"}
    for fid in sorted(pending - covered):
        errors.append(f"{fid}: needs_recheck 但未出现在任何 REVISION ORDER")
    for fid in sorted(set(listed) - set(facts)):
        warnings.append(f"REVISION ORDER 引用了已不存在的 fact：{fid}")

    active = [fid for fid, f in facts.items() if f.get("status") == "active"]
    if len(active) > int(cfg["facts_max_active"]):
        warnings.append(f"active fact {len(active)} 条，超过 {cfg['facts_max_active']}，考虑归档")

    if not sd.is_dir():
        msg = "state/ 不存在（未启用 STATE 协议）"
        (errors if strict else warnings).append(msg)
    else:
        latest = sd / "latest.md"
        if not latest.is_file():
            (errors if strict else warnings).append("state/latest.md 缺失")
        else:
            lines = len(latest.read_text(encoding="utf-8", errors="replace").splitlines())
            if lines > int(cfg["state_max_lines"]):
                errors.append(f"state/latest.md 有 {lines} 行，超过上限 {cfg['state_max_lines']}")
        scope = sd / "scope.md"
        if not scope.is_file() or not scope.read_text(encoding="utf-8", errors="replace").strip():
            (errors if strict else warnings).append("state/scope.md 缺失或为空，范围约束无法下发")
        decisions = sd / "decisions.md"
        if decisions.is_file():
            for lineno, line in enumerate(decisions.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if not re.search(r"t\+\d+m", line) or "action=" not in line:
                    warnings.append(f"state/decisions.md:{lineno} 不符合 't+<分钟> action=...' 格式")

    return errors, warnings


# ----------------------------------------------------------------------- brief


def family_brief(current: Path, tags: list[str], limit: int | None = None) -> list[dict]:
    tags = split_values(tags)
    if not tags:
        return []
    cfg = load_config()
    limit = int(limit or cfg["family_brief_max"])
    wanted = set(tags)
    hits: list[tuple[int, str, str, dict]] = []
    root = solves_root()
    if not root.is_dir():
        return []
    for index_path in sorted(root.glob("*/facts/index.json")):
        solve_dir = index_path.parent.parent
        if solve_dir.name.startswith("_") or solve_dir.resolve() == current.resolve():
            continue
        try:
            index = read_json(index_path)
        except (OSError, json.JSONDecodeError):
            continue
        for entry in index.get("facts", []):
            if entry.get("type") == "flag":
                continue
            if entry.get("status") not in ("active", "superseded"):
                continue
            overlap = wanted & set(entry.get("tags") or [])
            if overlap:
                hits.append((len(overlap), str(entry.get("updated_at", "")), solve_dir.name, entry))
    hits.sort(key=lambda item: (item[0], item[1]), reverse=True)
    out, seen = [], set()
    for _, _, solve_name, entry in hits:
        key = (solve_name, entry.get("id"))
        if key in seen:
            continue
        seen.add(key)
        row = dict(entry)
        row["solve"] = solve_name
        out.append(row)
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------------------------- cli


def _print_errors(errors: list[str], warnings: list[str], prefix: str = "graph") -> int:
    for msg in warnings:
        print(f"[WARN] {prefix}: {msg}")
    for msg in errors:
        print(f"[FAIL] {prefix}: {msg}")
    if not errors:
        print(f"[ OK ] {prefix}: 校验通过（{len(warnings)} 警告）")
    return 1 if errors else 0


def cmd_add(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        fact = add_fact(
            solve,
            args.type,
            args.title,
            args.summary,
            parents=args.parent,
            tags=args.tag,
            confidence=args.confidence,
            basis=args.basis,
            doc=args.doc,
            refs=args.ref,
            by=args.by,
        )
    except FactError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"[ OK ] {fact['id']} -> facts/{fact['id']}.json")
    print(f"       {fact['title']}（{fact['confidence']['level']}/{fact['confidence']['basis']}）")
    return 0


def cmd_invalidate(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        revision, affected = invalidate_fact(
            solve,
            args.fact_id,
            args.reason,
            args.evidence,
            reopened=args.reopened,
            by=args.by,
            confidence_after=args.confidence_after,
        )
    except FactError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"[ OK ] {args.fact_id} -> invalidated")
    print(f"[ OK ] revision -> {revision.relative_to(solve) if revision.is_relative_to(solve) else revision}")
    print(f"[ OK ] needs_recheck：{', '.join(affected) if affected else '无'}")
    return 0


def cmd_revision(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        path = add_revision(
            solve,
            args.note,
            lane=args.lane or "",
            trigger=args.trigger,
            by=args.by,
        )
    except FactError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"[ OK ] revision -> {path.name}")
    return 0


def cmd_recheck(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        verdict, revision = recheck_fact(solve, args.fact_id, args.verdict, args.note, by=args.by)
    except FactError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"[ OK ] {args.fact_id} recheck -> {verdict}")
    if revision:
        print(f"[ OK ] {args.fact_id} 判为 drop，级联生成 {revision.name}")
    return 0


def cmd_supersede(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        supersede_fact(solve, args.fact_id, args.by_fact, by=args.by)
    except FactError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"[ OK ] {args.fact_id} -> superseded by {args.by_fact}（下游未自动重标，必要时手动 invalidate）")
    return 0


def cmd_checkpoint(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        path = checkpoint(solve, args.note)
    except FactError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"[ OK ] checkpoint -> {path.relative_to(solve) if path.is_relative_to(solve) else path}")
    return 0


def cmd_rollback(args) -> int:
    solve = resolve_solve(args.solve)
    cp = Path(args.checkpoint).expanduser()
    if not cp.is_file():
        cp = (solve / args.checkpoint).resolve()
    if not cp.is_file():
        cp = (state_dir(solve) / args.checkpoint).resolve()
    try:
        revision, affected = rollback_to_checkpoint(solve, cp, reason=args.reason, by=args.by)
    except FactError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"[ OK ] state/latest.md 已恢复到 {cp.name}")
    print(f"[ OK ] revision -> {revision.name}")
    print(f"[ OK ] needs_recheck：{', '.join(affected) if affected else '无'}")
    return 0


def cmd_index(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        path = rebuild_index(solve)
    except FactError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"[ OK ] index -> {path.relative_to(solve) if path.is_relative_to(solve) else path}")
    return 0


def cmd_check(args) -> int:
    solve = resolve_solve(args.solve)
    if not solve.is_dir():
        print(f"[FAIL] 目录不存在：{solve}")
        return 1
    errors, warnings = check_graph(solve, strict=args.strict)
    return _print_errors(errors, warnings)


def cmd_list(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        facts = load_facts(solve)
    except FactError as exc:
        print(f"[FAIL] {exc}")
        return 1
    rows = []
    wanted_tags = set(split_values(args.tag))
    for fid in sorted(facts):
        fact = facts[fid]
        if args.type and fact.get("type") != args.type:
            continue
        if args.status and fact.get("status") != args.status:
            continue
        if wanted_tags and not (wanted_tags & set(fact.get("tags") or [])):
            continue
        rows.append(fact)
    if not rows:
        print("（无匹配 fact）")
        return 0
    for fact in rows:
        level = (fact.get("confidence") or {}).get("level", "?")
        print(f"{fact['id']}\t{fact.get('type')}\t{fact.get('status')}\t{level}\t{fact.get('title', '')}")
    return 0


def cmd_tree(args) -> int:
    solve = resolve_solve(args.solve)
    try:
        facts = load_facts(solve)
    except FactError as exc:
        print(f"[FAIL] {exc}")
        return 1
    if not facts:
        print("（无 fact）")
        return 0
    children: dict[str, list[str]] = {}
    for fid, fact in facts.items():
        for parent in fact.get("parent_ids") or []:
            children.setdefault(parent, []).append(fid)
    roots = [fid for fid, fact in facts.items() if not (fact.get("parent_ids") or [])]
    seen: set[str] = set()

    def show(fid: str, depth: int) -> None:
        if fid in seen:
            return
        seen.add(fid)
        fact = facts[fid]
        print(f"{'  ' * depth}{fid} [{fact.get('status')}] {fact.get('title', '')}")
        for child in sorted(children.get(fid, [])):
            show(child, depth + 1)

    for fid in sorted(roots):
        show(fid, 0)
    for fid in sorted(facts):
        if fid not in seen:
            show(fid, 0)
    return 0


def cmd_brief(args) -> int:
    solve = resolve_solve(args.solve)
    rows = family_brief(solve, args.tag, args.limit)
    if not rows:
        print("（无同家族线索）")
        return 0
    for row in rows:
        print(f"- [{row.get('id')}] {row.get('solve')} — {row.get('title')} — {row.get('summary')}")
    return 0


def cmd_init(args) -> int:
    solve = resolve_solve(args.solve)
    solve.mkdir(parents=True, exist_ok=True)
    init_solve(solve)
    print(f"[ OK ] facts/ state/ 已就绪：{solve}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="typed fact graph")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init")
    p.add_argument("solve")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("add")
    p.add_argument("solve")
    p.add_argument("--type", required=True, choices=FACT_TYPES)
    p.add_argument("--title", required=True)
    p.add_argument("--summary", required=True)
    p.add_argument("--doc", default="")
    p.add_argument("--ref", action="append",
                   help="证据路径，必须以 artifacts/ 开头（work/ 和 URL 会被拒绝）")
    p.add_argument("--confidence", default="medium", choices=CONF_LEVELS)
    p.add_argument("--basis", default="inference", choices=CONF_BASES)
    p.add_argument("--parent", action="append")
    p.add_argument("--tag", action="append")
    p.add_argument("--by", default="leader")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("invalidate")
    p.add_argument("solve")
    p.add_argument("fact_id")
    p.add_argument("--reason", required=True)
    p.add_argument("--evidence", required=True)
    p.add_argument("--reopened", action="append", help="被该 fact 排除、需要重新评估的路径")
    p.add_argument("--confidence-after", default="low", choices=CONF_LEVELS)
    p.add_argument("--by", default="leader")
    p.set_defaults(func=cmd_invalidate)

    p = sub.add_parser("recheck")
    p.add_argument("solve")
    p.add_argument("fact_id")
    p.add_argument("--verdict", required=True, choices=("keep", "drop"))
    p.add_argument("--note", default="")
    p.add_argument("--by", default="leader")
    p.set_defaults(func=cmd_recheck)

    p = sub.add_parser("revision")
    p.add_argument("solve")
    p.add_argument("--note", required=True)
    p.add_argument("--lane", default="")
    p.add_argument("--trigger", default="human_redirect")
    p.add_argument("--by", default="leader")
    p.set_defaults(func=cmd_revision)

    p = sub.add_parser("supersede")
    p.add_argument("solve")
    p.add_argument("fact_id")
    p.add_argument("--by-fact", required=True)
    p.add_argument("--by", default="leader")
    p.set_defaults(func=cmd_supersede)

    p = sub.add_parser("checkpoint")
    p.add_argument("solve")
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_checkpoint)

    p = sub.add_parser("rollback")
    p.add_argument("solve")
    p.add_argument("--checkpoint", required=True)
    p.add_argument("--reason", default="")
    p.add_argument("--by", default="leader")
    p.set_defaults(func=cmd_rollback)

    p = sub.add_parser("index")
    p.add_argument("solve")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("check")
    p.add_argument("solve")
    p.add_argument("--strict", action="store_true")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("list")
    p.add_argument("solve")
    p.add_argument("--type", choices=FACT_TYPES)
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--tag", action="append")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("tree")
    p.add_argument("solve")
    p.set_defaults(func=cmd_tree)

    p = sub.add_parser("brief")
    p.add_argument("solve")
    p.add_argument("--tag", action="append", required=True)
    p.add_argument("--limit", type=int)
    p.set_defaults(func=cmd_brief)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())