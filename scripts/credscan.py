#!/usr/bin/env python3
"""Scan solve records for suspected credentials.

The scanner is deliberately offline and stdlib-only. By default it scans the
human-facing record files (brief, journal, submission, facts, state, scripts)
and ignores the solve's own flag value so flag strings are never reported.

Usage:
    python3 scripts/credscan.py <solve> [--json]
    python3 scripts/credscan.py --file <path> [--json]

Exit code is 0 when clean, 1 when any finding is present.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ctf_common import resolve_solve  # noqa: E402

# (name, regex, severity) — severity "hard" blocks export, "warn" is suspicious.
PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("provider_api_key", re.compile(r"\bsk-(?:[A-Za-z0-9]+-)?[A-Za-z0-9_-]{16,}\b"), "hard"),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b"), "hard"),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "hard"),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "hard"),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "hard"),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{12,}\b"), "hard"),
    (
        "private_key",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
        "hard",
    ),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{16,}=*"), "hard"),
    (
        "credential_assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret(?:_key)?|access[_-]?token|auth[_-]?token|"
            r"password|passwd|pwd|cookie|session[_-]?id)\b\s*[:=]\s*[\"']?"
            r"([A-Za-z0-9_./+=~-]{12,})"
        ),
        "warn",
    ),
]

PLACEHOLDERS = (
    "example",
    "placeholder",
    "redacted",
    "changeme",
    "your_",
    "dummy",
    "xxxx",
    "todo",
    "****",
)

RECORD_GLOBS = (
    "00-brief.md",
    "journal.md",
    "submission.md",
    "facts/*.json",
    "state/*.md",
    "state/*.json",
    "scripts/*.py",
    "scripts/*.sh",
)


def _mask(value: str) -> str:
    value = value.strip()
    if len(value) <= 8:
        return value[:2] + "***"
    return value[:4] + "..." + value[-4:]


def _is_placeholder(value: str) -> bool:
    v = value.lower()
    if any(tok in v for tok in PLACEHOLDERS):
        return True
    if any(tok in v for tok in ("<", ">", "{", "}", "$", "...")):
        return True
    if set(v) <= set("._-*"):
        return True
    return False


def scan_text(text: str, source: str = "", ignore_values: tuple[str, ...] = ()) -> list[dict]:
    """Return findings for one text blob. Matching values are always masked."""
    cleaned = text
    for val in ignore_values:
        if val:
            cleaned = cleaned.replace(val, " " * len(val))
    findings: list[dict] = []
    for name, pattern, severity in PATTERNS:
        for m in pattern.finditer(cleaned):
            matched = m.group(1) if m.lastindex else m.group(0)
            if severity == "warn" and _is_placeholder(matched):
                continue
            line = cleaned.count("\n", 0, m.start()) + 1
            findings.append(
                {
                    "file": source,
                    "line": line,
                    "pattern": name,
                    "severity": severity,
                    "match": _mask(matched),
                }
            )
    return findings


def record_files(solve: Path) -> list[Path]:
    files: list[Path] = []
    seen: set[Path] = set()
    for pattern in RECORD_GLOBS:
        for path in sorted(solve.glob(pattern)):
            if path.is_file() and path not in seen:
                seen.add(path)
                files.append(path)
    return files


def flag_values(solve: Path) -> tuple[str, ...]:
    flag = solve / "flag.txt"
    if not flag.is_file():
        return ()
    text = flag.read_text(encoding="utf-8", errors="replace").strip()
    return (text,) if text else ()


def scan_solve(solve: Path) -> list[dict]:
    solve = Path(solve)
    ignore = flag_values(solve)
    findings: list[dict] = []
    for path in record_files(solve):
        rel = str(path.relative_to(solve))
        text = path.read_text(encoding="utf-8", errors="replace")
        findings.extend(scan_text(text, source=rel, ignore_values=ignore))
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="scan solve records for suspected credentials")
    ap.add_argument("solve", nargs="?")
    ap.add_argument("--file", action="append", help="scan an explicit file instead of a solve")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    targets: list[tuple[str, str, tuple[str, ...]]] = []
    if args.file:
        for raw in args.file:
            p = Path(raw).expanduser().resolve()
            if not p.is_file():
                print(f"[FAIL] 文件不存在：{p}", file=sys.stderr)
                return 2
            targets.append((str(p), p.read_text(encoding="utf-8", errors="replace"), ()))
    elif args.solve:
        solve = resolve_solve(args.solve)
        if not solve.is_dir():
            print(f"[FAIL] 目录不存在：{solve}", file=sys.stderr)
            return 2
        for path in record_files(solve):
            rel = str(path.relative_to(solve))
            targets.append(
                (
                    rel,
                    path.read_text(encoding="utf-8", errors="replace"),
                    flag_values(solve),
                )
            )
    else:
        ap.error("provide <solve> or --file")

    findings: list[dict] = []
    for source, text, ignore in targets:
        findings.extend(scan_text(text, source=source, ignore_values=ignore))

    if args.json:
        print(json.dumps(findings, ensure_ascii=False, indent=2))
    elif not findings:
        print("[ OK ] no suspected credentials")
    else:
        for f in findings:
            print(
                f"[{f['severity'].upper():4}] {f['file']}:{f['line']} "
                f"{f['pattern']} ({f['match']})"
            )
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
