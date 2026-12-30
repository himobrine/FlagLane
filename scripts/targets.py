#!/usr/bin/env python3
"""Platform-neutral target/environment lifecycle records (state/targets.json).

Works for any platform, including custom competition sites:
    platform      free-form string, default "unknown" (never a whitelist)
    source        agent_started | user_provided | existing
    status        starting | running | destroying | destroyed | failed |
                  expired | manual_cleanup_required
    cleanup       how to destroy + how to verify (browser UI/request, shell, manual)

Only agent_started targets are auto-destroyed. No token/cookie is ever accepted
or stored: the CLI only exposes explicit non-secret fields.

Usage:
    python3 scripts/targets.py add <solve> --platform ctf2 --url https://... \
        --target-id <id> --cleanup-kind browser_fetch \
        --cleanup-method DELETE --cleanup-endpoint /api/v1/targets/<id>/ \
        --cleanup-verify list_response
    python3 scripts/targets.py list <solve> [--json]
    python3 scripts/targets.py pending <solve> [--json]
    python3 scripts/targets.py mark-destroyed <solve> --target <id> --verified [--note "..."]
    python3 scripts/targets.py mark-status <solve> --target <id> --status manual_cleanup_required
    python3 scripts/targets.py platform-info [--platform <name>] [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import events as events_mod  # noqa: E402
from ctf_common import now_iso, read_json, resolve_solve, write_json  # noqa: E402
from platforms.env import get_env_adapter, platform_info  # noqa: E402

VERSION = 1
SOURCES = ("agent_started", "user_provided", "existing")
STATUSES = (
    "starting",
    "running",
    "destroying",
    "destroyed",
    "failed",
    "expired",
    "manual_cleanup_required",
)
ACTIVE_STATUSES = ("starting", "running", "destroying", "failed", "manual_cleanup_required")
CLEANUP_KINDS = ("browser_ui", "browser_fetch", "shell", "manual", "none")
VERIFY_KINDS = ("page_state", "url_probe", "list_response", "process_check", "manual")


class TargetsError(ValueError):
    pass


def targets_path(solve: Path) -> Path:
    return Path(solve) / "state" / "targets.json"


def empty_store() -> dict:
    return {"version": VERSION, "targets": []}


def load_targets(solve: Path) -> dict:
    path = targets_path(solve)
    if not path.is_file():
        return empty_store()
    try:
        data = read_json(path)
    except Exception as exc:
        raise TargetsError(f"无法读取 {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise TargetsError("targets.json 顶层必须是 object")
    targets = data.get("targets")
    if targets is None:
        data["targets"] = []
    elif not isinstance(targets, list):
        raise TargetsError("targets.json 的 targets 必须是数组")
    data.setdefault("version", VERSION)
    return data


def save_targets(solve: Path, data: dict) -> None:
    write_json(targets_path(solve), data)


def validate_record(rec: dict) -> list[str]:
    errors: list[str] = []
    if not isinstance(rec, dict):
        return ["target record must be an object"]
    if not isinstance(rec.get("local_id"), str) or not rec["local_id"]:
        errors.append("missing local_id")
    if not isinstance(rec.get("platform"), str) or not rec["platform"].strip():
        errors.append("platform must be a non-empty string (use 'unknown' if unknown)")
    if rec.get("source") not in SOURCES:
        errors.append(f"source must be one of {'/'.join(SOURCES)}")
    if rec.get("status") not in STATUSES:
        errors.append(f"status must be one of {'/'.join(STATUSES)}")
    cleanup = rec.get("cleanup")
    if not isinstance(cleanup, dict):
        errors.append("cleanup must be an object")
    else:
        if cleanup.get("kind") not in CLEANUP_KINDS:
            errors.append(f"cleanup.kind must be one of {'/'.join(CLEANUP_KINDS)}")
        if cleanup.get("verify") not in VERIFY_KINDS:
            errors.append(f"cleanup.verify must be one of {'/'.join(VERIFY_KINDS)}")
    for secret_key in ("token", "cookie", "cookies", "authorization", "password", "secret"):
        if secret_key in rec:
            errors.append(f"refusing to store credential field: {secret_key}")
    return errors


def is_pending(rec: dict) -> bool:
    """An agent-started target is pending until verified destroyed/expired."""
    if rec.get("source") != "agent_started":
        return False
    status = rec.get("status")
    if status in ACTIVE_STATUSES:
        return True
    if status == "destroyed":
        cleanup = rec.get("cleanup") or {}
        return not bool(cleanup.get("verified"))
    return False


def pending_targets(solve: Path) -> list[dict]:
    data = load_targets(solve)
    return [t for t in data.get("targets", []) if isinstance(t, dict) and is_pending(t)]


def _find_record(data: dict, selector: str) -> dict:
    selector = (selector or "").strip()
    if not selector:
        raise TargetsError("必须指定 --target")
    matches = [
        t for t in data.get("targets", [])
        if isinstance(t, dict)
        and selector in (t.get("local_id"), t.get("target_id"), t.get("id"))
    ]
    if not matches:
        raise TargetsError(f"找不到靶机记录：{selector}")
    if len(matches) > 1:
        by_local = [t for t in matches if t.get("local_id") == selector]
        if len(by_local) == 1:
            return by_local[0]
        raise TargetsError(f"靶机标识不唯一：{selector}")
    return matches[0]


def _next_local_id(data: dict) -> str:
    used = {t.get("local_id") for t in data.get("targets", []) if isinstance(t, dict)}
    n = 1
    while f"tgt-{n}" in used:
        n += 1
    return f"tgt-{n}"


def _emit(solve: Path, event: str, payload: dict, status: str = "ok") -> None:
    try:
        events_mod.emit_event(Path(solve), event, actor="leader", payload=payload, status=status)
    except Exception:
        pass


def add_target(
    solve: Path,
    *,
    platform: str = "unknown",
    url: str = "",
    target_id: str = "",
    challenge_id: str = "",
    challenge_url: str = "",
    challenge_name: str = "",
    source: str = "agent_started",
    expires_at: str = "",
    cleanup_kind: str | None = None,
    cleanup_page_url: str = "",
    cleanup_control_text: str = "",
    cleanup_method: str = "",
    cleanup_endpoint: str = "",
    cleanup_command: str = "",
    cleanup_verify: str = "",
    notes: str = "",
    status: str = "running",
) -> dict:
    solve = Path(solve)
    adapter = get_env_adapter(platform)
    if source not in SOURCES:
        raise TargetsError(f"source 必须是 {'/'.join(SOURCES)}")
    if status not in STATUSES:
        raise TargetsError(f"status 必须是 {'/'.join(STATUSES)}")
    kind = cleanup_kind or ("browser_ui" if source == "agent_started" and adapter.auth_mode == "browser_mcp" else "none" if source != "agent_started" else "manual")
    if kind not in CLEANUP_KINDS:
        raise TargetsError(f"cleanup kind 必须是 {'/'.join(CLEANUP_KINDS)}")
    verify = cleanup_verify or ("page_state" if kind == "browser_ui" else "manual")
    if verify not in VERIFY_KINDS:
        raise TargetsError(f"cleanup verify 必须是 {'/'.join(VERIFY_KINDS)}")
    data = load_targets(solve)
    rec = {
        "local_id": _next_local_id(data),
        "platform": (platform or "unknown").strip() or "unknown",
        "adapter": adapter.name,
        "target_id": target_id.strip(),
        "challenge_id": challenge_id.strip(),
        "challenge_name": challenge_name.strip(),
        "challenge_url": challenge_url.strip(),
        "url": url.strip(),
        "source": source,
        "status": status,
        "started_at": now_iso(),
        "expires_at": expires_at.strip(),
        "destroyed_at": "",
        "cleanup": {
            "kind": kind,
            "page_url": cleanup_page_url.strip() or challenge_url.strip(),
            "control_text": cleanup_control_text.strip(),
            "method": cleanup_method.strip(),
            "endpoint": cleanup_endpoint.strip(),
            "command": cleanup_command.strip(),
            "verify": verify,
            "verified": False,
            "note": "",
        },
        "notes": notes.strip(),
    }
    errs = validate_record(rec)
    if errs:
        raise TargetsError("; ".join(errs))
    data["targets"].append(rec)
    save_targets(solve, data)
    _emit(solve, "target_started", {
        "local_id": rec["local_id"],
        "platform": rec["platform"],
        "source": source,
        "url": rec["url"],
        "target_id": rec["target_id"],
    })
    return rec


def mark_destroyed(solve: Path, selector: str, *, verified: bool = False, note: str = "") -> dict:
    solve = Path(solve)
    data = load_targets(solve)
    rec = _find_record(data, selector)
    cleanup = rec.setdefault("cleanup", {})
    cleanup["verified"] = bool(verified)
    cleanup["note"] = note.strip()
    rec["status"] = "destroyed"
    rec["destroyed_at"] = now_iso()
    save_targets(solve, data)
    _emit(solve, "target_destroyed", {
        "local_id": rec.get("local_id"),
        "platform": rec.get("platform"),
        "target_id": rec.get("target_id"),
        "verified": bool(verified),
    })
    return rec


def mark_status(solve: Path, selector: str, status: str, note: str = "") -> dict:
    if status not in STATUSES or status in ("destroyed",):
        raise TargetsError(f"mark-status 不支持：{status}")
    solve = Path(solve)
    data = load_targets(solve)
    rec = _find_record(data, selector)
    rec["status"] = status
    if note:
        rec.setdefault("cleanup", {})["note"] = note.strip()
    save_targets(solve, data)
    _emit(solve, "target_status", {
        "local_id": rec.get("local_id"),
        "platform": rec.get("platform"),
        "target_id": rec.get("target_id"),
        "status": status,
        "note": note.strip(),
    }, status="error" if status in ("failed", "manual_cleanup_required") else "ok")
    return rec


def validate_solve_targets(solve: Path, solved: bool = False) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for check_solve."""
    errors: list[str] = []
    warnings: list[str] = []
    path = targets_path(solve)
    if not path.is_file():
        return errors, warnings
    try:
        data = load_targets(solve)
    except TargetsError as exc:
        return [f"targets: {exc}"], warnings
    if data.get("version") != VERSION:
        errors.append(f"targets: version 应为 {VERSION}（当前 {data.get('version')!r}）")
    seen_local: set[str] = set()
    for i, rec in enumerate(data.get("targets", [])):
        errs = validate_record(rec)
        if not errs:
            lid = rec["local_id"]
            if lid in seen_local:
                errs.append(f"duplicate local_id: {lid}")
            seen_local.add(lid)
        for e in errs:
            errors.append(f"targets[{i}]: {e}")
    pending = [t for t in data.get("targets", []) if isinstance(t, dict) and is_pending(t)]
    for t in pending:
        label = t.get("local_id", "?")
        detail = t.get("url") or t.get("target_id") or t.get("platform") or "unknown"
        if solved:
            errors.append(
                f"targets: 仍在运行/未验证销毁的 agent_started 靶机 {label} ({detail})，"
                "先销毁并 mark-destroyed --verified"
            )
        else:
            warnings.append(f"targets: 活跃 agent_started 靶机 {label} ({detail})，完成前需销毁")
    return errors, warnings


