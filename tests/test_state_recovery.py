#!/usr/bin/env python3
"""State recovery: token/slot persistence, expiry, v1 migration, task gate."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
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


class FakeHandle:
    def __init__(self, task_id: str):
        self.task_id = task_id
        self.pid = 4242
        self.rc = None
        self.stopped = False


class FakeRunner:
    def __init__(self):
        self.handles = {}
        self.started = []

    def start(self, task, command, log_path):
        h = FakeHandle(task["id"])
        self.handles[task["id"]] = h
        self.started.append(task["id"])
        return h

    def poll(self, handle):
        return handle.rc

    def stop(self, handle):
        handle.stopped = True

    def cleanup(self, handle):
        pass


class RecoveryCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.solves = self.root / "solves"
        self.solves.mkdir()
        self._old_env = os.environ.get("CTF_SOLVES_ROOT")
        os.environ["CTF_SOLVES_ROOT"] = str(self.solves)
        for name in ("alpha", "beta"):
            for sub in ("state", "work", "facts"):
                (self.solves / name / sub).mkdir(parents=True)
            (self.solves / name / "state" / "latest.md").write_text("# STATE\n", encoding="utf-8")
            (self.solves / name / "state" / "decisions.md").write_text("# decisions\n", encoding="utf-8")
            (self.solves / name / "facts" / "index.json").write_text('{"facts": []}', encoding="utf-8")
        self.clock = FakeClock()
        self.state_path = self.root / "sched" / "state.json"
        self.load = {"loadavg1": 0.1, "cpu_count": 8, "mem_total_kb": 1000, "mem_available_kb": 700}

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("CTF_SOLVES_ROOT", None)
        else:
            os.environ["CTF_SOLVES_ROOT"] = self._old_env
        self._tmp.cleanup()

    def _sched(self, **cfg):
        return Scheduler(
            self.state_path,
            config={"env_slots": 1, **cfg},
            clock=self.clock,
            load_reader=lambda: dict(self.load),
        )

    def test_tokens_and_env_slot_survive_restart(self) -> None:
        s1 = self._sched()
        tok = s1.acquire("alpha", "env", "alpha-L1")
        self.assertTrue(tok["granted"])
        s2 = self._sched()
        self.assertEqual(len(s2.active_tokens_for("alpha")), 1)
        self.assertEqual(s2.state["env_leases"].get("alpha"), ["alpha-L1"])
        denied = s2.acquire("beta", "env", "beta-L1")
        self.assertFalse(denied["granted"])
        self.assertEqual(denied["wait_reason"], "env_slots_full")

    def test_expiry_reclaims_token_and_slot(self) -> None:
        old = self._sched(lane_ttl_min=1)
        self.assertTrue(old.acquire("alpha", "env", "alpha-L1")["granted"])
        self.clock.advance(61)
        new = self._sched(lane_ttl_min=1)
        self.assertEqual(new.active_tokens_for("alpha"), [])
        self.assertEqual(new.state["env_leases"], {})
        self.assertTrue(new.acquire("beta", "env", "beta-L1")["granted"])

    def test_v1_state_migrates(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        v1 = {
            "version": 1,
            "next_id": 2,
            "tasks": [
                {
                    "id": "t-0001", "task_id": "t-0001", "solve": "alpha", "solve_dir": str(self.solves / "alpha"),
                    "direction": "web", "kind": "hypothesis", "lane": 1, "hypothesis": "", "command": "true",
                    "timeout_seconds": 60, "priority": 0, "model": None, "max_retries": 0, "attempts": 0,
                    "status": "queued", "reason": None, "pid": None, "returncode": None, "log": None,
                    "created_at": "2026-01-01T00:00:00+00:00", "started_at": None, "started_epoch": None,
                    "ended_at": None, "cooldown_until": None,
                }
            ],
        }
        self.state_path.write_text(json.dumps(v1), encoding="utf-8")
        sched = self._sched()
        self.assertEqual(sched.state["version"], 2)
        self.assertEqual(len(sched.state["tasks"]), 1)
        self.assertEqual(sched.state["tokens"], [])
        self.assertEqual(sched.state["gates"], [])

    def test_open_gate_survives_restart_and_times_out(self) -> None:
        s1 = self._sched()
        self.assertTrue(s1.gate_open("alpha", "alpha-L1", trigger="stall", summary="x")["opened"])
        self.clock.advance(16 * 60)
        s2 = self._sched()
        applied = s2.gate_check_timeouts()
        self.assertEqual(len(applied), 1)
        self.assertEqual(applied[0]["status"], "timeout")

    def test_scheduler_task_with_resource_type_uses_gate(self) -> None:
        sched = self._sched()
        runner = FakeRunner()
        sched.runner = runner
        t1 = sched.enqueue("alpha", "web", solve_dir=str(self.solves / "alpha"), command="true",
                           max_retries=0, resource_type="env", lane=1)
        t2 = sched.enqueue("beta", "web", solve_dir=str(self.solves / "beta"), command="true",
                           max_retries=0, resource_type="env", lane=1)
        sched.tick()
        self.assertEqual(t1["status"], "running")
        self.assertIsNotNone(t1.get("token_id"))
        self.assertEqual(t2["status"], "queued")
        self.assertEqual(t2.get("reason"), "env_slots_full")
        self.assertEqual(len(sched.state["tokens"]), 1)
        # finish t1 -> token released -> t2 starts next tick
        runner.handles[t1["id"]].rc = 0
        sched.tick()
        self.assertEqual(t1["status"], "done")
        self.assertEqual(len(sched.state["tokens"]), 1)  # t2 acquired in the same tick
        self.assertEqual(t2["status"], "running")
        self.assertEqual(sched.state["tokens"][0]["solve"], "beta")

    def test_legacy_tasks_without_resource_type_unchanged(self) -> None:
        sched = self._sched()
        runner = FakeRunner()
        sched.runner = runner
        t1 = sched.enqueue("alpha", "web", solve_dir=str(self.solves / "alpha"), command="true", max_retries=0)
        sched.tick()
        self.assertEqual(t1["status"], "running")
        self.assertEqual(sched.state["tokens"], [])
        runner.handles[t1["id"]].rc = 0
        sched.tick()
        self.assertEqual(t1["status"], "done")


if __name__ == "__main__":
    unittest.main()
