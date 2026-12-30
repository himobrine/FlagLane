#!/usr/bin/env python3
"""Snapshot / diff the challenge list of ONE contest page (competition only).

Scope is deliberately narrow: only the contest page the user pointed at (the
current competition page). This tool never fetches the network, never scans
platform dashboards / other collections / "today's challenges", and never
touches tokens or cookies. The leader reads the live page with Firefox MCP,
saves the extracted list to a JSON file under ``work/`` and calls ``sync``.

When the user says the contest page was updated (上新 / 加题 / 改题 / 再次测试 /
重新检查), re-read the same live page and call ``sync`` again: the output lists
added / changed / removed / unchanged challenges so new ones can be dispatched
to parallel lanes.

Usage:
    python3 scripts/contest_page.py sync "<contest_page_url>" --platform ctf2 \
        --data-file work/contest-page.json [--json]
    python3 scripts/contest_page.py show "<contest_page_url>" --platform ctf2 [--json]

Input JSON (``--data-file`` or stdin):
    [{"id": "...", "title": "...", "category": "web", "points": 100,
      "solved": false, "url": "..."}, ...]
also accepts {"challenges": [...]}, {"items": [...]}, {"data": {"items": [...]}}.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ctf_common import now_iso, read_json, solves_root, write_json  # noqa: E402

VERSION = 2
RESOURCE_TYPES = ("env", "attachment", "mixed", "unknown")
TRACKED_FIELDS = (
    "title",
    "category",
    "points",
    "solved",
    "url",
    "description",
    "flag_format",
    "updated_marker",
    "status",
    "resource_type",
    "needs_env",
    "has_attachment",
    "attachment_urls",
)
SECRET_KEYS = {
    "token",
    "cookie",
    "cookies",
    "authorization",
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "session",
    "session_id",
    "rtoken",
}
MAX_TEXT = 4000


class ContestPageError(ValueError):
    pass


def safe_platform(platform: str | None) -> str:
    name = str(platform or "").strip().lower() or "unknown"
    if not all(ch.isalnum() or ch in "-_." for ch in name):
        raise ContestPageError(f"非法平台名：{platform!r}")
    return name


def _page_hash(page_url: str) -> str:
    return hashlib.sha1(page_url.encode("utf-8")).hexdigest()[:12]


def snapshot_path(page_url: str, platform: str) -> Path:
    return solves_root() / "_platform" / safe_platform(platform) / f"contest-page-{_page_hash(page_url)}.json"


def _check_no_secrets(obj) -> None:
    if isinstance(obj, dict):
        for key, val in obj.items():
            if str(key).strip().lower() in SECRET_KEYS:
                raise ContestPageError(f"拒绝保存凭据字段：{key!r}")
            _check_no_secrets(val)
    elif isinstance(obj, list):
        for item in obj:
            _check_no_secrets(item)


def _extract_items(data) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("challenges", "items", "problems"):
            if isinstance(data.get(key), list):
                return data[key]
        if "data" in data:
            return _extract_items(data["data"])
    raise ContestPageError("输入 JSON 必须是题目数组，或含 challenges/items/data 数组的对象")


def _text(value, limit: int = MAX_TEXT) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    else:
        text = str(value)
    return text.strip()[:limit]


def _bool_value(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in ("1", "true", "yes", "y", "solved", "已解", "通过"):
        return True
    if s in ("0", "false", "no", "n", "unsolved", "未解", "未解出", ""):
        return False
    return s


def _points(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    s = str(value or "").strip()
    if not s:
        return None
    try:
        num = float(s)
        return int(num) if num.is_integer() else num
    except ValueError:
        return s


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in ("1", "true", "yes", "y", "env", "mixed", "attachment")


def _attachment_urls(raw: dict) -> list[str]:
    out: list[str] = []
    singular = raw.get("attachment_url") or raw.get("download_url")
    if isinstance(singular, str):
        out.append(singular)
    for key in ("attachment_urls", "attachments", "files", "download_urls"):
        val = raw.get(key)
        if not val:
            continue
        items = val if isinstance(val, list) else [val]
        for item in items:
            if isinstance(item, str):
                out.extend(part.strip() for part in item.split(",") if part.strip())
            elif isinstance(item, dict):
                link = item.get("url") or item.get("href") or item.get("link") or item.get("download_url")
                if link:
                    out.append(str(link))
                elif item.get("name"):
                    out.append(str(item["name"]))
    seen: set[str] = set()
    urls: list[str] = []
    for item in out:
        text = _text(item, 2000)
        if text and text not in seen:
            seen.add(text)
            urls.append(text)
    return urls[:50]


def _classify_resource(raw: dict, attachment_urls: list[str]) -> tuple[str, bool, bool]:
    """Infer resource type from live-page facts (env/attachment/mixed/unknown)."""
    raw_rt = _text(raw.get("resource_type")).strip().lower()
    if raw_rt not in RESOURCE_TYPES:
        raw_rt = ""
    has_att = bool(attachment_urls) or _truthy(raw.get("has_attachment")) or bool(
        raw.get("attachments") or raw.get("attachment") or raw.get("attachment_urls")
    )
    env_signal = any(
        (
            _truthy(raw.get("needs_env")),
            _truthy(raw.get("has_env")),
            _truthy(raw.get("start_target")),
            bool(raw.get("env_url") or raw.get("target_url") or raw.get("instance_url") or raw.get("access_url")),
            raw_rt in ("env", "mixed"),
        )
    )
    has_att = has_att or raw_rt in ("attachment", "mixed")
    if raw_rt == "mixed" or (has_att and env_signal):
        rt = "mixed"
    elif has_att:
        rt = "attachment"
    elif env_signal or raw_rt == "env":
        rt = "env"
    else:
        rt = "unknown"
    return rt, rt in ("env", "mixed"), rt in ("attachment", "mixed")


def normalize_challenge(raw: dict, seen_keys: set[str]) -> dict:
    if not isinstance(raw, dict):
        raise ContestPageError("题目条目必须是 object")
    _check_no_secrets(raw)
    title = _text(raw.get("title") or raw.get("name"))
    url = _text(raw.get("url") or raw.get("link") or raw.get("href") or raw.get("challenge_url"))
    cid = _text(
        raw.get("id")
        or raw.get("challenge_id")
        or raw.get("slug")
        or raw.get("key")
        or url
    )
    if not cid:
        if not title:
            raise ContestPageError("题目缺少 id/title/url，无法生成稳定标识")
        cid = "t-" + hashlib.sha1(
            f"{title}|{_text(raw.get('category'))}|{url}".encode("utf-8")
        ).hexdigest()[:16]
    if cid in seen_keys:
        raise ContestPageError(f"题目 id 重复：{cid}")
    seen_keys.add(cid)
    attachment_urls = _attachment_urls(raw)
    resource_type, needs_env, has_attachment = _classify_resource(raw, attachment_urls)
    rec = {
        "id": cid,
        "title": title,
        "category": _text(raw.get("category") or raw.get("type")),
        "points": _points(raw.get("points", raw.get("score"))),
        "solved": _bool_value(raw.get("solved", raw.get("is_solved"))),
        "url": url,
        "description": _text(raw.get("description") or raw.get("desc") or raw.get("summary")),
        "flag_format": _text(raw.get("flag_format") or raw.get("flag_hint")),
        "updated_marker": _text(
            raw.get("updated_marker")
            or raw.get("updated_at")
            or raw.get("updated")
            or raw.get("version")
        ),
        "status": _text(raw.get("status")),
        "resource_type": resource_type,
        "needs_env": needs_env,
        "has_attachment": has_attachment,
        "attachment_urls": attachment_urls,
    }
    return rec


def normalize_challenges(data) -> list[dict]:
    _check_no_secrets(data)
    items = _extract_items(data)
    seen: set[str] = set()
    out = [normalize_challenge(item, seen) for item in items]
    out.sort(key=lambda c: c["id"])
    return out


def load_snapshot(page_url: str, platform: str) -> dict | None:
    path = snapshot_path(page_url, platform)
    if not path.is_file():
        return None
    try:
        data = read_json(path)
    except Exception as exc:
        raise ContestPageError(f"无法读取旧快照 {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("challenges"), list):
        raise ContestPageError(f"旧快照格式损坏：{path}")
    return data


def _clean_page_url(page_url: str) -> str:
    url = str(page_url or "").strip()
    if not url:
        raise ContestPageError("必须提供比赛页面 URL")
    if "://" not in url:
        raise ContestPageError(f"比赛页面 URL 不合法：{url!r}")
    return url


def diff_challenges(old: list[dict] | None, new: list[dict]) -> dict:
    old_list = old or []
    old_map = {c["id"]: c for c in old_list}
    new_map = {c["id"]: c for c in new}
    added = [new_map[cid] for cid in sorted(new_map) if cid not in old_map]
    removed = [old_map[cid] for cid in sorted(old_map) if cid not in new_map]
    changed = []
    unchanged = []
    for cid in sorted(old_map):
        if cid not in new_map:
            continue
        prev, cur = old_map[cid], new_map[cid]
        fields = {}
        for field in TRACKED_FIELDS:
            if prev.get(field) != cur.get(field):
                fields[field] = {"before": prev.get(field), "after": cur.get(field)}
        if fields:
            changed.append({"id": cid, "title": cur.get("title") or prev.get("title") or "", "fields": fields})
        else:
            unchanged.append(cid)
    unchanged_solved = [
        cid for cid in unchanged if bool((new_map.get(cid) or {}).get("solved"))
    ]
    return {
        "added": added,
        "changed": changed,
        "removed": removed,
        "unchanged": unchanged,
        "unchanged_solved": unchanged_solved,
    }


def sync_page(page_url: str, platform: str, challenges: list[dict], *, write: bool = True) -> dict:
    page_url = _clean_page_url(page_url)
    platform = safe_platform(platform)
    old_snap = load_snapshot(page_url, platform)
    old = old_snap.get("challenges") if old_snap else None
    diff = diff_challenges(old, challenges)
    first_run = old_snap is None
    path = snapshot_path(page_url, platform)
    if write:
        snap = {
            "version": VERSION,
            "platform": platform,
            "page_url": page_url,
            "fetched_at": now_iso(),
            "total": len(challenges),
            "challenges": challenges,
        }
        write_json(path, snap)
    new_map = {c["id"]: c for c in challenges}
    resource_counts = {rt: 0 for rt in RESOURCE_TYPES}
    for c in challenges:
        rt = c.get("resource_type") or "unknown"
        resource_counts[rt] = resource_counts.get(rt, 0) + 1
    plan = {rt: [] for rt in RESOURCE_TYPES}
    for cid in [c["id"] for c in diff["added"]] + [c["id"] for c in diff["changed"]]:
        rec = new_map.get(cid) or {}
        plan.setdefault(rec.get("resource_type") or "unknown", []).append(cid)
    result = {
        "snapshot_path": str(path),
        "snapshot_updated": bool(write),
        "page_url": page_url,
        "platform": platform,
        "first_run": first_run,
        "total": len(challenges),
        "previous_total": len(old) if old is not None else 0,
        "added": diff["added"],
        "changed": diff["changed"],
        "removed": diff["removed"],
        "unchanged": diff["unchanged"],
        "unchanged_solved": diff["unchanged_solved"],
        "resource_counts": resource_counts,
        "dispatch_plan": plan,
    }
    return result


def _print_human(res: dict) -> None:
    print(f"[OK] 比赛页面快照：{res['snapshot_path']}")
    print(f"比赛页：{res['page_url']}")
    print(
        f"题目：{res['total']}（上次 {res['previous_total']}）"
        f" 新增 {len(res['added'])} / 变更 {len(res['changed'])} / 移除 {len(res['removed'])}"
        f" / 未变 {len(res['unchanged'])}（其中已解 {len(res['unchanged_solved'])}）"
    )
    counts = res.get("resource_counts") or {}
    print(
        "分类：env {env} / attachment {att} / mixed {mix} / unknown {unk}".format(
            env=counts.get("env", 0),
            att=counts.get("attachment", 0),
            mix=counts.get("mixed", 0),
            unk=counts.get("unknown", 0),
        )
    )
    plan = res.get("dispatch_plan") or {}
    print(
        "派发计划：纯附件立即并行 {att}；env 按槽位开启 {env}；"
        "mixed 先做附件体检再开环境 {mix}；unknown 待确认 {unk}".format(
            att=plan.get("attachment") or [],
            env=plan.get("env") or [],
            mix=plan.get("mixed") or [],
            unk=plan.get("unknown") or [],
        )
    )
    if res["first_run"]:
        print("首次检查：已记录全部题目，无旧快照可比。")
    for c in res["added"]:
        print(
            f"  [NEW] {c['id']} | {c['title'] or '-'} | {c['category'] or '-'} | "
            f"resource={c.get('resource_type') or 'unknown'} | "
            f"att={len(c.get('attachment_urls') or [])} | points={c['points']} | solved={c['solved']}"
        )
    for c in res["changed"]:
        detail = ", ".join(
            f"{k}: {v['before']!r} -> {v['after']!r}" for k, v in c["fields"].items()
        )
        print(f"  [CHANGE] {c['id']} | {c['title'] or '-'} | {detail}")
    for c in res["removed"]:
        print(f"  [REMOVED] {c['id']} | {c['title'] or '-'}")
    if not res["first_run"] and not (res["added"] or res["changed"] or res["removed"]):
        print("无更新。")


def _read_input(data_file: str | None) -> object:
    if data_file:
        path = Path(data_file).expanduser()
        if not path.is_file():
            raise ContestPageError(f"数据文件不存在：{path}")
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ContestPageError(f"数据文件不是合法 JSON：{path}: {exc}") from exc
    raw = sys.stdin.read()
    if not raw.strip():
        raise ContestPageError("缺少输入：使用 --data-file 或 stdin 提供题目数组")
    try:
        return json.loads(raw)
    except Exception as exc:
        raise ContestPageError(f"stdin 不是合法 JSON：{exc}") from exc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="contest page challenge snapshot / diff")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("sync", help="record live contest page list and print diff")
    p.add_argument("page_url")
    p.add_argument("--platform", default="unknown", help="free-form platform name")
    p.add_argument("--data-file", default="", help="JSON file under work/ extracted via Firefox MCP")
    p.add_argument("--json", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="compute diff without writing snapshot")

    p = sub.add_parser("show", help="print the stored snapshot for a contest page")
    p.add_argument("page_url")
    p.add_argument("--platform", default="unknown")
    p.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "show":
            url = _clean_page_url(args.page_url)
            platform = safe_platform(args.platform)
            snap = load_snapshot(url, platform)
            if snap is None:
                print(f"[WARN] 没有快照：{snapshot_path(url, platform)}", file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps(snap, ensure_ascii=False, indent=2))
            else:
                print(f"比赛页：{snap.get('page_url')}")
                print(f"抓取时间：{snap.get('fetched_at')}  题目：{snap.get('total', len(snap.get('challenges', [])))}")
                for c in snap.get("challenges", []):
                    print(
                        f"  {c.get('id')} | {c.get('title') or '-'} | {c.get('category') or '-'} | "
                        f"resource={c.get('resource_type') or 'unknown'} | "
                        f"att={len(c.get('attachment_urls') or [])} | "
                        f"points={c.get('points')} | solved={c.get('solved')}"
                    )
            return 0
        data = _read_input(args.data_file or None)
        challenges = normalize_challenges(data)
        res = sync_page(args.page_url, args.platform, challenges, write=not args.dry_run)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            _print_human(res)
        return 0
    except ContestPageError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
