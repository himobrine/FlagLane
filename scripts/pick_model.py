#!/usr/bin/env python3
"""Recommend a fast/deep model pair from the local opencode server.

Usage:
    python3 scripts/pick_model.py [provider] [--json]

opencode 2.x removed `opencode models --verbose`; this script reads
`opencode api GET /api/model` instead and falls back to the 1.x verbose dump.
The script never guesses: if it cannot read a variants list, it prints what it
saw and exits non-zero, so the caller can fall back to manual selection.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys


def run(argv: list[str]) -> str:
    exe = shutil.which("opencode")
    if not exe:
        print("[FAIL] 找不到 opencode 可执行文件", file=sys.stderr)
        sys.exit(2)
    proc = subprocess.run([exe, *argv], capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stderr.strip() or "opencode 返回非零退出码", file=sys.stderr)
        sys.exit(2)
    return proc.stdout


def parse_verbose(output: str) -> list[dict]:
    """Split the 1.x verbose dump into model id + JSON payload pairs."""
    models: list[dict] = []
    current: str | None = None
    buf: list[str] = []
    depth = 0

    def flush() -> None:
        if current and buf:
            try:
                data = json.loads("\n".join(buf))
            except json.JSONDecodeError:
                return
            data["_ref"] = current
            models.append(data)

    for line in output.splitlines():
        stripped = line.strip()
        if depth == 0 and stripped and "/" in stripped and not stripped.startswith(("{", "}", "[")):
            flush()
            current, buf, depth = stripped, [], 0
            continue
        if current is None:
            continue
        buf.append(line)
        depth += line.count("{") - line.count("}")
        if depth == 0 and buf and "{" in "".join(buf):
            flush()
            current, buf = None, []
    flush()
    return models


def load_v2() -> list[dict]:
    """Read models from the 2.x HTTP API (variants come as a list)."""
    payload = json.loads(run(["api", "GET", "/api/model"]))
    out: list[dict] = []
    for item in payload.get("data", []):
        provider = item.get("providerID", "")
        model = item.get("modelID") or item.get("id")
        raw = item.get("variants") or []
        variants = {
            v.get("id"): v.get("settings", {}) if isinstance(v, dict) else {}
            for v in raw
        }
        variants = {k: v for k, v in variants.items() if k}
        if not provider or not model or not variants:
            continue
        out.append(
            {
                "_ref": f"{provider}/{model}",
                "variants": variants,
                "limit": item.get("limit", {}),
                "status": item.get("status", "active"),
                "type": item.get("type", "chat"),
                "cost": item.get("cost", []),
            }
        )
    return out


def load_models(provider: str) -> list[dict]:
    """Prefer the 2.x API; fall back to the 1.x verbose dump."""
    try:
        models = load_v2()
        if models:
            return models
    except (subprocess.SubprocessError, json.JSONDecodeError):
        pass
    argv = ["models", "--verbose"] + ([provider] if provider else [])
    return parse_verbose(run(argv))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("provider", nargs="?", default="")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    models = [
        m
        for m in load_models(args.provider)
        if m.get("variants")
        and m.get("type", "chat") == "chat"
        and m.get("status", "active") == "active"
        and (not args.provider or args.provider.lower() in m.get("_ref", "").lower())
    ]

    if not models:
        print("[FAIL] 没有读到任何带 variants 的模型。手动用 `opencode models` 选一个，"
              "并在 AGENTS.md 里记下快/慢档。", file=sys.stderr)
        return 1

    def score(m: dict) -> tuple[int, int, int]:
        ref = m.get("_ref", "").lower()
        return (
            int("opencode" in ref),
            int("deepseek" in ref),
            len(m["variants"]),
        )

    models.sort(key=score, reverse=True)
    best = models[0]
    variants = list(best["variants"].keys())

    result = {
        "model": best.get("_ref"),
        "fast": variants[0],
        "deep": variants[-1],
        "all_variants": variants,
        "context": best.get("limit", {}).get("context"),
        "notes": "fast=最低档，deep=最高档；若最低档仍会思考，见 PRD §6.2 自定义关闭档",
    }

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"推荐模型：{result['model']}")
        print(f"  快档：#{result['fast']}")
        print(f"  慢档：#{result['deep']}")
        print(f"  全部档位：{', '.join(variants)}")
        print("\n把这两行写进 AGENTS.md 和 env-report.md，然后运行：")
        print(f"  opencode run --model {result['model']}#{result['fast']} \"...\"")
    return 0


if __name__ == "__main__":
    sys.exit(main())
