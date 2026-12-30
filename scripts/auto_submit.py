#!/usr/bin/env python3
"""Deterministic P2 auto-submit for candidate flags (default OFF).

The LLM only produces candidate flags and fact evidence. This script is run by
the external scheduler or a human; it validates the candidate against the fact
graph / check_solve gate, enforces policy, calls the platform adapter, and
writes audit records. It never prints or stores the platform token.

Usage:
    python3 scripts/auto_submit.py evaluate <solve> [--challenge-id ID] [--platform ctfd] [--fact-id flag-001]
    python3 scripts/auto_submit.py submit   <solve> --challenge-id ID [--platform ctfd] [--mode ...] [--yes] [--authorized-by NAME]
    python3 scripts/auto_submit.py status   <solve> [--json]
    python3 scripts/auto_submit.py audit    <solve> [--json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import events as events_mod  # noqa: E402
import factgraph  # noqa: E402
from ctf_common import (  # noqa: E402
    load_config,
    now_iso,
    parse_flag_format,
    check_flag_format,
    read_json,
    resolve_solve,
    write_json,
)
from platforms import AdapterError, get_adapter  # noqa: E402

FLAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}\{[^{}\n]{1,200}\}$")
CONF_ORDER = {"low": 0, "medium": 1, "high": 2}
MODES = ("dry_run", "confirm", "unattended")
TERMINAL_RESULTS = ("accepted", "rejected", "duplicate")
RETRYABLE_RESULTS = ("rate_limited", "error")
BASIS_ALIASES = {"external_ref": "external"}

CHALLENGE_ID_RE = re.compile(
    r"^\s*[-*]?\s*(?:challenge[ _-]?id|题目\s*(?:id|ID|编号)?|题号)\s*[:：]\s*(.+?)\s*$",
    re.IGNORECASE,
)


class AutoSubmitError(RuntimeError):
    pass


# ---------------------------------------------------------------------- state


def state_path(solve: Path) -> Path:
    return solve / "state" / "auto_submit.json"


def load_state(solve: Path) -> dict:
    path = state_path(solve)
    if not path.is_file():
        return {"version": 1, "submissions": {}, "rate": {}}
    try:
        data = read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        raise AutoSubmitError(f"{path} 不可读：{exc}") from exc
    if not isinstance(data, dict):
        raise AutoSubmitError(f"{path} 顶层必须是 object")
    data.setdefault("version", 1)
    data.setdefault("submissions", {})
    data.setdefault("rate", {})
    return data


def save_state(solve: Path, state: dict) -> None:
    write_json(state_path(solve), state)


# -------------------------------------------------------------------- helpers


def _cfg_auto() -> dict:
    return load_config().get("auto_submit") or {}


def _flag_hash(flag: str) -> str:
    return hashlib.sha256(flag.encode("utf-8")).hexdigest()


def _normalise_allowed_basis(values) -> set[str]:
    out: set[str] = set()
    for item in values or []:
        key = str(item).strip()
        out.add(BASIS_ALIASES.get(key, key))
    return out


def resolve_challenge_id(cli_value: str | None, solve: Path) -> str:
    if cli_value:
        return str(cli_value).strip()
    env = os.environ.get("CTF_CHALLENGE_ID", "").strip()
    if env:
        return env
    brief = solve / "00-brief.md"
    if brief.is_file():
        for line in brief.read_text(encoding="utf-8", errors="replace").splitlines():
            m = CHALLENGE_ID_RE.match(line)
            if m:
                return m.group(1).strip().strip("`'\"")
    return ""


def _emit(solve: Path, event: str, payload: dict, *, status: str = "ok", audit: bool = True) -> None:
    if not audit:
        return
    try:
        events_mod.emit_event(
            solve,
            event,
            actor="auto_submit",
            payload=payload,
            status=status,
        )
    except Exception:
        # Audit logging must not break the deterministic submit path.
        pass


def append_journal(solve: Path, *, phenomenon: str, judgement: str, action: str, result: str) -> None:
    path = solve / "journal.md"
    block = (
        f"现象：{phenomenon}\n"
        f"判断：{judgement}\n"
        f"动作：{action}\n"
        f"结果：{result}\n"
    )
    old = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    if old and not old.endswith("\n"):
        old += "\n"
    if old and not old.endswith("\n\n"):
        old += "\n"
    path.write_text(old + block, encoding="utf-8")


def check_solve_pass(solve: Path) -> tuple[bool, str]:
    cmd = [
        sys.executable,
        str(SCRIPTS_DIR / "check_solve.py"),
        str(solve),
        "--during-contest",
        "--strict-graph",
        "--strict-creds",
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        timeout=120,
    )
    tail = (proc.stdout or proc.stderr or "").strip().splitlines()
    summary = tail[-1] if tail else f"exit={proc.returncode}"
    return proc.returncode == 0, summary


# ------------------------------------------------------------------ evaluate


def evaluate_candidate(
    solve: Path,
    cfg: dict,
    *,
    platform: str = "ctfd",
    fact_id: str | None = None,
    require_check_solve: bool | None = None,
) -> dict:
    reasons: list[str] = []
    result: dict = {
        "ok": False,
        "reasons": reasons,
        "candidate": None,
        "platform": platform,
    }
    try:
        facts = factgraph.load_facts(solve)
    except Exception as exc:
        reasons.append(f"fact graph 读取失败：{exc}")
        return result

    min_conf = str(cfg.get("min_confidence", "high"))
    min_rank = CONF_ORDER.get(min_conf, CONF_ORDER["high"])
    allowed_basis = _normalise_allowed_basis(cfg.get("allowed_basis") or ["direct_exec", "external"])

    eligible = []
    for fid in sorted(facts):
        fact = facts[fid]
        if fact.get("status") != "active" or fact.get("type") != "flag":
            continue
        if fact_id and fid != fact_id:
            continue
        conf = fact.get("confidence") or {}
        level = str(conf.get("level", "low"))
        basis_raw = str(conf.get("basis", "inference"))
        basis = BASIS_ALIASES.get(basis_raw, basis_raw)
        if CONF_ORDER.get(level, -1) < min_rank:
            continue
        if basis not in allowed_basis:
            continue
        eligible.append(fact)

    if not eligible:
        if fact_id:
            reasons.append(f"候选 fact {fact_id} 不满足 active/high-confidence/basis 前置条件")
        else:
            reasons.append("没有满足 active + min_confidence + allowed_basis 的 flag fact")
        return result

    values = {str(f.get("title", "")).strip() for f in eligible}
    if len(values) != 1 and not fact_id:
        reasons.append("存在多个不同的高置信候选 flag，需用 --fact-id 指定")
        return result

    candidate_value = str(eligible[0].get("title", "")).strip()
    source_ids = [f["id"] for f in eligible if str(f.get("title", "")).strip() == candidate_value]
    conf = eligible[0].get("confidence") or {}
    basis = BASIS_ALIASES.get(str(conf.get("basis", "inference")), str(conf.get("basis", "inference")))

    if not FLAG_RE.match(candidate_value):
        reasons.append("候选 flag 未通过长度/字符集形状校验")
    brief = solve / "00-brief.md"
    brief_text = brief.read_text(encoding="utf-8", errors="replace") if brief.is_file() else ""
    fmt = parse_flag_format(brief_text)
    fmt_status, fmt_msg = check_flag_format(fmt, candidate_value)
    if fmt_status != "match":
        reasons.append(f"flag 格式闸门未通过：{fmt_msg}")

    flag_file = solve / "flag.txt"
    file_value = flag_file.read_text(encoding="utf-8", errors="replace").strip() if flag_file.is_file() else ""
    if not file_value:
        reasons.append("flag.txt 缺失或为空")
    elif file_value != candidate_value:
        reasons.append("候选 flag 与 flag.txt 不一致")

    if require_check_solve is None:
        require_check_solve = bool(cfg.get("require_check_solve_pass", True))
    if require_check_solve:
        passed, summary = check_solve_pass(solve)
        result["check_solve"] = {"passed": passed, "summary": summary}
        if not passed:
            reasons.append(f"check_solve.py 未通过：{summary}")

    result["candidate"] = {
        "value": candidate_value,
        "flag_hash": _flag_hash(candidate_value),
        "flag_source_fact_ids": source_ids,
        "confidence": str(conf.get("level", "")),
        "basis": basis,
    }
    result["ok"] = not reasons
    return result


# ------------------------------------------------------------------- submit


def _validate_mode(
    cfg: dict,
    mode_arg: str | None,
    *,
    yes: bool,
    authorized_by: str | None,
) -> tuple[str, str, list[str]]:
    reasons: list[str] = []
    mode = (mode_arg or cfg.get("mode") or "confirm").strip()
    if mode not in MODES:
        return mode, authorized_by or "", [f"mode 非法：{mode!r}"]
    auth = (authorized_by or "").strip()
    if mode == "confirm":
        if yes:
            auth = auth or "cli:--yes"
        else:
            if sys.stdin.isatty():
                try:
                    answer = input("确认提交该候选 flag？[y/N] ").strip().lower()
                except EOFError:
                    answer = ""
                if answer in ("y", "yes"):
                    auth = auth or "cli:confirm"
                else:
                    reasons.append("人工确认被拒绝")
            else:
                reasons.append("confirm 模式需要 --yes 或交互确认")
    elif mode == "unattended":
        if str(cfg.get("mode", "")).strip() != "unattended":
            reasons.append("unattended 需要在配置中显式设置 mode=unattended")
        if os.environ.get("AUTO_SUBMIT_UNATTENDED_AUTHORIZED", "").strip() != "1":
            reasons.append("unattended 需要单独授权（AUTO_SUBMIT_UNATTENDED_AUTHORIZED=1）")
        if not auth:
            reasons.append("unattended 需要 --authorized-by 记录授权来源")
    if not auth:
        auth = "dry-run" if mode == "dry_run" else ""
    return mode, auth, reasons


def _rate_allowed(state: dict, platform: str, per_minute: int, now: float) -> tuple[bool, float]:
    if per_minute <= 0:
        return True, 0.0
    stamps = [
        float(t)
        for t in state.get("rate", {}).get(platform, [])
        if now - float(t) < 60.0
    ]
    state.setdefault("rate", {})[platform] = stamps
    if len(stamps) < per_minute:
        return True, 0.0
    oldest = min(stamps)
    return False, max(0.0, 60.0 - (now - oldest))


def _record_rate(state: dict, platform: str, now: float) -> None:
    stamps = state.setdefault("rate", {}).setdefault(platform, [])
    stamps.append(now)
    state["rate"][platform] = [t for t in stamps if now - float(t) < 60.0]


def submit(
    solve: Path,
    *,
    challenge_id: str,
    platform: str = "ctfd",
    cfg: dict | None = None,
    mode_arg: str | None = None,
    yes: bool = False,
    authorized_by: str | None = None,
    fact_id: str | None = None,
    now: float | None = None,
) -> dict:
    cfg = _cfg_auto() if cfg is None else cfg
    audit = bool(cfg.get("audit", True))
    platform = (platform or "ctfd").strip().lower()
    challenge_id = str(challenge_id or "").strip()
    now_ts = time.time() if now is None else float(now)

    def reject(reason: str, code: int = 2) -> dict:
        _emit(
            solve,
            "submit_rejected",
            {
                "challenge_id": challenge_id,
                "platform": platform,
                "mode": mode_arg or cfg.get("mode", "confirm"),
                "reason": reason,
                "ts": now_iso(),
            },
            status="error",
            audit=audit,
        )
        return {"ok": False, "result": "rejected_policy", "reason": reason, "exit_code": code}

    if not cfg.get("enabled", False):
        return reject("auto_submit.enabled=false（默认关闭）")
    whitelist = {str(p).strip().lower() for p in (cfg.get("platform_whitelist") or [])}
    if platform not in whitelist:
        return reject(f"平台 {platform!r} 不在 platform_whitelist 中")
    if not challenge_id:
        return reject("缺少 challenge_id")

    mode, auth, mode_reasons = _validate_mode(
        cfg, mode_arg, yes=yes, authorized_by=authorized_by
    )
    if mode_reasons:
        return reject("; ".join(mode_reasons))

    ev = evaluate_candidate(solve, cfg, platform=platform, fact_id=fact_id)
    if not ev["ok"]:
        return reject("; ".join(ev["reasons"]))
    cand = ev["candidate"]
    flag = cand["value"]
    flag_hash = cand["flag_hash"]
    key = f"{challenge_id}:{flag_hash}"

    _emit(
        solve,
        "submit_candidate",
        {
            "challenge_id": challenge_id,
            "flag_hash": flag_hash,
            "flag_source_fact_ids": cand["flag_source_fact_ids"],
            "confidence": cand["confidence"],
            "basis": cand["basis"],
            "mode": mode,
            "platform": platform,
            "ts": now_iso(),
        },
        audit=audit,
    )

    try:
        state = load_state(solve)
    except AutoSubmitError as exc:
        return reject(str(exc))
    existing = state["submissions"].get(key)
    base_payload = {
        "challenge_id": challenge_id,
        "flag_hash": flag_hash,
        "flag_source_fact_ids": cand["flag_source_fact_ids"],
        "confidence": cand["confidence"],
        "mode": mode,
        "platform": platform,
        "authorized_by": auth,
        "ts": now_iso(),
    }

    if existing:
        cached_result = existing.get("result")
        if cached_result in TERMINAL_RESULTS:
            payload = dict(base_payload, result=cached_result,
                           response_summary=existing.get("response_summary", ""),
                           idempotent_replay=True)
            _emit(solve, "submit_result", payload, audit=audit)
            solved = cached_result in ("accepted", "duplicate")
            return {
                "ok": solved,
                "result": cached_result,
                "idempotent_replay": True,
                "record": existing,
                "exit_code": 0 if solved else 1,
            }
        if cached_result in RETRYABLE_RESULTS:
            attempts = int(existing.get("attempts", 0))
            max_retries = int(cfg.get("max_retries", 1))
            if attempts >= 1 + max_retries:
                return {
                    "ok": False,
                    "result": cached_result,
                    "reason": "max_retries exhausted",
                    "record": existing,
                    "exit_code": 1,
                }
            next_retry = float(existing.get("next_retry_at") or 0.0)
            if now_ts < next_retry:
                return {
                    "ok": False,
                    "result": cached_result,
                    "reason": f"retry backoff until {next_retry:.0f}",
                    "record": existing,
                    "exit_code": 1,
                }

    # Per-challenge distinct-submission cap (idempotent replay handled above).
    distinct = [
        rec for k, rec in state["submissions"].items()
        if rec.get("challenge_id") == challenge_id and k != key
        and rec.get("result") != "dry_run"
    ]
    max_attempts = int(cfg.get("max_attempts_per_challenge", 1))
    if max_attempts >= 0 and len(distinct) >= max_attempts:
        return reject(f"单题提交次数已达上限（{max_attempts}）")

    record = dict(existing) if existing else {
        "challenge_id": challenge_id,
        "flag_hash": flag_hash,
        "flag_source_fact_ids": cand["flag_source_fact_ids"],
        "confidence": cand["confidence"],
        "attempts": 0,
        "created_at": now_iso(),
    }
    record.update({
        "mode": mode,
        "platform": platform,
        "authorized_by": auth,
        "ts": now_iso(),
        "flag_source_fact_ids": cand["flag_source_fact_ids"],
        "confidence": cand["confidence"],
    })

    if mode == "dry_run":
        record["result"] = "dry_run"
        record["response_summary"] = "dry_run: recorded only, no request sent"
        state["submissions"][key] = record
        save_state(solve, state)
        payload = dict(base_payload, result="dry_run",
                       response_summary=record["response_summary"], dry_run=True)
        _emit(solve, "submit_requested", dict(payload, dry_run=True), audit=audit)
        _emit(solve, "submit_result", payload, audit=audit)
        append_journal(
            solve,
            phenomenon=f"auto_submit dry_run（challenge_id={challenge_id}, platform={platform}）",
            judgement=f"候选 flag fact={','.join(cand['flag_source_fact_ids'])} 通过前置校验",
            action="按 dry_run 策略仅记录，不调用平台提交接口",
            result=f"dry_run flag_hash={flag_hash}",
        )
        return {"ok": True, "result": "dry_run", "record": record, "exit_code": 0}

    per_minute = int((cfg.get("rate_limit") or {}).get("per_minute", 6))
    allowed, wait = _rate_allowed(state, platform, per_minute, now_ts)
    if not allowed:
        record["attempts"] = int(record.get("attempts", 0))
        record["result"] = "rate_limited"
        record["response_summary"] = f"local rate limit: retry after {wait:.0f}s"
        record["next_retry_at"] = now_ts + wait
        state["submissions"][key] = record
        save_state(solve, state)
        payload = dict(base_payload, result="rate_limited",
                       response_summary=record["response_summary"])
        _emit(solve, "submit_result", payload, status="error", audit=audit)
        return {"ok": False, "result": "rate_limited", "record": record, "exit_code": 1}

    try:
        adapter_cls = get_adapter(platform)
        adapter = adapter_cls()
    except (AdapterError, AutoSubmitError) as exc:
        return reject(str(exc), code=1)

    _emit(
        solve,
        "submit_requested",
        dict(base_payload, attempts=int(record.get("attempts", 0)) + 1),
        audit=audit,
    )
    _record_rate(state, platform, now_ts)
    resp = adapter.submit_flag(challenge_id, flag)
    result = str(resp.get("result", "error"))
    if result not in ("accepted", "rejected", "duplicate", "rate_limited", "error"):
        result = "error"
    response_summary = str(resp.get("response_summary", ""))
    record["attempts"] = int(record.get("attempts", 0)) + 1
    record["result"] = result
    record["response_summary"] = response_summary
    record["next_retry_at"] = None
    if result in RETRYABLE_RESULTS:
        cooldown = float(cfg.get("cooldown_seconds", 60))
        retry_after = resp.get("retry_after")
        delay = max(
            float(retry_after) if retry_after is not None else 0.0,
            cooldown * (2 ** max(0, record["attempts"] - 1)),
        )
        record["next_retry_at"] = now_ts + delay
        record["retry_after"] = retry_after
    state["submissions"][key] = record
    save_state(solve, state)

    payload = dict(base_payload, result=result, response_summary=response_summary,
                   attempts=record["attempts"])
    _emit(solve, "submit_result", payload,
          status="ok" if result in ("accepted", "duplicate", "rejected") else "error",
          audit=audit)

    if result in TERMINAL_RESULTS:
        add_submission_fact(
            solve,
            platform=platform,
            challenge_id=challenge_id,
            flag_hash=flag_hash,
            result=result,
            response_summary=response_summary,
            mode=mode,
            authorized_by=auth,
            source_ids=cand["flag_source_fact_ids"],
        )
        append_journal(
            solve,
            phenomenon=f"auto_submit 提交返回 {result}（challenge_id={challenge_id}, platform={platform}）",
            judgement=f"候选 flag fact={','.join(cand['flag_source_fact_ids'])} 经确定性校验后提交",
            action=f"mode={mode} authorized_by={auth} flag_hash={flag_hash}",
            result=f"result={result} summary={response_summary}",
        )

    solved = result in ("accepted", "duplicate")
    return {
        "ok": solved,
        "result": result,
        "record": record,
        "exit_code": 0 if solved else 1,
    }


def add_submission_fact(
    solve: Path,
    *,
    platform: str,
    challenge_id: str,
    flag_hash: str,
    result: str,
    response_summary: str,
    mode: str,
    authorized_by: str,
    source_ids: list[str],
) -> dict | None:
    summary = (
        f"platform={platform} challenge_id={challenge_id} result={result} "
        f"flag_hash={flag_hash} mode={mode} authorized_by={authorized_by} "
        f"response_summary={response_summary}"
    )
    try:
        return factgraph.add_fact(
            solve,
            "submission_result",
            f"submit:{platform}:{challenge_id} -> {result}",
            summary,
            parents=source_ids,
            tags=[f"platform:{platform}", f"result:{result}", f"challenge:{challenge_id}"],
            confidence="high",
            basis="external",
            by="auto_submit",
        )
    except factgraph.FactError:
        return None


# ------------------------------------------------------------------ commands


def cmd_evaluate(args) -> int:
    solve = resolve_solve(args.solve)
    if not solve.is_dir():
        print(f"[FAIL] 目录不存在：{solve}", file=sys.stderr)
        return 1
    cfg = _cfg_auto()
    ev = evaluate_candidate(
        solve,
        cfg,
        platform=args.platform,
        fact_id=args.fact_id,
        require_check_solve=args.require_check_solve if args.require_check_solve is not None else None,
    )
    printable = dict(ev)
    if isinstance(printable.get("candidate"), dict):
        printable["candidate"] = {
            k: v for k, v in printable["candidate"].items() if k != "value"
        }
    if args.json:
        print(json.dumps(printable, ensure_ascii=False, indent=2))
    else:
        if ev["ok"]:
            c = ev["candidate"]
            print(f"[ OK ] candidate flag_hash={c['flag_hash']} "
                  f"facts={','.join(c['flag_source_fact_ids'])} "
                  f"confidence={c['confidence']} basis={c['basis']}")
        else:
            for reason in ev["reasons"]:
                print(f"[FAIL] {reason}")
    return 0 if ev["ok"] else 1


def cmd_submit(args) -> int:
    solve = resolve_solve(args.solve)
    if not solve.is_dir():
        print(f"[FAIL] 目录不存在：{solve}", file=sys.stderr)
        return 1
    challenge_id = resolve_challenge_id(args.challenge_id, solve)
    res = submit(
        solve,
        challenge_id=challenge_id,
        platform=args.platform,
        mode_arg=args.mode,
        yes=args.yes,
        authorized_by=args.authorized_by,
        fact_id=args.fact_id,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif res.get("ok"):
        print(f"[ OK ] result={res.get('result')} challenge_id={challenge_id}")
    else:
        print(f"[FAIL] result={res.get('result')} reason={res.get('reason', '')}")
    return int(res.get("exit_code", 1 if not res.get("ok") else 0))


def cmd_status(args) -> int:
    solve = resolve_solve(args.solve)
    if not solve.is_dir():
        print(f"[FAIL] 目录不存在：{solve}", file=sys.stderr)
        return 1
    try:
        state = load_state(solve)
    except AutoSubmitError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 0
    subs = state.get("submissions") or {}
    if not subs:
        print("（无提交记录）")
        return 0
    for key, rec in sorted(subs.items()):
        print(
            f"{rec.get('ts', '')}\t{rec.get('platform', '')}\t"
            f"{rec.get('challenge_id', '')}\t{rec.get('result', '')}\t"
            f"attempts={rec.get('attempts', 0)}\t{rec.get('response_summary', '')}"
        )
    return 0


def cmd_audit(args) -> int:
    solve = resolve_solve(args.solve)
    if not solve.is_dir():
        print(f"[FAIL] 目录不存在：{solve}", file=sys.stderr)
        return 1
    evs, errors = events_mod.load_events(solve)
    rows = [e for e in evs if e.get("event", "").startswith("submit_")]
    if args.json:
        print(json.dumps({"submit_events": rows, "errors": errors}, ensure_ascii=False, indent=2))
    else:
        for e in rows:
            print(
                f"{e['ts']}\t{e['event']}\t{e['status']}\t"
                f"{json.dumps(e['payload'], ensure_ascii=False)}"
            )
        if not rows:
            print("（无提交审计事件）")
    return 1 if errors else 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="P2 deterministic auto-submit (default OFF)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("evaluate")
    p.add_argument("solve")
    p.add_argument("--challenge-id", default=None)
    p.add_argument("--platform", default="ctfd")
    p.add_argument("--fact-id", default=None)
    p.add_argument("--require-check-solve", dest="require_check_solve",
                   action="store_true", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_evaluate)

    p = sub.add_parser("submit")
    p.add_argument("solve")
    p.add_argument("--challenge-id", default=None)
    p.add_argument("--platform", default="ctfd")
    p.add_argument("--mode", choices=MODES, default=None)
    p.add_argument("--fact-id", default=None)
    p.add_argument("--yes", action="store_true")
    p.add_argument("--authorized-by", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_submit)

    p = sub.add_parser("status")
    p.add_argument("solve")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("audit")
    p.add_argument("solve")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_audit)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
