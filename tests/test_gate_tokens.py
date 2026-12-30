#!/usr/bin/env python3
"""Gate tokens: env slots, attachment load gate, recovery, throttling."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from ctf_scheduler import Scheduler  # noqa: E402


class FakeClock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class GateCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.solves = self.root / "solves"
        self.solves.mkdir()
        self._old_env = os.environ.get("CTF_SOLVES_ROOT")
        os.environ["CTF_SOLVES_ROOT"] = str(self.solves)
        self.clock = FakeClock()
        self.load = {"loadavg1": 0.2, "cpu_count": 8, "mem_total_kb": 1000, "mem_available_kb": 700}
        self.sched = Scheduler(
            self.root / "sched" / "state.json",
            config={"env_slots": 1, "max_lanes_total": 4, "max_hypothesis_lanes": 3},
            clock=self.clock,
            load_reader=lambda: dict(self.load),
        )
        for name in ("alpha", "beta", "gamma"):
            for sub in ("state", "work", "facts", "artifacts"):
                (self.solves / name / sub).mkdir(parents=True)
            (self.solves / name / "state" / "latest.md").write_text("# STATE\n", encoding="utf-8")
            (self.solves / name / "facts" / "index.json").write_text('{"facts": []}', encoding="utf-8")

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("CTF_SOLVES_ROOT", None)
        else:
            os.environ["CTF_SOLVES_ROOT"] = self._old_env
        self._tmp.cleanup()

    def test_env_slot_is_per_solve_and_shared_inside(self) -> None:
        r1 = self.sched.acquire("alpha", "env", "alpha-L1")
        self.assertTrue(r1["granted"])
        # same solve second lane shares the slot
        r2 = self.sched.acquire("alpha", "env", "alpha-L2")
        self.assertTrue(r2["granted"], r2)
        self.assertEqual(len(self.sched.state["env_leases"]["alpha"]), 2)
        # different solve needs another slot (env_slots=1)
        r3 = self.sched.acquire("beta", "env", "beta-L1")
        self.assertFalse(r3["granted"])
        self.assertEqual(r3["wait_reason"], "env_slots_full")
        # releasing one alpha lane keeps the slot occupied
        self.sched.release(r1["token_id"])
        self.assertFalse(self.sched.acquire("beta", "env", "beta-L1")["granted"])
        # releasing the last alpha lane frees the slot
        self.sched.release(r2["token_id"])
        r4 = self.sched.acquire("beta", "env", "beta-L1")
        self.assertTrue(r4["granted"], r4)

    def test_env_slots_two_allows_two_problems(self) -> None:
        self.sched.cfg["env_slots"] = 2
        self.assertTrue(self.sched.acquire("alpha", "env", "alpha-L1")["granted"])
        self.assertTrue(self.sched.acquire("beta", "env", "beta-L1")["granted"])
        r = self.sched.acquire("gamma", "env", "gamma-L1")
        self.assertFalse(r["granted"])
        self.assertEqual(r["wait_reason"], "env_slots_full")

    def test_attachment_load_gate_and_hysteresis(self) -> None:
        ok = self.sched.acquire("alpha", "attachment", "alpha-L1")
        self.assertTrue(ok["granted"], ok)
        # high memory blocks new attachment lanes
        self.load.update({"mem_available_kb": 100})  # 90% used
        self.clock.advance(10)
        blocked = self.sched.acquire("beta", "attachment", "beta-L1")
        self.assertFalse(blocked["granted"])
        self.assertEqual(blocked["wait_reason"], "load_high")
        # load drops but still inside cooldown -> still blocked
        self.load.update({"mem_available_kb": 700})
        self.clock.advance(10)
        still = self.sched.acquire("beta", "attachment", "beta-L1")
        self.assertFalse(still["granted"])
        # after cooldown + fresh low samples -> granted
        self.clock.advance(40)
        recovered = self.sched.acquire("beta", "attachment", "beta-L1")
        self.assertTrue(recovered["granted"], recovered)

    def test_attachment_resume_requires_margin(self) -> None:
        self.load.update({"mem_available_kb": 100})  # 90%
        self.clock.advance(10)
        self.assertFalse(self.sched.acquire("alpha", "attachment", "alpha-L1")["granted"])
        # drop to 78% (below 80 threshold, but not below 80-10=70 margin)
        self.load.update({"mem_available_kb": 220})
        self.clock.advance(40)
        self.assertFalse(self.sched.acquire("alpha", "attachment", "alpha-L1")["granted"])
        self.load.update({"mem_available_kb": 700})  # 30%
        self.clock.advance(40)
        self.assertTrue(self.sched.acquire("alpha", "attachment", "alpha-L1")["granted"])

    def test_max_lanes_and_hypothesis_cap(self) -> None:
        self.sched.cfg["max_lanes_total"] = 2
        self.sched.cfg["max_hypothesis_lanes"] = 1
        a = self.sched.acquire("alpha", "env", "alpha-L1", kind="hypothesis")
        self.assertTrue(a["granted"])
        b = self.sched.acquire("alpha", "env", "alpha-L2", kind="hypothesis")
        self.assertFalse(b["granted"])
        self.assertEqual(b["wait_reason"], "max_hypothesis")
        c = self.sched.acquire("alpha", "env", "alpha-L2", kind="tool")
        self.assertTrue(c["granted"])
        d = self.sched.acquire("alpha", "env", "alpha-L3", kind="tool")
        self.assertFalse(d["granted"])
        self.assertEqual(d["wait_reason"], "max_lanes")

    def test_renew_and_ttl_expiry(self) -> None:
        self.sched.cfg["lane_ttl_min"] = 1
        r = self.sched.acquire("alpha", "env", "alpha-L1")
        self.assertTrue(r["granted"])
        self.clock.advance(50)
        self.assertTrue(self.sched.renew(r["token_id"])["renewed"])
        self.clock.advance(50)
        # 100s since grant, but renewed at 50 -> still valid until 110
        self.assertEqual(len(self.sched.active_tokens_for("alpha")), 1)
        self.clock.advance(20)
        self.assertEqual(len(self.sched.active_tokens_for("alpha")), 0)
        # expired token frees the env slot
        self.assertTrue(self.sched.acquire("beta", "env", "beta-L1")["granted"])

    def test_model_throttle_caps_parallelism(self) -> None:
        self.sched.model_pool.candidates = [{"id": "m1"}]
        self.sched.model_pool.mark_rate_limited("m1", now=self.clock(), retry_after=30)
        r1 = self.sched.acquire("alpha", "attachment", "alpha-L1")
        self.assertTrue(r1["granted"])
        r2 = self.sched.acquire("alpha", "attachment", "alpha-L2", kind="tool")
        self.assertFalse(r2["granted"])
        self.assertEqual(r2["wait_reason"], "throttled")
        self.clock.advance(31)
        self.sched.model_pool.mark_success("m1")
        self.assertTrue(self.sched.acquire("alpha", "attachment", "alpha-L2", kind="tool")["granted"])

    def test_attachment_quota_is_independent_from_env_max_lanes(self) -> None:
        self.sched.cfg["env_slots"] = 4
        self.sched.cfg["max_lanes_total"] = 4
        self.sched.cfg["attachment_slots"] = 2
        # fill all four normal lane slots with env lanes (same solve shares env slot)
        for i in range(1, 5):
            r = self.sched.acquire("alpha", "env", f"alpha-L{i}", kind="tool")
            self.assertTrue(r["granted"], r)
        # a fifth env lane is blocked by max_lanes_total
        blocked_env = self.sched.acquire("beta", "env", "beta-L1", kind="tool")
        self.assertFalse(blocked_env["granted"])
        self.assertEqual(blocked_env["wait_reason"], "max_lanes")
        # attachment lanes have their own quota and are not blocked by max_lanes_total
        a1 = self.sched.acquire("beta", "attachment", "beta-L1", kind="tool")
        a2 = self.sched.acquire("gamma", "attachment", "gamma-L1", kind="tool")
        self.assertTrue(a1["granted"], a1)
        self.assertTrue(a2["granted"], a2)
        a3 = self.sched.acquire("gamma", "attachment", "gamma-L2", kind="tool")
        self.assertFalse(a3["granted"])
        self.assertEqual(a3["wait_reason"], "attachment_slots_full")
        # attachment lanes do not consume normal lane slots
        self.sched.release(a1["token_id"])
        self.assertFalse(self.sched.acquire("beta", "env", "beta-L2", kind="tool")["granted"])


if __name__ == "__main__":
    unittest.main()