def render_line(rec: dict) -> str:
    return (
        f"{rec.get('local_id', '?')} [{rec.get('platform', '?')}] "
        f"status={rec.get('status', '?')} source={rec.get('source', '?')} "
        f"url={rec.get('url') or '-'} target_id={rec.get('target_id') or '-'}"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="platform-neutral target lifecycle records")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("add")
    p.add_argument("solve")
    p.add_argument("--platform", default="unknown", help="free-form platform name; custom/unknown allowed")
    p.add_argument("--url", default="")
    p.add_argument("--target-id", default="")
    p.add_argument("--challenge-id", default="")
    p.add_argument("--challenge-url", default="")
    p.add_argument("--challenge-name", default="")
    p.add_argument("--source", default="agent_started", choices=SOURCES)
    p.add_argument("--status", default="running", choices=STATUSES)
    p.add_argument("--expires-at", default="")
    p.add_argument("--cleanup-kind", default=None, choices=CLEANUP_KINDS)
    p.add_argument("--cleanup-page-url", default="")
    p.add_argument("--cleanup-control-text", default="")
    p.add_argument("--cleanup-method", default="")
    p.add_argument("--cleanup-endpoint", default="")
    p.add_argument("--cleanup-command", default="")
    p.add_argument("--cleanup-verify", default="", choices=("",) + VERIFY_KINDS)
    p.add_argument("--notes", default="")

    p = sub.add_parser("list")
    p.add_argument("solve")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("pending")
    p.add_argument("solve")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("mark-destroyed")
    p.add_argument("solve")
    p.add_argument("--target", required=True, help="local_id 或平台 target_id")
    p.add_argument("--verified", action="store_true", help="已通过页面/列表/URL 验证确实销毁")
    p.add_argument("--note", default="")

    p = sub.add_parser("mark-status")
    p.add_argument("solve")
    p.add_argument("--target", required=True)
    p.add_argument("--status", required=True, choices=[s for s in STATUSES if s != "destroyed"])
    p.add_argument("--note", default="")

    p = sub.add_parser("platform-info")
    p.add_argument("--platform", default="")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("validate")
    p.add_argument("solve")
    p.add_argument("--solved", action="store_true")

    args = ap.parse_args(argv)

    if args.cmd == "platform-info":
        info = platform_info(args.platform or None)
        if args.json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            if "adapters" in info:
                for a in info["adapters"]:
                    print(f"{a['name']}: auth={a['auth_mode']} auto_destroy={a['auto_destroy']} — {a['display_name']}")
                print(info["note"])
            else:
                print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0

    solve = resolve_solve(args.solve)
    if not solve.is_dir():
        print(f"[FAIL] 目录不存在：{solve}", file=sys.stderr)
        return 1
    try:
        if args.cmd == "add":
            rec = add_target(
                solve,
                platform=args.platform,
                url=args.url,
                target_id=args.target_id,
                challenge_id=args.challenge_id,
                challenge_url=args.challenge_url,
                challenge_name=args.challenge_name,
                source=args.source,
                expires_at=args.expires_at,
                cleanup_kind=args.cleanup_kind,
                cleanup_page_url=args.cleanup_page_url,
                cleanup_control_text=args.cleanup_control_text,
                cleanup_method=args.cleanup_method,
                cleanup_endpoint=args.cleanup_endpoint,
                cleanup_command=args.cleanup_command,
                cleanup_verify=args.cleanup_verify,
                notes=args.notes,
                status=args.status,
            )
            print(json.dumps(rec, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "list":
            data = load_targets(solve)
            if args.json:
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                for rec in data.get("targets", []):
                    print(render_line(rec))
            return 0
        if args.cmd == "pending":
            pending = pending_targets(solve)
            if args.json:
                print(json.dumps({"count": len(pending), "targets": pending}, ensure_ascii=False, indent=2))
            else:
                for rec in pending:
                    print(render_line(rec))
                print(f"pending={len(pending)}")
            return 1 if pending else 0
        if args.cmd == "mark-destroyed":
            rec = mark_destroyed(solve, args.target, verified=args.verified, note=args.note)
            print(json.dumps(rec, ensure_ascii=False, indent=2))
            return 0 if args.verified else 2
        if args.cmd == "mark-status":
            rec = mark_status(solve, args.target, args.status, note=args.note)
            print(json.dumps(rec, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "validate":
            errs, warns = validate_solve_targets(solve, solved=args.solved)
            for w in warns:
                print(f"[WARN] {w}")
            for e in errs:
                print(f"[FAIL] {e}")
            print(f"\n结果：{len(errs)} 失败 / {len(warns)} 警告")
            return 1 if errs else 0
    except TargetsError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
