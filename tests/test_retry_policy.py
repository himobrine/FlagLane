#!/usr/bin/env python3
"""Tests for the deterministic timeout/backoff policy."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import retry_policy  # noqa: E402


class RetryPolicyCase(unittest.TestCase):
    def test_gradient_is_five_then_capped_at_sixty(self) -> None:
        self.assertEqual(
            [retry_policy.backoff_seconds(i) for i in range(1, 7)],
            [5.0, 10.0, 20.0, 40.0, 60.0, 60.0],
        )
        self.assertEqual(retry_policy.MAX_RETRIES, 5)
        self.assertEqual(retry_policy.backoff_seconds(1, base_seconds=2, max_seconds=10), 2.0)
        self.assertEqual(retry_policy.backoff_seconds(4, base_seconds=2, max_seconds=10), 10.0)

    def test_plan_uses_platform_wait_without_local_cap(self) -> None:
        self.assertEqual(retry_policy.plan_retry(1), (5.0, "gradient"))
        self.assertEqual(retry_policy.plan_retry(5), (60.0, "gradient"))
        self.assertEqual(retry_policy.plan_retry(1, platform_wait=37), (37.0, "platform"))
        self.assertEqual(retry_policy.plan_retry(1, platform_wait=180), (180.0, "platform"))
        self.assertEqual(retry_policy.plan_retry(1, platform_wait=0), (0.0, "platform"))

    def test_parse_chinese_and_english_waits(self) -> None:
        cases = {
            "操作频繁，请等待 37 秒后重试": 37.0,
            "请等待 1 分 20 秒": 80.0,
            "还需等待 2 分钟": 120.0,
            "请 45s 后再试": 45.0,
            "Retry-After: 90": 90.0,
            "retry after 30 seconds": 30.0,
            "请等待 00:37": 37.0,
            "timeout while waiting for selector": None,
            "请求超时": None,
            "请稍后重试": None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(retry_policy.parse_platform_wait(text), expected)

    def test_kind_normalization_only_transient(self) -> None:
        self.assertEqual(retry_policy.normalize_kind("429"), "rate_limit")
        self.assertEqual(retry_policy.normalize_kind("rate_limited"), "rate_limit")
        self.assertEqual(retry_policy.normalize_kind("5xx"), "server_error")
        self.assertEqual(retry_policy.normalize_kind("network"), "network")
        self.assertEqual(retry_policy.normalize_kind("unknown"), "timeout")
        self.assertEqual(retry_policy.normalize_kind("rejected"), "timeout")


if __name__ == "__main__":
    unittest.main()
