#!/usr/bin/env python3
"""Deterministic wait/retry policy for transient platform failures.

Rules (shared by the NSSCTF submission state machine):

* The first submission is not a retry; at most 5 retries follow it.
* Without an explicit platform wait, local backoff is 5, 10, 20, 40, 60
  seconds (exponential, capped at 60 seconds per wait).
* If the platform page/response states a concrete wait (for example
  "请等待 37 秒", "1 分 20 秒后重试", "Retry-After: 90"), that wait wins
  and is not capped by the local 60-second limit.

Only transient failures should reach this module. Explicit rejections,
captcha, login failures and wrong flag responses must not be retried.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

MAX_RETRIES = 5
BACKOFF_BASE_SECONDS = 5.0
BACKOFF_MAX_SECONDS = 60.0

TRANSIENT_KINDS = ("timeout", "rate_limit", "server_error", "network")
WAIT_SOURCES = ("gradient", "platform")


def backoff_seconds(
    retry_number: int,
    *,
    base_seconds: float = BACKOFF_BASE_SECONDS,
    max_seconds: float = BACKOFF_MAX_SECONDS,
) -> float:
    """Return the local backoff for retry 1..5 (or any positive retry)."""
    n = max(1, int(retry_number))
    return float(min(float(base_seconds) * (2 ** (n - 1)), float(max_seconds)))


def plan_retry(
    retry_number: int,
    *,
    platform_wait: float | None = None,
    base_seconds: float = BACKOFF_BASE_SECONDS,
    max_seconds: float = BACKOFF_MAX_SECONDS,
) -> tuple[float, str]:
    """Return (delay_seconds, source) for the next retry."""
    if platform_wait is not None:
        return max(0.0, float(platform_wait)), "platform"
    return backoff_seconds(retry_number, base_seconds=base_seconds, max_seconds=max_seconds), "gradient"


def _parse_clock(text: str) -> float | None:
    """Parse a simple mm:ss retry countdown when it clearly denotes a wait."""
    m = re.search(r"(?:等待|稍等|重试|冷却|wait|retry)[^\d]{0,12}(\d{1,2}):(\d{2})", text, re.IGNORECASE)
    if not m:
        return None
    return float(int(m.group(1)) * 60 + int(m.group(2)))


def _parse_http_date(value: str, now: float) -> float | None:
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0.0, dt.timestamp() - now)


def parse_platform_wait(text: str | None, *, now: float | None = None) -> float | None:
    """Extract a concrete platform wait in seconds from visible text.

    Supports Chinese seconds/minutes ("37 秒", "1 分 20 秒", "2 分钟"),
    simple English forms ("retry after 30 seconds") and HTTP Retry-After
    numeric/date values. Returns None when no explicit wait is present.
    """
    if text is None:
        return None
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return max(0.0, float(text))
    raw = str(text).strip()
    if not raw:
        return None
    current = now if now is not None else datetime.now(timezone.utc).timestamp()

    # HTTP Retry-After header/field, numeric or HTTP-date.
    m = re.search(r"retry-after\s*[:=]\s*([^\s,;]+)", raw, re.IGNORECASE)
    if m:
        value = m.group(1).strip().strip('"\'')
        try:
            return max(0.0, float(value))
        except ValueError:
            parsed = _parse_http_date(value, current)
            if parsed is not None:
                return parsed

    # "1 分 20 秒" / "1分钟20秒" / "2 分钟"
    m = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:分钟|分)\s*(?:(\d+(?:\.\d+)?)\s*(?:秒钟|秒)?)?",
        raw,
    )
    if m:
        minutes = float(m.group(1))
        seconds = float(m.group(2)) if m.group(2) else 0.0
        return max(0.0, minutes * 60.0 + seconds)

    # "请等待 37 秒" / "37 秒后重试" / "冷却 45s"
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:秒钟|秒|seconds?|secs?|s\b)", raw, re.IGNORECASE)
    if m:
        return max(0.0, float(m.group(1)))

    # "retry after 30" (bare number with an explicit English wait verb)
    m = re.search(r"(?:retry\s+after|wait|cooldown)\s*[:=]?\s*(\d+(?:\.\d+)?)\b", raw, re.IGNORECASE)
    if m:
        return max(0.0, float(m.group(1)))

    return _parse_clock(raw)


def normalize_kind(kind: str | None) -> str:
    value = str(kind or "timeout").strip().lower().replace("-", "_")
    aliases = {
        "timeout_error": "timeout",
        "timed_out": "timeout",
        "rate_limited": "rate_limit",
        "429": "rate_limit",
        "http_5xx": "server_error",
        "5xx": "server_error",
        "server": "server_error",
        "connection": "network",
        "unknown": "timeout",
    }
    value = aliases.get(value, value)
    return value if value in TRANSIENT_KINDS else "timeout"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="retry wait policy helper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--retry", type=int, required=True, help="1-based retry number")
    p.add_argument("--text", default="", help="platform page text")
    p.add_argument("--wait-seconds", type=float, default=None)
    p.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "plan":
        platform_wait = args.wait_seconds
        if platform_wait is None:
            platform_wait = parse_platform_wait(args.text)
        delay, source = plan_retry(args.retry, platform_wait=platform_wait)
        out = {
            "retry_number": max(1, int(args.retry)),
            "attempt_number": max(1, int(args.retry)) + 1,
            "wait_seconds": delay,
            "wait_source": source,
        }
        if args.json:
            print(json.dumps(out, ensure_ascii=False))
        else:
            print(
                f"retry={out['retry_number']} attempt={out['attempt_number']} "
                f"wait_seconds={delay:g} source={source}"
            )
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
