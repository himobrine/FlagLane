#!/usr/bin/env python3
"""把 vendor/ctf-skills-main 中的知识类 skill 落到 .opencode/skills/。

做四件事，全部可复跑：
  1. 只取能映射到本工作区 agent 的 6 个目录；
  2. 重写 frontmatter，只留 opencode 1.x 认识的 name + description；
  3. 在正文前插入统一契约头（时间盒 / 返回格式 / 写入边界 / 读取闸门）；
  4. 瘦身：把上游 `## Prerequisites` 安装清单折叠成本地一行（工具已预装），
     其余正文（技术摘要、topic 索引）一律不动——实测那些才是有效内容；
  5. 追加本地补丁：`scripts/skill_overlays/<skill>/` 下的 `*.append.md` 追加到同名目标
     （`SKILL.append.md` → `SKILL.md`），其余 `*.md` 直接拷成新 topic。补丁首行写
     `<!-- ctf-local:... -->` 标记，重复 stage 不会重复追加。

用法：
    python3 scripts/vendor_sync.py stage [--force]
    python3 scripts/vendor_sync.py verify
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "vendor" / "ctf-skills-main"
DEST = ROOT / ".opencode" / "skills"

# 只收能对上 subagent 的 6 个方向
STAGE = ["ctf-web", "ctf-pwn", "ctf-reverse", "ctf-crypto", "ctf-forensics", "ctf-misc"]

# 明确不收：无对应 agent / 抢路由 / ID 冲突 / 需要外部 API key
SKIP = {
    "ctf-ai-ml": "无对应 agent",
    "ctf-malware": "无对应 agent（归入 forensics 流程）",
    "ctf-osint": "无对应 agent",
    "ctf-similar-search": "依赖 Tavily API key",
    "solve-challenge": "与本工作区的 ctf-leader 抢路由",
    "ctf-writeup": "与自写 ctf-writeup 的 skill ID 冲突",
}

MARKER = "<!-- ctf-vendor:contract -->"

# 本地补丁：不属于上游快照，stage 时注入，升级 vendor 不会丢
LOCAL = ROOT / "scripts" / "skill_overlays"
LOCAL_MARK = "<!-- ctf-local:"
APPEND_SUFFIX = ".append.md"

CONTRACT = f"""{MARKER}
> **本文件是知识库，不是编排器。** 由 ctf-leader 派发的 lane 读取，遵守：
> - 预算 150 秒；同方向连续 2 次无新信号即停，返回 `STATUS: CONFIRMED|PARTIAL|FAILED` + ≤10 行证据 + 1 条复现命令。
> - 只写 `solves/<题目>/artifacts/` 与 `work/`；不派 subagent；不碰题目范围外的主机。
> - 本文件是索引，细节在同目录 `*.md`；单次最多打开 2 个，不要整目录读。
> - 英文正文为上游原文；文中 `ctf-web/`、`ctf-pwn/` 等前缀指本 skill 目录本身。
"""

KEEP_FIELDS = ("name", "description")

THIN_MARKER = "<!-- ctf-vendor:thin -->"
PREREQ_RE = re.compile(r"(?ms)^## Prerequisites\n.*?(?=^## |\Z)")
PREREQ_SENTINEL = "本机工具链已预装"
PREREQ_STUB = f"""## Prerequisites

