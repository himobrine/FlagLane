#!/usr/bin/env python3
"""Reconstruct a solve decision chain from state/events.jsonl and facts.

Usage:
    python3 scripts/replay.py <solve> [--json] [--out report.md]
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import events  # noqa: E402


if __name__ == "__main__":
    sys.exit(events.main(["replay", *sys.argv[1:]]))
