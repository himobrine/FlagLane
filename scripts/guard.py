#!/usr/bin/env python3
"""Credential path guard shared by local helpers / tool wrappers.

Denies reading or editing credential-bearing files at the wrapper layer, in
addition to OpenCode permissions deny rules.

Usage:
    python3 scripts/guard.py check <path>
"""
from __future__ import annotations

import argparse
import fnmatch
import sys
from pathlib import Path

DENY_BASENAME_PATTERNS = (
    ".env",
    ".env.*",
    "auth.json",
    "service.json",
    "*.enc.json",
    ".vanguard-ctf-vault.key",
    "credentials.json",
)

ALLOW_BASENAME_PATTERNS = (
    ".env.example",
    ".env.sample",
    ".env.template",
)


def is_denied(path: str | Path) -> bool:
    """Return True when path looks like a credential-bearing file."""
    p = Path(path)
    name = p.name
    if any(fnmatch.fnmatch(name, pat) for pat in ALLOW_BASENAME_PATTERNS):
        return False
    if any(fnmatch.fnmatch(name, pat) for pat in DENY_BASENAME_PATTERNS):
        return True
    # credential directories (any file inside is denied)
    parts = set(p.parts)
    if parts & {".ssh", ".aws", ".gnupg"}:
        return True
    return False


def assert_allowed(path: str | Path) -> Path:
    p = Path(path).expanduser().resolve()
    if is_denied(p) or is_denied(path):
        raise PermissionError(f"credential path denied: {p}")
    return p


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="credential path guard")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check")
    p.add_argument("path")
    args = ap.parse_args(argv)
    if args.cmd == "check":
        if is_denied(args.path):
            print(f"[DENY] {args.path}")
            return 1
        print(f"[ OK ] {args.path}")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
