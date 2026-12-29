#!/usr/bin/env python3
"""Endpoint probe, 429 cooldown parsing, and candidate model selection.

No third-party dependencies. The scheduler can inject a fake clock/http_get in
tests; the CLI performs a real lightweight GET against an OpenAI-compatible
/models endpoint.

Usage:
    python3 scripts/model_probe.py probe --base-url https://api.example.com/v1 \
        --api-key-env DEEPSEEK_API_KEY [--timeout 10]
    python3 scripts/model_probe.py next [--exclude provider/model]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ctf_common import load_config  # noqa: E402

DEFAULT_PROBE = {
    "candidates": [],
    "cooldown_base_seconds": 60,
    "cooldown_max_seconds": 900,
    "timeout_seconds": 10,
}


def parse_retry_after(value: str | int | float | None, now: float | None = None) -> float | None:
    """Return retry delay in seconds from an HTTP Retry-After header value."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    text = str(value).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    current = now if now is not None else time.time()
    return max(0.0, dt.timestamp() - current)


def default_http_get(url: str, headers: dict[str, str], timeout: float):
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, dict(resp.headers.items())


def probe_endpoint(
    base_url: str,
    api_key: str | None = None,
    timeout: float = 10,
    http_get=None,
    now: float | None = None,
) -> dict:
    """Probe {base_url}/models. Returns a result dict; never includes the key."""
    if not base_url:
        return {"ok": False, "status": None, "retry_after": None, "error": "missing base_url"}
    url = base_url.rstrip("/") + "/models"
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    getter = http_get or default_http_get
    try:
        status, resp_headers = getter(url, headers, timeout)
    except urllib.error.HTTPError as exc:
        headers = dict(exc.headers.items()) if getattr(exc, "headers", None) else {}
        retry = parse_retry_after(
            headers.get("Retry-After") or headers.get("retry-after"), now=now
        )
        return {
            "ok": False,
            "status": exc.code,
            "retry_after": retry,
            "error": f"http {exc.code}",
        }
    except Exception as exc:  # network errors, timeouts, TLS, etc.
        return {"ok": False, "status": None, "retry_after": None, "error": str(exc)}

    normalized = {str(k).lower(): v for k, v in (resp_headers or {}).items()}
    retry = parse_retry_after(normalized.get("retry-after"), now=now)
    if isinstance(status, int) and 200 <= status < 300:
        return {"ok": True, "status": status, "retry_after": retry, "error": None}
    if status == 429:
        return {"ok": False, "status": status, "retry_after": retry, "error": "rate limited"}
    return {"ok": False, "status": status, "retry_after": retry, "error": f"http {status}"}


class ModelPool:
    """Candidate models with per-candidate cooldown/backoff state."""

    def __init__(
        self,
        candidates,
        cooldown_base_seconds: float = 60,
        cooldown_max_seconds: float = 900,
    ):
        self.candidates = [self._normalize(c) for c in (candidates or [])]
        self.cooldown_base_seconds = float(cooldown_base_seconds)
        self.cooldown_max_seconds = float(cooldown_max_seconds)
        self.cooldowns: dict[str, dict] = {}

    @staticmethod
    def _normalize(item) -> dict:
        if isinstance(item, str):
            return {"id": item}
        if isinstance(item, dict):
            out = dict(item)
            cid = out.get("id") or out.get("model") or out.get("ref")
            if not cid:
                raise ValueError("model candidate needs id/model/ref")
            out["id"] = str(cid)
            return out
        raise ValueError(f"invalid model candidate: {item!r}")

    @classmethod
    def from_config(cls, cfg: dict | None = None) -> "ModelPool":
        cfg = {**DEFAULT_PROBE, **(cfg or {})}
        return cls(
            cfg.get("candidates") or [],
            cooldown_base_seconds=cfg.get("cooldown_base_seconds", 60),
            cooldown_max_seconds=cfg.get("cooldown_max_seconds", 900),
        )

    def ids(self) -> list[str]:
        return [c["id"] for c in self.candidates]

    def is_available(self, cid: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        entry = self.cooldowns.get(cid)
        return not entry or float(entry.get("until", 0)) <= now

    def mark_rate_limited(
        self,
        cid: str,
        now: float | None = None,
        retry_after: float | None = None,
    ) -> float:
        now = time.time() if now is None else float(now)
        prev = self.cooldowns.get(cid, {})
        strikes = int(prev.get("strikes", 0)) + 1
        if retry_after is not None:
            delay = max(0.0, float(retry_after))
        else:
            delay = min(
                self.cooldown_base_seconds * (2 ** (strikes - 1)),
                self.cooldown_max_seconds,
            )
        until = now + delay
        self.cooldowns[cid] = {"until": until, "strikes": strikes, "delay": delay}
        return until

    def mark_success(self, cid: str) -> None:
        self.cooldowns.pop(cid, None)

    def next_available(self, now: float | None = None, exclude=()) -> str | None:
        now = time.time() if now is None else now
        blocked = set(exclude or ())
        for c in self.candidates:
            cid = c["id"]
            if cid in blocked:
                continue
            if self.is_available(cid, now):
                return cid
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="model endpoint probe and failover")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe")
    p.add_argument("--base-url", required=True)
    p.add_argument("--api-key-env", default="DEEPSEEK_API_KEY")
    p.add_argument("--timeout", type=float, default=10.0)

    p = sub.add_parser("next")
    p.add_argument("--exclude", action="append", default=[])

    args = ap.parse_args(argv)
    if args.cmd == "probe":
        key = os.environ.get(args.api_key_env) if args.api_key_env else None
        result = probe_endpoint(args.base_url, api_key=key, timeout=args.timeout)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("ok") else 1

    cfg = load_config().get("model_probe", {})
    pool = ModelPool.from_config(cfg)
    cid = pool.next_available(exclude=args.exclude)
    if not cid:
        print("[FAIL] no available model candidate", file=sys.stderr)
        return 1
    print(cid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
