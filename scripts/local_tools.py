#!/usr/bin/env python3
"""Deterministic local helpers so trivial operations avoid LLM round-trips.

Usage:
    python3 scripts/local_tools.py sha256 <file>
    python3 scripts/local_tools.py md5 <file>
    python3 scripts/local_tools.py fingerprint <file>
    python3 scripts/local_tools.py b64e <text>
    python3 scripts/local_tools.py b64d <text>
    python3 scripts/local_tools.py hexe <text>
    python3 scripts/local_tools.py hexd <text>
    python3 scripts/local_tools.py regex --pattern <re> <file> [--json]
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from guard import assert_allowed  # noqa: E402


def _safe_file(path: str | Path) -> Path:
    return assert_allowed(path)


def sha256_file(path: Path) -> str:
    path = _safe_file(path)
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def md5_file(path: Path) -> str:
    path = _safe_file(path)
    h = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fingerprint(path: Path) -> dict:
    path = _safe_file(path)
    return {"path": str(path), "size": path.stat().st_size, "sha256": sha256_file(path)}


def b64e(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def b64d(text: str) -> str:
    return base64.b64decode(text.encode("ascii")).decode("utf-8", errors="replace")


def hexe(text: str) -> str:
    return text.encode("utf-8").hex()


def hexd(text: str) -> str:
    return bytes.fromhex(text.strip()).decode("utf-8", errors="replace")


def regex_find(text: str, pattern: str) -> list[dict]:
    rx = re.compile(pattern)
    return [
        {"match": m.group(0), "start": m.start(), "end": m.end(), "groups": list(m.groups())}
        for m in rx.finditer(text)
    ]


def _read_text(path: str) -> str:
    p = _safe_file(path)
    return p.read_text(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="local deterministic CTF helpers")
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name in ("sha256", "md5", "fingerprint"):
        p = sub.add_parser(name)
        p.add_argument("file")

    for name in ("b64e", "b64d", "hexe", "hexd"):
        p = sub.add_parser(name)
        p.add_argument("text")

    p = sub.add_parser("regex")
    p.add_argument("--pattern", required=True)
    p.add_argument("file")
    p.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "sha256":
            print(sha256_file(_safe_file(args.file)))
        elif args.cmd == "md5":
            print(md5_file(_safe_file(args.file)))
        elif args.cmd == "fingerprint":
            print(json.dumps(fingerprint(_safe_file(args.file)), ensure_ascii=False))
        elif args.cmd == "b64e":
            print(b64e(args.text))
        elif args.cmd == "b64d":
            print(b64d(args.text))
        elif args.cmd == "hexe":
            print(hexe(args.text))
        elif args.cmd == "hexd":
            print(hexd(args.text))
        elif args.cmd == "regex":
            hits = regex_find(_read_text(args.file), args.pattern)
            if args.json:
                print(json.dumps(hits, ensure_ascii=False, indent=2))
            else:
                for h in hits:
                    print(h["match"])
    except (OSError, ValueError, re.error, UnicodeDecodeError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
