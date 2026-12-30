#!/usr/bin/env python3
"""NSSCTF browser-MCP driven login check, daily detection and flag submission.

No token / API login: Firefox MCP (official Playwright MCP) is the only auth
path. The agent checks login state in the shared Firefox window and records it
with `login-check`; operations refuse to run until login is confirmed.

Human-controlled flag submission:
    submit_mode.json holds {mode: mcp|manual|off}, re-read on every command.
    `submit-flag` receives submission info from scripts/stdin/--solve, records
    it, and:
      - off:    record only
      - manual: print a manual submission card
      - mcp:    create ONE task (submit_task.json) for the agent to try once via
                Firefox MCP; `submit-result` records the outcome. Any failure
                prints a manual submission card and is never auto-retried.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import events as events_mod  # noqa: E402
import factgraph  # noqa: E402
from ctf_common import (  # noqa: E402
    check_flag_format,
    parse_flag_format,
    resolve_solve,
)

PLATFORM_DIRNAME = "nssctf"
SUBMIT_MODES = ("mcp", "manual", "off")
FLAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}\{[^{}\n]{1,200}\}$")
LOGIN_PROMPT = (
    "未检测到 NSSCTF 登入信息。\n"
    "请在同一 Firefox 窗口手工登录：https://www.nssctf.cn/login\n"
    "完成后告诉我，我会重新检查登录状态并继续。"
)


class NssError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def today_cn() -> str:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    except Exception:
        return (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()


def solves_dir() -> Path:
    return ROOT / "solves"


def platform_dir() -> Path:
    return solves_dir() / "_platform" / PLATFORM_DIRNAME


def manifest_path() -> Path:
    return platform_dir() / "seen.json"


def audit_path() -> Path:
    return platform_dir() / "events.jsonl"


def submit_mode_path() -> Path:
    return platform_dir() / "submit_mode.json"


# ----------------------------------------------------------------------- io


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def record_event(event: str, payload: dict, status: str = "ok") -> None:
    rec = {
        "ts": now_iso(),
        "task_id": f"platform-{PLATFORM_DIRNAME}",
        "event": event,
        "actor": "nssctf",
        "payload": payload,
        "status": status,
    }
    path = audit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def record_solve_event(solve: Path, event: str, payload: dict, status: str = "ok") -> None:
    try:
        events_mod.emit_event(solve, event, actor="nssctf", payload=payload, status=status)
    except Exception:
        pass


def append_journal(solve: Path, *, phenomenon: str, judgement: str,
                   action: str, result: str) -> None:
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


def load_manifest() -> dict:
    path = manifest_path()
    if not path.is_file():
        return {"version": 1, "known": [], "pending": [], "solves": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise NssError(f"{path} 不可读：{exc}") from exc
    if not isinstance(data, dict):
        raise NssError(f"{path} 顶层必须是 object")
    data.setdefault("version", 1)
    data.setdefault("known", [])
    data.setdefault("pending", [])
    data.setdefault("solves", {})
    return data


def save_manifest(data: dict) -> None:
    _write_json(manifest_path(), data)


# ------------------------------------------------------------- login check


def login_check(status: str) -> int:
    """Record the result of a Firefox-MCP login-state inspection."""
    import login_flow
    if status == "logged_in":
        try:
            st = login_flow.load_state(PLATFORM_DIRNAME)["state"]
            if st != "LOGIN_COMPLETE":
                if st == "AWAITING_HUMAN":
                    login_flow.human_done(PLATFORM_DIRNAME)
                    st = login_flow.load_state(PLATFORM_DIRNAME)["state"]
                if st == "HUMAN_LOGIN":
                    login_flow.resume(PLATFORM_DIRNAME)
                elif st in ("IDLE", "LOGIN_FAILED"):
                    login_flow.begin(PLATFORM_DIRNAME)
                login_flow.complete(PLATFORM_DIRNAME)
        except login_flow.LoginFlowError:
            pass
        print("已检测到 NSSCTF 登入信息。")
        record_event("platform_login_check", {
            "platform": PLATFORM_DIRNAME, "result": "logged_in", "browser": "firefox-mcp",
        })
        return 0
    # not_logged_in / unknown -> manual login, no auto form fill.
    try:
        st = login_flow.load_state(PLATFORM_DIRNAME)["state"]
        if st != "AWAITING_HUMAN":
            if st in ("IDLE", "LOGIN_FAILED", "LOGIN_COMPLETE"):
                try:
                    login_flow.begin(PLATFORM_DIRNAME)
                except login_flow.LoginFlowError:
                    pass
            try:
                login_flow.await_human(
                    PLATFORM_DIRNAME,
                    trigger=f"login_check_{status}",
                    hint="请在同一 Firefox 窗口手工登录：https://www.nssctf.cn/login",
                )
            except login_flow.LoginFlowError:
                pass
    except login_flow.LoginFlowError:
        pass
    print(LOGIN_PROMPT)
    record_event("platform_login_check", {
        "platform": PLATFORM_DIRNAME, "result": status, "browser": "firefox-mcp",
    }, status="error")
    return 3


def require_logged_in() -> bool:
    import login_flow
    try:
        st = login_flow.load_state(PLATFORM_DIRNAME)["state"]
    except login_flow.LoginFlowError as exc:
        print(f"[FAIL] {exc}")
        return False
    if st == "LOGIN_COMPLETE":
        return True
    if st == "AWAITING_HUMAN":
        print(LOGIN_PROMPT)
        return False
    print(
        "尚未确认 NSSCTF 登录状态。请先用 Firefox MCP 检查 https://www.nssctf.cn/ 登录态，"
        "然后运行：\n"
        "  python3 scripts/nssctf.py login-check --status logged_in\n"
        "  python3 scripts/nssctf.py login-check --status not_logged_in"
    )
    return False


# ---------------------------------------------------------- daily detection


def normalize_item(item: dict) -> dict:
    raw_tags = item.get("tag") or item.get("tags") or []
    tags: list[str] = []
    for tag in raw_tags:
        if isinstance(tag, (list, tuple)) and tag:
            tags.append(str(tag[0]))
        elif isinstance(tag, str):
            tags.append(tag)
    try:
        pid = int(item.get("id", item.get("pid", 0)))
    except (TypeError, ValueError):
        pid = 0
    return {
        "id": pid,
        "title": str(item.get("title") or "").strip(),
        "tags": tags,
        "level": item.get("level"),
        "point": item.get("point"),
        "info": item.get("info") if isinstance(item.get("info"), dict) else {},
    }


def load_daily_data(path: str) -> list[dict]:
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = (ROOT / p).resolve() if (ROOT / p).exists() else p.resolve()
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise NssError(f"无法读取 MCP 数据文件 {p}：{exc}") from exc
    if isinstance(obj, dict):
        arr = obj.get("data") if isinstance(obj.get("data"), list) else obj.get("items")
    else:
        arr = obj
    if not isinstance(arr, list):
        raise NssError("数据文件需要是题目数组或 {data:[...]} / {items:[...]}")
    return [normalize_item(x) for x in arr if isinstance(x, dict)]


def existing_solve_ids() -> dict[int, str]:
    out: dict[int, str] = {}
    base = solves_dir()
    if not base.is_dir():
        return out
    for d in sorted(base.iterdir()):
        if not d.is_dir() or d.name.startswith("_"):
            continue
        meta = d / "state" / "platform.json"
        if meta.is_file():
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
                if m.get("platform") == PLATFORM_DIRNAME and m.get("problem_id"):
                    out[int(m["problem_id"])] = d.name
                    continue
            except Exception:
                pass
        m = re.match(r"^nssctf-(\d+)-", d.name)
        if m:
            out.setdefault(int(m.group(1)), d.name)
    return out


def detect(items: list[dict], manifest: dict) -> dict:
    existing = existing_solve_ids()
    known = {int(x) for x in manifest.get("known", [])} | set(existing)
    pending = {int(x) for x in manifest.get("pending", [])} - set(existing)
    new_ids: set[int] = set()
    rows = []
    for item in items:
        pid = int(item["id"])
        if pid in existing:
            status = "existing"
        elif pid in pending:
            status = "pending"
        elif pid in known:
            status = "known"
        else:
            status = "new"
            new_ids.add(pid)
            pending.add(pid)
        known.add(pid)
        rows.append({**item, "status": status})
    return {
        "rows": rows,
        "new_ids": sorted(new_ids),
        "pending": sorted(pending),
        "known": known,
        "existing": existing,
    }


def _status_label(status: str) -> str:
    return {
        "new": "上新",
        "pending": "待处理",
        "existing": "已有",
        "known": "已知",
    }.get(status, status)


def render_items(rows: list[dict]) -> None:
    print(f"检测到题目 {len(rows)} 道：")
    for row in rows:
        tags = ",".join(row.get("tags") or []) or "-"
        level = row.get("level")
        level_text = f" 难度={level}" if level is not None else ""
        print(
            f"  [{_status_label(row['status'])}] {row['id']}\t{row['title']}\t"
            f"标签={tags}{level_text}"
        )


def cmd_check(args) -> int:
    if not require_logged_in():
        return 3
    if not args.data_file:
        print(
            "check 需要 --data-file：先用 Firefox MCP 在已登录页面执行\n"
            "  browser_evaluate: () => fetch('/api/problem/daily/<date>/problem/', {credentials:'include'}).then(r=>r.json())\n"
            "把结果保存为 JSON 文件后再运行本命令。"
        )
        return 2
    date = args.date or today_cn()
    try:
        items = load_daily_data(args.data_file)
    except NssError as exc:
        print(f"检测失败：{exc}")
        return 1
    manifest = load_manifest()
    det = detect(items, manifest)
    manifest["known"] = sorted(det["known"])
    manifest["pending"] = det["pending"]
    manifest["last_check"] = {"date": date, "ts": now_iso(),
                              "count": len(items), "new": det["new_ids"]}
    save_manifest(manifest)
    print(f"检测日期：{date}")
    render_items(det["rows"])
    if det["new_ids"]:
        titles = [f"{r['id']} {r['title']}" for r in det["rows"] if r["status"] == "new"]
        print(f"发现上新 {len(det['new_ids'])} 道：" + "；".join(titles))
        print("提示：检测不会自动建题。确认后用 `python3 scripts/nssctf.py pull --apply --data-file ...` 创建（需人工确认）。")
    else:
        print("本次未检测到上新题目。")
    existing_n = sum(1 for r in det["rows"] if r["status"] == "existing")
    print(
        f"汇总：题目 {len(items)} 道，上新 {len(det['new_ids'])}，"
        f"待处理 {len(det['pending'])}，已有 {existing_n}，已知 {len(det['known'])}"
    )
    record_event("platform_check", {
        "platform": PLATFORM_DIRNAME, "date": date, "count": len(items),
        "new_ids": det["new_ids"], "pending": det["pending"],
        "existing_count": existing_n, "result": "ok",
    })
    if args.json:
        print(json.dumps({"date": date, "items": det["rows"],
                          "new_ids": det["new_ids"], "pending": det["pending"]},
                         ensure_ascii=False, indent=2))
    return 0


# --------------------------------------------------------------------- pull


def _slugify(text: str) -> str:
    s = re.sub(r"^\[[^\]]+\]\s*", "", text or "").strip()
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", s).strip("-").lower()
    return s or "challenge"


def _infer_category(item: dict) -> str:
    blob = " ".join(item.get("tags") or []) + " " + item.get("title", "")
    low = blob.lower()
    if any(k in low for k in ("密码", "crypto", "维吉尼亚", "凯撒", "rsa", "古典")):
        return "crypto"
    if any(k in low for k in ("流量", "取证", "隐写", "forensics", "misc")):
        return "misc"
    if any(k in low for k in ("reverse", "逆向", "自定义逻辑")):
        return "reverse"
    if any(k in low for k in ("pwn", "栈溢出", "堆", "格式化字符串")):
        return "pwn"
    if any(k in low for k in ("web", "rce", "waf", "sql", "ssti", "文件上传")):
        return "web"
    return "unknown"


def _create_solve(item: dict) -> Path:
    pid = int(item["id"])
    title = item.get("title") or f"problem-{pid}"
    name = f"nssctf-{pid}-{_slugify(title)}"
    category = _infer_category(item)
    tags = item.get("tags") or []
    safe_tags = [re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "-", str(t)) for t in tags[:4]]
    family = ",".join(f"nssctf:{t}" for t in safe_tags if t)
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "new_solve.py"), name,
         "--category", category, "--family", family],
        capture_output=True, text=True, cwd=str(ROOT), timeout=60,
    )
    if proc.returncode != 0:
        raise NssError(f"new_solve 失败：{(proc.stdout or proc.stderr).strip()}")
    dest = solves_dir() / name
    brief = dest / "00-brief.md"
    if brief.is_file():
        lines = brief.read_text(encoding="utf-8").splitlines()
        lines = ["- 来源 / 赛事：NSSCTF" if l.startswith("- 来源 / 赛事：") else l for l in lines]
        lines = [
            f"- 分值 / 难度：{item.get('point', '')} / {item.get('level', '')}"
            if l.startswith("- 分值 / 难度：") else l
            for l in lines
        ]
        extra = [f"- 平台题号：NSSCTF {pid}", f"- 题目链接：https://www.nssctf.cn/problem/{pid}"]
        insert_at = next((i + 1 for i, l in enumerate(lines) if l.startswith("- 家族 tags：")), len(lines))
        lines[insert_at:insert_at] = extra
        brief.write_text("\n".join(lines) + "\n", encoding="utf-8")
    meta = {
        "platform": PLATFORM_DIRNAME,
        "problem_id": pid,
        "title": title,
        "url": f"https://www.nssctf.cn/problem/{pid}",
        "tags": tags,
        "level": item.get("level"),
        "point": item.get("point"),
        "pulled_at": now_iso(),
    }
    state = dest / "state"
    state.mkdir(parents=True, exist_ok=True)
    _write_json(state / "platform.json", meta)
    record_solve_event(dest, "platform_pull", {
        "platform": PLATFORM_DIRNAME, "problem_id": pid, "title": title, "source": "mcp_data",
    })
    return dest


def cmd_pull(args) -> int:
    if not require_logged_in():
        return 3
    if not args.data_file:
        print("pull 需要 --data-file（Firefox MCP 获取的每日题 JSON）。")
        return 2
    date = args.date or today_cn()
    try:
        items = load_daily_data(args.data_file)
    except NssError as exc:
        print(f"检测失败：{exc}")
        return 1
    manifest = load_manifest()
    existing = existing_solve_ids()
    known = {int(x) for x in manifest.get("known", [])} | set(existing)
    pending = {int(x) for x in manifest.get("pending", [])} - set(existing)
    for item in items:
        if int(item["id"]) not in known and int(item["id"]) not in pending:
            pending.add(int(item["id"]))
    if args.ids:
        targets = sorted({int(x) for x in re.findall(r"\d+", args.ids)})
    else:
        targets = sorted(pending)
    by_id = {int(x["id"]): x for x in items}
    print(f"检测日期：{date}")
    print(f"检测到题目 {len(items)} 道，待创建/处理 {len(targets)} 道：")
    for pid in targets:
        title = (by_id.get(pid) or {}).get("title", "")
        status = "已有" if pid in existing else "待创建"
        print(f"  [{status}] {pid}\t{title or '(未知标题)'}")
    new_targets = [pid for pid in targets if pid not in existing]
    if not args.apply:
        print(f"dry-run：不会创建任何目录。确认后加 --apply（需人工确认）创建 {len(new_targets)} 道题。")
        return 0
    if not new_targets:
        print("没有需要创建的新题目。")
        return 0
    if not args.yes:
        if sys.stdin.isatty():
            try:
                answer = input(f"确认创建 {len(new_targets)} 道新题目工作区？[y/N] ").strip().lower()
            except EOFError:
                answer = ""
            if answer not in ("y", "yes"):
                print("已取消：未创建任何目录。")
                return 2
        else:
            print("需要人工确认：非交互环境请显式加 --yes（或交互运行后输入 y）。未创建任何目录。")
            return 2
    created: list[str] = []
    for pid in new_targets:
        item = by_id.get(pid)
        if not item:
            print(f"[FAIL] {pid}: 数据文件中没有该题")
            continue
        try:
            dest = _create_solve(item)
        except NssError as exc:
            print(f"[FAIL] {pid}: {exc}")
            continue
        created.append(dest.name)
        print(f"[OK] 已创建：{dest}")
        manifest.setdefault("solves", {})[str(pid)] = dest.name
        manifest["known"] = sorted(set(int(x) for x in manifest.get("known", [])) | {pid})
        manifest["pending"] = [x for x in manifest.get("pending", []) if int(x) != pid]
    manifest["last_pull"] = {"date": date, "ts": now_iso(), "created": created}
    save_manifest(manifest)
    record_event("platform_pull", {
        "platform": PLATFORM_DIRNAME, "date": date, "created": created, "result": "ok",
    })
    print(f"完成：创建 {len(created)} 个题目工作区，未创建 {len(new_targets) - len(created)} 个。")
    return 0


# ------------------------------------------------------- flag submit modes


def load_submit_mode() -> str:
    path = submit_mode_path()
    if not path.is_file():
        return "mcp"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise NssError(f"{path} 不可读：{exc}") from exc
    mode = str((data or {}).get("mode", "mcp")).strip().lower() if isinstance(data, dict) else ""
    if mode not in SUBMIT_MODES:
        raise NssError(f"submit_mode 非法：{mode!r}（允许 {'/'.join(SUBMIT_MODES)}）")
    return mode


def set_submit_mode(mode: str) -> str:
    mode = (mode or "").strip().lower()
    if mode not in SUBMIT_MODES:
        raise NssError(f"submit mode 必须是 {'/'.join(SUBMIT_MODES)}")
    _write_json(submit_mode_path(), {"mode": mode, "updated_at": now_iso()})
    record_event("flag_submit_mode_changed", {"platform": PLATFORM_DIRNAME, "mode": mode})
    return mode


def manual_card(solve: Path, task: dict, *, reason: str = "") -> str:
    lines = []
    if reason:
        lines.append(f"MCP 提交 flag 失败：{reason}")
        lines.append("请人工提交：")
    else:
        lines.append("请人工提交 flag：")
    lines.append(f"题目：{task.get('title') or '(未知标题)'}（challenge_id={task.get('challenge_id') or '?'}）")
    lines.append(f"链接：{task.get('url') or '(未知链接)'}")
    lines.append(f"flag：{task.get('flag', '')}")
    lines.append(f"题目目录：{solve}")
    return "\n".join(lines)


def _flag_hash(flag: str) -> str:
    return hashlib.sha256(flag.encode("utf-8")).hexdigest()


def _resolve_solve_arg(value: str) -> Path:
    p = Path(value).expanduser()
    if p.is_absolute():
        return p.resolve()
    cand = (ROOT / p).resolve()
    if cand.is_dir():
        return cand
    return resolve_solve(value)


def _flag_from_solve(solve: Path) -> str:
    flag_file = solve / "flag.txt"
    if flag_file.is_file():
        val = flag_file.read_text(encoding="utf-8", errors="replace").strip()
        if val:
            return val
    try:
        facts = factgraph.load_facts(solve)
    except Exception:
        facts = {}
    values = {
        str(f.get("title", "")).strip()
        for f in facts.values()
        if f.get("type") == "flag" and f.get("status") == "active"
    }
    values = {v for v in values if v}
    if len(values) == 1:
        return next(iter(values))
    raise NssError("无法从 solve 推断唯一 flag（请提供 flag 或设置 flag.txt）")


def _validate_submission(solve: Path, flag: str) -> None:
    flag = (flag or "").strip()
    if not flag or "\n" in flag:
        raise NssError("flag 必须是非空单行值")
    if not FLAG_RE.match(flag):
        raise NssError("flag 未通过长度/字符集形状校验")
    brief = solve / "00-brief.md"
    brief_text = brief.read_text(encoding="utf-8", errors="replace") if brief.is_file() else ""
    fmt = parse_flag_format(brief_text)
    status, msg = check_flag_format(fmt, flag)
    if status != "match":
        raise NssError(f"flag 格式闸门未通过：{msg}")
    flag_file = solve / "flag.txt"
    if flag_file.is_file():
        file_val = flag_file.read_text(encoding="utf-8", errors="replace").strip()
        if file_val and file_val != flag:
            raise NssError("提交 flag 与 flag.txt 不一致")


def _load_submission_payload(args) -> dict:
    if args.input:
        p = Path(args.input).expanduser()
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise NssError(f"无法读取提交信息 {p}：{exc}") from exc
        if not isinstance(data, dict):
            raise NssError("提交信息 JSON 顶层必须是 object")
        return data
    if args.solve:
        return {"solve": args.solve}
    if not sys.stdin.isatty():
        raw = sys.stdin.read().strip()
        if raw:
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise NssError(f"stdin 不是合法 JSON：{exc}") from exc
            if not isinstance(data, dict):
                raise NssError("stdin JSON 顶层必须是 object")
            return data
    raise NssError("需要提交信息：--input <json> / --solve <题目> / stdin JSON")


def _brief_meta(solve: Path) -> dict:
    """Parse platform metadata from 00-brief.md when state/platform.json is absent."""
    brief = solve / "00-brief.md"
    text = brief.read_text(encoding="utf-8", errors="replace") if brief.is_file() else ""
    out: dict = {}
    m = re.search(r"平台题号\s*[:：]\s*(?:NSSCTF\s*)?(\d+)", text, re.IGNORECASE)
    if m:
        out["problem_id"] = int(m.group(1))
    m = re.search(r"题目链接\s*[:：]\s*(https?://\S+)", text, re.IGNORECASE)
    if m:
        out["url"] = m.group(1).strip()
    m = re.search(r"^#\s+(.+?)\s*$", text, re.MULTILINE)
    if m:
        out["title"] = m.group(1).strip()
    if not out.get("url") and out.get("problem_id"):
        out["url"] = f"https://www.nssctf.cn/problem/{out['problem_id']}"
    return out


def build_submission(args) -> tuple[Path, dict]:
    data = _load_submission_payload(args)
    solve_arg = args.solve or data.get("solve")
    if not solve_arg:
        raise NssError("提交信息缺少 solve 字段")
    solve = _resolve_solve_arg(str(solve_arg))
    if not solve.is_dir():
        raise NssError(f"solve 目录不存在：{solve}")
    meta = {}
    meta_path = solve / "state" / "platform.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    brief_meta = _brief_meta(solve)
    flag = args.flag or data.get("flag") or _flag_from_solve(solve)
    flag = str(flag).strip()
    _validate_submission(solve, flag)
    challenge_id = (args.challenge_id or data.get("challenge_id")
                    or meta.get("problem_id") or brief_meta.get("problem_id"))
    title = (args.title or data.get("title") or meta.get("title")
             or brief_meta.get("title") or solve.name)
    url = args.url or data.get("url") or meta.get("url") or brief_meta.get("url")
    if not url and challenge_id:
        url = f"https://www.nssctf.cn/problem/{challenge_id}"
    return solve, {
        "solve": str(solve),
        "challenge_id": challenge_id,
        "title": title,
        "url": url or "",
        "flag": flag,
        "flag_hash": _flag_hash(flag),
        "source": data.get("source") or "script",
        "received_at": now_iso(),
    }


def _task_path(solve: Path) -> Path:
    return solve / "state" / "submit_task.json"


def _find_task(task_id: str, solve_arg: str | None) -> tuple[Path, dict, Path]:
    candidates: list[Path] = []
    if solve_arg:
        candidates.append(_task_path(_resolve_solve_arg(solve_arg)))
    elif solves_dir().is_dir():
        for d in sorted(solves_dir().iterdir()):
            if d.is_dir() and (d / "state" / "submit_task.json").is_file():
                candidates.append(d / "state" / "submit_task.json")
    for path in candidates:
        try:
            task = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if task.get("task_id") == task_id:
            return path.parent.parent, task, path
    raise NssError(f"找不到提交任务：{task_id}")


def cmd_submit_flag(args) -> int:
    if not require_logged_in():
        return 3
    try:
        solve, sub = build_submission(args)
        mode = load_submit_mode()
    except NssError as exc:
        print(f"[FAIL] {exc}")
        return 1
    record_solve_event(solve, "flag_submit_received", {
        "platform": PLATFORM_DIRNAME,
        "challenge_id": sub["challenge_id"],
        "title": sub["title"],
        "url": sub["url"],
        "flag_hash": sub["flag_hash"],
        "source": sub["source"],
        "mode": mode,
    })
    if not args.json:
        print(f"提交模式：{mode}  题目：{sub['title']}（challenge_id={sub['challenge_id']}）")
    if mode == "off":
        record_solve_event(solve, "flag_submit_result", {
            "result": "off", "task_id": None, "flag_hash": sub["flag_hash"],
        })
        if args.json:
            print(json.dumps({"mode": "off", "action": "record_only",
                              "challenge_id": sub["challenge_id"]}, ensure_ascii=False, indent=2))
        else:
            print("off：仅记录提交信息，不触发提交。")
        return 0
    if mode == "manual":
        record_solve_event(solve, "flag_submit_manual_required", {
            "task_id": None, "challenge_id": sub["challenge_id"],
            "url": sub["url"], "flag_hash": sub["flag_hash"],
        })
        if args.json:
            print(json.dumps({"mode": "manual", "action": "manual_submit",
                              "card": manual_card(solve, sub)}, ensure_ascii=False, indent=2))
        else:
            print(manual_card(solve, sub))
        return 0

    # mode == mcp: one pending task per solve, never auto-duplicate.
    if not sub.get("challenge_id"):
        print("[FAIL] 缺少 challenge_id：请在 00-brief.md 填写 `平台题号：NSSCTF <id>`，"
              "或创建 state/platform.json，或传 --challenge-id")
        return 1
    path = _task_path(solve)
    existing = None
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            existing = None
    if isinstance(existing, dict) and existing.get("status") == "pending_mcp":
        # Refresh missing/stale metadata on an existing pending task.
        changed = False
        for key in ("challenge_id", "title", "url", "flag", "flag_hash", "source"):
            if sub.get(key) and existing.get(key) != sub.get(key):
                existing[key] = sub[key]
                changed = True
        if changed:
            existing["updated_at"] = now_iso()
            _write_json(path, existing)
        existing["already_pending"] = True
        if args.json:
            print(json.dumps(existing, ensure_ascii=False, indent=2))
        else:
            print(f"task_id: {existing.get('task_id')}")
            print("NEXT_ACTION: mcp_submit_once（已有待执行任务，不重复创建）")
            print(f"题目：{existing.get('title')}（challenge_id={existing.get('challenge_id')}）")
            print(f"链接：{existing.get('url')}")
            print(f"flag：{existing.get('flag')}")
        return 0
    task_id = f"sub-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{sub['flag_hash'][:8]}"
    task = {
        **sub,
        "task_id": task_id,
        "platform": PLATFORM_DIRNAME,
        "mode": "mcp",
        "status": "pending_mcp",
        "attempts": 0,
        "result": None,
        "summary": "",
        "created_at": now_iso(),
    }
    _write_json(path, task)
    record_solve_event(solve, "flag_submit_task_created", {
        "task_id": task_id, "challenge_id": sub["challenge_id"],
        "url": sub["url"], "flag_hash": sub["flag_hash"],
    })
    if args.json:
        print(json.dumps(task, ensure_ascii=False, indent=2))
    else:
        print(f"task_id: {task_id}")
        print("NEXT_ACTION: mcp_submit_once")
        print(f"题目：{sub['title']}（challenge_id={sub['challenge_id']}）")
        print(f"链接：{sub['url']}")
        print(f"flag：{sub['flag']}")
        print("请用 Firefox MCP 提交一次，然后执行：")
        print(f"  python3 scripts/nssctf.py submit-result --task {task_id} --result accepted|rejected|error")
    return 0


def cmd_submit_result(args) -> int:
    try:
        solve, task, path = _find_task(args.task, args.solve)
    except NssError as exc:
        print(f"[FAIL] {exc}")
        return 1
    result = args.result
    ok_results = ("accepted", "already_solved", "manual_done")
    if task.get("status") in ("accepted", "manual_done"):
        if task.get("result") == result:
            print(f"[ OK ] 任务 {args.task} 已是 {result}（幂等）。")
            return 0
        print(f"[FAIL] 任务已结束（{task.get('status')}），不能改为 {result}")
        return 1
    if task.get("status") == "failed":
        if task.get("result") == result:
            print(f"[ OK ] 任务 {args.task} 已记录 {result}（幂等）。")
            return 0
        print(f"[FAIL] 任务已失败，需要人工重新发起 submit-flag 创建新任务（不会自动重试）")
        return 1

    task["attempts"] = int(task.get("attempts", 0)) + 1
    task["result"] = result
    task["summary"] = (args.summary or "").strip()
    task["updated_at"] = now_iso()
    if result in ("accepted", "already_solved"):
        task["status"] = "accepted"
    elif result == "manual_done":
        task["status"] = "manual_done"
    else:
        task["status"] = "failed"
    _write_json(path, task)
    record_solve_event(solve, "flag_submit_result", {
        "task_id": args.task,
        "challenge_id": task.get("challenge_id"),
        "url": task.get("url"),
        "flag_hash": task.get("flag_hash"),
        "result": result,
        "summary": task["summary"],
        "attempts": task["attempts"],
    }, status="ok" if result in ok_results else "error")
    append_journal(
        solve,
        phenomenon=f"flag 提交结果 {result}（challenge_id={task.get('challenge_id')}, task={args.task}）",
        judgement=f"通过 Firefox MCP 尝试一次提交；summary={task['summary'] or '-'}",
        action="记录提交结果，不自动重试" if result in ok_results
               else "按规则不再自动重试，转人工提交",
        result=f"result={result}",
    )
    if result in ("accepted", "already_solved"):
        label = "MCP 提交 flag 成功" if result == "accepted" else "平台已标记已解出（already_solved）"
        print(f"[ OK ] {label}：{task.get('title')}（task={args.task}）")
        return 0
    if result == "manual_done":
        print(f"[ OK ] 已记录人工提交完成（task={args.task}）。")
        return 0
    print(manual_card(solve, task, reason=task["summary"] or f"result={result}"))
    record_solve_event(solve, "flag_submit_manual_required", {
        "task_id": args.task, "challenge_id": task.get("challenge_id"),
        "url": task.get("url"), "flag_hash": task.get("flag_hash"),
    }, status="error")
    return 1


def cmd_submit_mode(args) -> int:
    try:
        if args.mode_cmd == "get":
            print(load_submit_mode())
        else:
            print(set_submit_mode(args.value))
    except NssError as exc:
        print(f"[FAIL] {exc}")
        return 1
    return 0


def cmd_abort(args) -> int:
    import login_flow
    try:
        state = login_flow.abort(PLATFORM_DIRNAME, reason=args.reason or "human_abort")
    except login_flow.LoginFlowError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"已终止登录协作状态：{state['state']}")
    return 0


# --------------------------------------------------------------------- cli


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="NSSCTF browser-MCP login check / daily / flag submit")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("login-check")
    p.add_argument("--status", choices=("logged_in", "not_logged_in", "unknown"), required=True)
    p.set_defaults(func=lambda a: login_check(a.status))

    p = sub.add_parser("abort")
    p.add_argument("--reason", default="human_abort")
    p.set_defaults(func=cmd_abort)

    for name, func in (("check", cmd_check), ("pull", cmd_pull)):
        p = sub.add_parser(name)
        p.add_argument("--data-file", required=True,
                       help="Firefox MCP browser_evaluate 取回的每日题 JSON")
        p.add_argument("--date", default=None)
        p.add_argument("--json", action="store_true")
        if name == "pull":
            p.add_argument("--ids", default=None)
            p.add_argument("--apply", action="store_true")
            p.add_argument("--yes", action="store_true")
        p.set_defaults(func=func)

    p = sub.add_parser("submit-mode")
    sm = p.add_subparsers(dest="mode_cmd", required=True)
    sm.add_parser("get")
    pset = sm.add_parser("set")
    pset.add_argument("value", choices=SUBMIT_MODES)
    p.set_defaults(func=cmd_submit_mode)

    p = sub.add_parser("submit-flag")
    p.add_argument("--input", default=None, help="提交信息 JSON 文件")
    p.add_argument("--solve", default=None)
    p.add_argument("--flag", default=None)
    p.add_argument("--challenge-id", default=None)
    p.add_argument("--title", default=None)
    p.add_argument("--url", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_submit_flag)

    p = sub.add_parser("submit-result")
    p.add_argument("--task", required=True)
    p.add_argument("--solve", default=None)
    p.add_argument("--result", required=True,
                   choices=("accepted", "already_solved", "rejected", "error", "manual_done"))
    p.add_argument("--summary", default="")
    p.set_defaults(func=cmd_submit_result)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except NssError as exc:
        print(f"[FAIL] {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