{PREREQ_SENTINEL}：`source scripts/ctf_env.sh`。
缺件时跑 `bash vendor/ctf-skills-main/scripts/install_ctf_tools.sh python`，
先用 `command -v` 确认再装，不要按上游英文清单逐条重装。
"""


def thin(body: str) -> str:
    """折叠安装清单；技术摘要与 topic 索引原样保留（它们是有效内容）。"""
    return THIN_MARKER + "\n" + PREREQ_RE.sub(PREREQ_STUB + "\n", body, count=1)


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        raise ValueError("no frontmatter")
    end = text.find("\n---", 3)
    if end == -1:
        raise ValueError("unterminated frontmatter")
    raw = text[3:end].strip("\n")
    body = text[end + 4 :].lstrip("\n")
    fields: dict[str, str] = {}
    key = None
    for line in raw.splitlines():
        if re.match(r"^[A-Za-z_-]+:", line):
            key, _, val = line.partition(":")
            key = key.strip()
            fields[key] = val.strip()
        elif key and line.startswith((" ", "\t")):
            fields[key] += " " + line.strip()
    return fields, body


def build(name: str, fields: dict[str, str], body: str) -> str:
    missing = [f for f in KEEP_FIELDS if not fields.get(f)]
    if missing:
        raise ValueError(f"{name}: frontmatter 缺字段 {missing}")
    head = "---\n" + "".join(f"{k}: {fields[k]}\n" for k in KEEP_FIELDS) + "---\n\n"
    return head + CONTRACT + "\n" + thin(body)


def apply_overlays(name: str, dst: Path) -> int:
    """注入 scripts/skill_overlays/<name>/ 下的本地补丁，返回处理条数。"""
    src = LOCAL / name
    if not src.is_dir():
        return 0
    count = 0
    for p in sorted(src.iterdir()):
        if not p.is_file() or p.suffix != ".md":
            continue
        add = p.read_text(encoding="utf-8").rstrip() + "\n"
        marker = next((line.strip() for line in add.splitlines() if line.strip()), "")
        if p.name.endswith(APPEND_SUFFIX):
            target = dst / (p.name[: -len(APPEND_SUFFIX)] + ".md")
            if not target.is_file():
                continue
            text = target.read_text(encoding="utf-8")
            if marker and marker in text:  # 幂等：已注入
                continue
            target.write_text(text.rstrip() + "\n\n" + add, encoding="utf-8")
        else:
            (dst / p.name).write_text(add, encoding="utf-8")
        count += 1
    return count


def overlay_errors(name: str) -> list[str]:
    """verify 用：检查每个本地补丁都已落到目标。"""
    src = LOCAL / name
    if not src.is_dir():
        return []
    bad: list[str] = []
    for p in sorted(src.iterdir()):
        if not p.is_file() or p.suffix != ".md":
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        marker = next((line.strip() for line in text.splitlines() if line.strip()), "")
        if p.name.endswith(APPEND_SUFFIX):
            target = DEST / name / (p.name[: -len(APPEND_SUFFIX)] + ".md")
        else:
            target = DEST / name / p.name
        if not target.is_file():
            bad.append(f"{name}: 本地补丁目标缺失 {target.name}")
        elif marker and marker not in target.read_text(encoding="utf-8", errors="replace"):
            bad.append(f"{name}: 本地补丁未注入 {target.name}")
    return bad


def stage(force: bool) -> int:
    if not SRC.is_dir():
        print(f"[FAIL] 找不到上游目录：{SRC}", file=sys.stderr)
        return 1

    failures = 0
    for name in STAGE:
        src = SRC / name
        dst = DEST / name
        if not (src / "SKILL.md").is_file():
            print(f"[FAIL] {name}: 上游缺 SKILL.md")
            failures += 1
            continue
        if dst.exists():
            if not force:
                print(f"[SKIP] {name}: 已存在（--force 覆盖）")
                continue
            shutil.rmtree(dst)

        fields, body = parse_frontmatter((src / "SKILL.md").read_text(encoding="utf-8"))
        fields["name"] = name
        try:
            patched = build(name, fields, body)
        except ValueError as exc:
            print(f"[FAIL] {exc}")
            failures += 1
            continue

        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("payloads", "__pycache__", ".git"))
        (dst / "SKILL.md").write_text(patched, encoding="utf-8")
        added = apply_overlays(name, dst)
        raw = (src / "SKILL.md").stat().st_size
        thin_size = (dst / "SKILL.md").stat().st_size
        extra = sum(1 for _ in dst.glob("*.md")) - 1
        print(f"[ OK ] {name}: SKILL.md {raw/1024:.1f}KB -> {thin_size/1024:.1f}KB "
              f"(-{100 - 100*thin_size/raw:.0f}%) + {extra} 个 topic 文件"
              f"{f' + {added} 个本地补丁' if added else ''}")

    return 1 if failures else 0


def verify() -> int:
    bad = 0
    for name in STAGE:
        p = DEST / name / "SKILL.md"
        if not p.is_file():
            print(f"[FAIL] {name}: 未落盘")
            bad += 1
            continue
        text = p.read_text(encoding="utf-8")
        fields, _ = parse_frontmatter(text)
        checks = [
            (fields.get("name") == name, "name 与目录名一致"),
            (bool(fields.get("description")), "description 非空"),
            (set(fields) == set(KEEP_FIELDS), f"frontmatter 只含 {KEEP_FIELDS}（实际 {sorted(fields)}）"),
            (MARKER in text, "契约头存在"),
            (THIN_MARKER in text, "瘦身变换已应用（先跑 stage --force）"),
            ("## Prerequisites" not in text or PREREQ_SENTINEL in text,
             "Prerequisites 安装清单未折叠"),
        ]
        for ok, msg in checks:
            if not ok:
                print(f"[FAIL] {name}: {msg}")
                bad += 1
        for msg in overlay_errors(name):
            print(f"[FAIL] {msg}")
            bad += 1
    if not bad:
        print(f"[ OK ] {len(STAGE)} 个 vendor skill 全部通过校验")
    return 1 if bad else 0


def provenance() -> None:
    head = ROOT / "vendor" / "head.json"
    sha = date = "unknown"
    if head.is_file():
        try:
            data = json.loads(head.read_text(encoding="utf-8", errors="replace"))
            sha = data.get("sha", "unknown")
            date = data.get("commit", {}).get("committer", {}).get("date", "unknown")
        except json.JSONDecodeError:
            pass
    print(f"上游 commit: {sha}")
    print(f"上游时间   : {date}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["stage", "verify", "info"])
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    if args.action == "stage":
        return stage(args.force)
    if args.action == "verify":
        return verify()
    provenance()
    return 0


if __name__ == "__main__":
    sys.exit(main())
