#!/usr/bin/env python3
"""校验 ctf-2dcode skill 自身：frontmatter、链接、脚本可编译，可选跑自检。

用法：
  python3 scripts/check_skill.py [--run]
"""
import argparse
import os
import py_compile
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def parse_frontmatter(text):
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    meta = {}
    for line in text[3:end].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta


def check_links(text):
    bad = []
    for m in re.finditer(r"\[[^\]]*\]\(([^)]+)\)", text):
        target = m.group(1).split("#", 1)[0]
        if not target or target.startswith(("http://", "https://", "mailto:")):
            continue
        if not os.path.exists(os.path.join(ROOT, target)):
            bad.append(target)
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true", help="同时跑 scripts/selftest.py")
    args = ap.parse_args()

    errors = []
    skill_md = os.path.join(ROOT, "SKILL.md")
    if not os.path.exists(skill_md):
        print("[FAIL] SKILL.md missing")
        return 1
    text = open(skill_md, encoding="utf-8").read()
    meta = parse_frontmatter(text)

    name = meta.get("name", "")
    desc = meta.get("description", "")
    if name != os.path.basename(ROOT):
        errors.append(f"frontmatter name={name!r} != dir={os.path.basename(ROOT)!r}")
    if len(desc) < 50:
        errors.append(f"description too short ({len(desc)} chars)")
    if not desc:
        errors.append("description missing")

    bad = check_links(text)
    if bad:
        errors.append(f"broken links: {bad}")

    scripts_dir = os.path.join(ROOT, "scripts")
    py_files = sorted(f for f in os.listdir(scripts_dir) if f.endswith(".py"))
    for f in py_files:
        try:
            py_compile.compile(os.path.join(scripts_dir, f), doraise=True)
        except Exception as e:
            errors.append(f"{f}: {e}")

    if errors:
        for e in errors:
            print("[FAIL]", e)
        return 1
    print(f"[OK  ] frontmatter: {name}")
    print(f"[OK  ] links: {len(re.findall(r'\[[^\]]*\]\(([^)]+)\)', text))} checked")
    print(f"[OK  ] scripts: {len(py_files)} compiled")

    if args.run:
        rc = subprocess.call([sys.executable, os.path.join(scripts_dir, "selftest.py")])
        if rc != 0:
            print("[FAIL] selftest")
            return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())