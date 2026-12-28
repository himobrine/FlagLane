#!/usr/bin/env python3
"""Validate a solve directory against the contract.

Usage:
    python3 scripts/check_solve.py solves/<challenge> [--during-contest] [--strict-graph]

Without --strict-graph, solves created before the fact graph existed only get a
warning; with it, facts/ state/ scope.md are required.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import factgraph  # noqa: E402

FIELDS = ("现象", "判断", "动作", "结果")
FLAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}\{[^{}\n]{1,200}\}$")
REL_OPEN_RE = re.compile(r"""open\(\s*(['"])([^'"]+)\1""")

ok, warn, fail = [], [], []


def check(cond: bool, msg: str, hard: bool = True) -> None:
    if cond:
        ok.append(msg)
    elif hard:
        fail.append(msg)
    else:
        warn.append(msg)


def journal_blocks(text: str) -> tuple[int, int]:
    """Return (complete blocks, incomplete blocks)."""
    blocks = re.split(r"\n\s*\n", text)
    complete = incomplete = 0
    for b in blocks:
        hits = sum(1 for f in FIELDS if re.search(rf"{f}\s*[：:]", b))
        if hits == len(FIELDS):
            complete += 1
        elif hits:
            incomplete += 1
    return complete, incomplete


def _code_only(text: str) -> str:
    """Drop `#` comments so mentions in comments do not trigger the lint."""
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def lint_repro_scripts(scripts_dir: Path) -> None:
    """WARN on cwd-dependent script patterns.

    Rules:
    - a .sage file using __file__ is unreliable (Sage points it at a temp file);
    - open("relative/literal") only works from one cwd.
    """
    if not scripts_dir.is_dir():
        return
    seen: set[str] = set()
    for p in sorted(scripts_dir.iterdir()):
        if not p.is_file() or p.suffix not in (".py", ".sage"):
            continue
        text = _code_only(p.read_text(encoding="utf-8", errors="replace"))
        if p.suffix == ".sage" and "__file__" in text:
            msg = f"scripts/{p.name} 使用 __file__（Sage 下是临时路径），改为 argv/env 传绝对路径"
            if msg not in seen:
                seen.add(msg)
                warn.append(msg)
        for m in REL_OPEN_RE.finditer(text):
            lit = m.group(2)
            if lit.startswith(("/", "~")) or "://" in lit or "{" in lit:
                continue
            msg = f"scripts/{p.name} 里 open({lit!r}) 是相对路径，可能依赖 cwd"
            if msg not in seen:
                seen.add(msg)
                warn.append(msg)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("solve_dir")
    ap.add_argument("--during-contest", action="store_true",
                    help="比赛期：README.md 存在即视为违规")
    ap.add_argument("--strict-graph", action="store_true",
                    help="要求 facts/ 与 state/ 完整存在（新题/收尾用）")
    args = ap.parse_args()

    d = Path(args.solve_dir).expanduser().resolve()
    if not d.is_dir():
        print(f"[FAIL] 目录不存在：{d}")
        return 1

    for sub in ("artifacts", "work", "scripts"):
        check((d / sub).is_dir(), f"目录 {sub}/ 存在")

    brief = d / "00-brief.md"
    check(brief.is_file(), "00-brief.md 存在")
    if brief.is_file():
        lines = [l for l in brief.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
        check(len(lines) >= 6, "00-brief.md 已填写（≥6 行）", hard=False)

    jr = d / "journal.md"
    check(jr.is_file(), "journal.md 存在")
    if jr.is_file():
        text = jr.read_text(encoding="utf-8", errors="replace")
        complete, incomplete = journal_blocks(text)
        check(complete >= 1, f"journal 至少 1 个完整四字段块（当前 {complete}）")
        check(incomplete == 0, f"无残缺块（当前 {incomplete} 个，缺字段）", hard=False)

    flag = d / "flag.txt"
    has_flag = flag.is_file() and flag.read_text(encoding="utf-8", errors="replace").strip() != ""
    if has_flag:
        val = flag.read_text(encoding="utf-8", errors="replace").strip()
        check(len(val.splitlines()) == 1, "flag.txt 只有一行", hard=False)
        check(bool(FLAG_RE.match(val)), f"flag 格式可识别（{val[:40]}）", hard=False)

    sub = d / "submission.md"
    check(sub.is_file(), "submission.md 存在" + ("" if has_flag else "（尚无 flag，可忽略）"),
          hard=has_flag)
    if sub.is_file():
        body = sub.read_text(encoding="utf-8", errors="replace")
        check(bool(re.search(r"`[^`\n]+`", body)), "submission 含可复跑命令", hard=False)
        check((d / "scripts" / "solve.py").is_file(), "scripts/solve.py 存在", hard=False)

    lint_repro_scripts(d / "scripts")

    readme = d / "README.md"
    if args.during_contest:
        check(not readme.is_file(), "比赛期未创建 README.md", hard=False)
    else:
        check(True, "README.md 仅在赛后生成" if not readme.is_file() else "README.md 存在（赛后产物）")

    graph_errors, graph_warnings = factgraph.check_graph(d, strict=args.strict_graph)
    for msg in graph_warnings:
        warn.append(f"graph: {msg}")
    for msg in graph_errors:
        fail.append(f"graph: {msg}")
    if (d / "facts").is_dir() and (d / "state").is_dir() and not graph_errors:
        ok.append("graph: fact schema / 依赖 / REVISION 覆盖 / STATE 行数")

    for m in ok:
        print(f"[ OK ] {m}")
    for m in warn:
        print(f"[WARN] {m}")
    for m in fail:
        print(f"[FAIL] {m}")

    print(f"\n结果：{len(ok)} 通过 / {len(warn)} 警告 / {len(fail)} 失败")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())