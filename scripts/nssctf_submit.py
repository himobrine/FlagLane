#!/usr/bin/env python3
"""NSSCTF 提交候选 flag（确定性脚本；由人显式触发，提交前需确认）。

用法:
    python3 scripts/nssctf_submit.py <solve> [--pid PID] [--flag-file PATH] [--yes] [--dry-run]

契约:
    - 凭据只从 ~/.ctf-tools/nssctf_rtoken / NSSCTF_RTOKEN 读取；不打印 token。
    - 登录成功会写回轮换后的 rtoken（同 nssctf.py）。
    - 默认需要人工确认（--yes 或交互 y）；--dry-run 只打印不提交。
    - 结果写 state/events.jsonl 的 submit_result 事件、submission_result fact、
      journal.md 四字段块。不写 solve flag.txt。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import events as events_mod  # noqa: E402
import factgraph  # noqa: E402
import nssctf as N  # noqa: E402

CODE_LABEL = {
    200: "accepted",
    203: "already_solved",
    204: "rejected",
    202: "not_submittable",
    429: "rate_limited",
    201: "unauthorized",
    203_0: None,
}


def resolve_solve(p: str) -> Path:
    cand = Path(p)
    if cand.is_dir():
        return cand.resolve()
    cand = ROOT / "solves" / p
    if cand.is_dir():
        return cand.resolve()
    return cand


def resolve_pid(solve: Path, cli: str | None) -> int:
    if cli:
        return int(re.sub(r"\D", "", cli) or cli)
    meta = solve / "state" / "platform.json"
    if meta.is_file():
        try:
            m = json.loads(meta.read_text(encoding="utf-8"))
            if m.get("problem_id"):
                return int(m["problem_id"])
        except Exception:
            pass
    m = re.match(r"^nssctf-(\d+)-", solve.name)
    if m:
        return int(m.group(1))
    raise SystemExit(f"无法确定题号，请用 --pid：{solve}")


def append_journal(solve: Path, *, phenomenon: str, judgement: str, action: str, result: str) -> None:
    path = solve / "journal.md"
    block = (f"现象：{phenomenon}\n判断：{judgement}\n动作：{action}\n结果：{result}\n")
    old = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    if old and not old.endswith("\n"):
        old += "\n"
    if old and not old.endswith("\n\n"):
        old += "\n"
    path.write_text(old + block, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("solve")
    ap.add_argument("--pid", default=None)
    ap.add_argument("--flag-file", default=None)
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--open", action="store_true", help="提交前先 POST /problem/docker/<pid>/open/ 开启题目/环境")
    a = ap.parse_args()

    solve = resolve_solve(a.solve)
    if not solve.is_dir():
        print(f"[FAIL] 目录不存在：{solve}")
        return 1
    pid = resolve_pid(solve, a.pid)
    flag_file = Path(a.flag_file) if a.flag_file else solve / "flag.txt"
    if not flag_file.is_file():
        print(f"[FAIL] flag 文件不存在：{flag_file}")
        return 1
    flag = flag_file.read_text(encoding="utf-8", errors="replace").strip()
    if not flag:
        print("[FAIL] flag 为空")
        return 1

    if a.dry_run:
        print(f"[dry-run] 将提交 solve={solve.name} pid={pid} flag_len={len(flag)}")
        return 0
    if not a.yes:
        if sys.stdin.isatty():
            ans = input(f"提交 {solve.name} -> NSSCTF {pid} flag？[y/N] ").strip().lower()
            if ans not in ("y", "yes"):
                print("已取消：未提交。")
                return 2
        else:
            print("需要人工确认：非交互环境请显式加 --yes。未提交。")
            return 2

    class Args:
        rtoken_file = None
    args = Args()
    try:
        token = N.resolve_token(args)
        session = N.Session(N.DEFAULT_BASE_URL, token)
        user = session.login()
    except N.NssError as exc:
        print(f"登入失败：{exc}")
        return 1
    rot = session.rtoken_cookie()
    if rot and rot != token:
        N.persist_token(args, rot)

    if a.open:
        try:
            detail = session._request(f"/api/problem/v2/{pid}/")["data"]
            price = ((detail.get("open_quote") or {}).get("price")) or 0
            session._request(
                f"/api/problem/docker/{pid}/open/", method="POST",
                body=json.dumps({"type": 0, "expected_price": price}).encode(),
                extra_headers={"Content-Type": "application/json"},
            )
            print(f"opened pid={pid} expected_price={price}")
        except N.NssError as exc:
            print(f"[warn] 开启题目失败：{exc}")

    result = "error"
    summary = ""
    try:
        obj = session._request(
            f"/api/problem/submit/{pid}/",
            method="POST",
            body=json.dumps({"flag": flag}).encode(),
            extra_headers={"Content-Type": "application/json"},
        )
        result = "accepted"
        summary = json.dumps(obj.get("data"), ensure_ascii=False)[:200]
    except N.NssError as exc:
        code = exc.code
        result = CODE_LABEL.get(code, f"error_code_{code}")
        if code == 203:
            result = "already_solved"
        summary = str(exc)[:200]

    flag_hash = hashlib.sha256(flag.encode()).hexdigest()[:16]
    print(f"submit pid={pid} result={result} flag_len={len(flag)} flag_hash={flag_hash}")
    print(f"response: {summary}")

    try:
        events_mod.emit_event(
            solve, "submit_result", actor="nssctf_submit",
            payload={"platform": "nssctf", "problem_id": pid, "result": result,
                     "flag_hash": flag_hash, "flag_len": len(flag),
                     "response_summary": summary},
            status="ok" if result in ("accepted", "already_solved") else "error",
        )
    except Exception:
        pass
    try:
        factgraph.add_fact(
            solve, "submission_result",
            f"submit:nssctf:{pid} -> {result}",
            f"platform=nssctf problem_id={pid} result={result} flag_hash={flag_hash} response_summary={summary}",
            tags=[f"platform:nssctf", f"result:{result}", f"challenge:{pid}"],
            confidence="high", basis="external", by="nssctf_submit",
        )
    except Exception as exc:
        print(f"[warn] fact 写入失败：{exc}")
    append_journal(
        solve,
        phenomenon=f"向 NSSCTF 提交 flag（pid={pid}, flag_hash={flag_hash}）",
        judgement=f"提交结果 {result}",
        action="python3 scripts/nssctf_submit.py ... --yes",
        result=f"{result}; {summary}",
    )
    return 0 if result in ("accepted", "already_solved") else 1


if __name__ == "__main__":
    sys.exit(main())
