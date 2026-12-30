#!/usr/bin/env python3
"""Exception human gate, drift detection, status rendering and happy path."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import events as events_mod  # noqa: E402
import factgraph  # noqa: E402
import lane_board  # noqa: E402
import lane_report  # noqa: E402
from ctf_scheduler import Scheduler  # noqa: E402


class FakeClock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class GateBoardCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.solves = self.root / "solves"
        self.solves.mkdir()
        self.solve = self.solves / "demo"
        for sub in ("state", "work/lane", "facts", "artifacts"):
            (self.solve / sub).mkdir(parents=True)
        (self.solve / "state" / "latest.md").write_text("# STATE\n", encoding="utf-8")
        (self.solve / "state" / "scope.md").write_text("- local only\n", encoding="utf-8")
        (self.solve / "facts" / "index.json").write_text('{"generated_at": "", "facts": []}', encoding="utf-8")
        (self.solve / "state" / "decisions.md").write_text("# decisions\n", encoding="utf-8")
        self._old_env = os.environ.get("CTF_SOLVES_ROOT")
        os.environ["CTF_SOLVES_ROOT"] = str(self.solves)
        self.clock = FakeClock()
        self.load = {"loadavg1": 0.1, "cpu_count": 8, "mem_total_kb": 1000, "mem_available_kb": 700}
        self.sched = Scheduler(
            self.root / "sched" / "state.json",
            config={"env_slots": 1},
            clock=self.clock,
            load_reader=lambda: dict(self.load),
        )
        self.lane = "demo-L1"
        lane_board.register(self.solve, self.lane, "env")

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("CTF_SOLVES_ROOT", None)
        else:
            os.environ["CTF_SOLVES_ROOT"] = self._old_env
        self._tmp.cleanup()

    def _add_fact(self, n: int) -> None:
        facts = []
        for i in range(1, n + 1):
            facts.append({"id": f"note-{i:03d}", "type": "note", "title": f"t{i}", "summary": "s", "status": "active"})
        (self.solve / "facts" / "index.json").write_text(
            __import__("json").dumps({"generated_at": "", "facts": facts}), encoding="utf-8"
        )

    def _add_events(self, count: int, *, prefix: str = "cmd", direction: str = "", error: str = "") -> None:
        for i in range(count):
            lane_report.append_event(
                self.solve,
                self.lane,
                phase="explore",
                message=f"step {i}",
                action=f"{prefix} {i}",
                direction=direction,
                error=error,
            )

    # ---- gate ---------------------------------------------------------

    def test_happy_path_never_opens_gate(self) -> None:
        self._add_events(2)
        lane_report.update_summary(self.solve, self.lane, last_summary="progress ok")
        report = lane_board.check_drift(self.solve, now="2026-01-01T00:00:00+00:00")
        self.assertEqual(report["actions"], [])
        evs, errs = events_mod.load_events(self.solve)
        self.assertEqual(errs, [])
        self.assertNotIn("human_gate_opened", [e["event"] for e in evs])
        self.assertFalse(lane_board.load_gates_state(self.solve)["gates"])

    def test_gate_open_dedupe_quota_and_events(self) -> None:
        r1 = self.sched.gate_open("demo", self.lane, trigger="stall", summary="stuck")
        self.assertTrue(r1["opened"])
        again = self.sched.gate_open("demo", self.lane, trigger="stall", summary="stuck")
        self.assertFalse(again["opened"])
        self.assertEqual(again["reason"], "already_open")
        # summary marks needs_human
        data = lane_board.load_summary_state(self.solve)
        self.assertTrue(data["lanes"][self.lane]["needs_human"])
        # quota default 1: after continue another system gate is rejected
        self.sched.gate_respond("demo", self.lane, "continue", note="go on")
        r2 = self.sched.gate_open("demo", self.lane, trigger="loop", summary="again")
        self.assertFalse(r2["opened"])
        self.assertEqual(r2["reason"], "quota_exceeded")
        # human initiated respond on another lane does not consume quota
        lane_board.register(self.solve, "demo-L2", "env")
        h = self.sched.gate_respond("demo", "demo-L2", "continue", note="manual poke", trigger="human_initiated")
        self.assertTrue(h["ok"])
        self.assertEqual(h["gate"]["trigger"], "human_initiated")
        evs, errs = events_mod.load_events(self.solve)
        self.assertEqual(errs, [])
        names = [e["event"] for e in evs]
        self.assertIn("human_gate_opened", names)
        self.assertIn("human_decision", names)

    def test_gate_abort_releases_token_and_marks_aborted(self) -> None:
        tok = self.sched.acquire("demo", "env", self.lane)
        self.assertTrue(tok["granted"])
        self.sched.gate_open("demo", self.lane, trigger="resource", summary="burning")
        res = self.sched.gate_respond("demo", self.lane, "abort", note="wrong path")
        self.assertTrue(res["ok"])
        self.assertEqual(res["lane"]["status"], "aborted")
        self.assertEqual(self.sched.active_tokens_for("demo"), [])
        self.assertIn("env_leases", self.sched.state)
        self.assertEqual(self.sched.state["env_leases"], {})
        evs, _ = events_mod.load_events(self.solve)
        names = [e["event"] for e in evs]
        self.assertIn("lane_aborted", names)
        self.assertIn("human_decision", names)
        decisions = (self.solve / "state" / "decisions.md").read_text(encoding="utf-8")
        self.assertIn("action=human_gate_abort", decisions)

    def test_gate_redirect_writes_steer_and_revision(self) -> None:
        res = self.sched.gate_respond(
            "demo", self.lane, "redirect", note="try SSTI in header instead", trigger="human_initiated"
        )
        self.assertTrue(res["ok"])
        steer = self.solve / "work" / "lane" / self.lane / "steer.md"
        self.assertTrue(steer.is_file())
        self.assertIn("try SSTI in header instead", steer.read_text(encoding="utf-8"))
        revisions = list((self.solve / "state").glob("revision-*.md"))
        self.assertEqual(len(revisions), 1)
        self.assertIn("try SSTI in header instead", revisions[0].read_text(encoding="utf-8"))
        self.assertEqual(res["lane"]["status"], "running")
        self.assertTrue(res["needs_acquire"])

    def test_gate_timeout_parks_and_releases_slot(self) -> None:
        tok = self.sched.acquire("demo", "env", self.lane)
        self.assertTrue(tok["granted"])
        self.sched.gate_open("demo", self.lane, trigger="stall", summary="stuck")
        self.clock.advance(16 * 60)
        applied = self.sched.gate_check_timeouts()
        self.assertEqual(len(applied), 1)
        self.assertEqual(applied[0]["status"], "timeout")
        self.assertEqual(applied[0]["decision"], "timeout_park")
        data = lane_board.load_summary_state(self.solve)
        self.assertEqual(data["lanes"][self.lane]["status"], "parked")
        self.assertFalse(data["lanes"][self.lane]["needs_human"])
        self.assertEqual(self.sched.active_tokens_for("demo"), [])
        evs, _ = events_mod.load_events(self.solve)
        self.assertIn("lane_parked", [e["event"] for e in evs])
        decisions = (self.solve / "state" / "decisions.md").read_text(encoding="utf-8")
        self.assertIn("action=gate_timeout", decisions)
        # human comes back -> continue -> needs re-acquire
        res = self.sched.gate_respond("demo", self.lane, "continue", note="resume")
        self.assertTrue(res["needs_acquire"])
        self.assertTrue(self.sched.acquire("demo", "env", self.lane)["granted"])

    # ---- drift --------------------------------------------------------

    def test_drift_stall_light_push_then_medium(self) -> None:
        self._add_events(5)
        r1 = lane_board.check_drift(self.solve, now="2026-01-01T00:00:00+00:00")
        self.assertEqual(r1["lanes"][self.lane]["level"], "light")
        self.assertEqual(r1["actions"][0]["action"], "light_push")
        self.assertTrue((self.solve / "work" / "lane" / self.lane / "push.md").is_file())
        # no new events -> waits, does not escalate or push again
        r2 = lane_board.check_drift(self.solve, now="2026-01-01T00:01:00+00:00")
        self.assertEqual(r2["lanes"][self.lane]["level"], "light")
        self.assertEqual(r2["lanes"][self.lane]["action"], "waiting")
        # one more step still no new fact -> medium, gate suggested
        self._add_events(1, prefix="next")
        r3 = lane_board.check_drift(self.solve, now="2026-01-01T00:02:00+00:00")
        self.assertEqual(r3["lanes"][self.lane]["level"], "medium")
        self.assertEqual(r3["actions"][0]["action"], "open_gate")
        push_lines = (self.solve / "work" / "lane" / self.lane / "push.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(push_lines), 1)
        # new fact resets everything
        self._add_fact(1)
        r4 = lane_board.check_drift(self.solve, now="2026-01-01T00:03:00+00:00")
        self.assertEqual(r4["lanes"][self.lane]["level"], "none")
        self.assertEqual(r4["actions"], [])

    def test_drift_loop_repeat_and_error_and_oscillation(self) -> None:
        lane_report.append_event(self.solve, self.lane, phase="explore", message="try", command="curl -s /?a=1")
        for _ in range(3):
            lane_report.append_event(self.solve, self.lane, phase="explore", message="try", command="curl  -s   /?a=1")
        r = lane_board.check_drift(self.solve, now="2026-01-01T00:00:00+00:00")
        self.assertIn("loop_repeat", r["lanes"][self.lane]["signals"])

        lane_board.register(self.solve, "demo-L2", "env")
        for _ in range(3):
            lane_report.append_event(
                self.solve, "demo-L2", phase="tool", message="err", action=f"run-{_}", error="timeout 123 on host"
            )
        r = lane_board.check_drift(self.solve, now="2026-01-01T00:00:00+00:00")
        self.assertIn("loop_error", r["lanes"]["demo-L2"]["signals"])

        lane_board.register(self.solve, "demo-L3", "env")
        for i in range(5):
            lane_report.append_event(
                self.solve, "demo-L3", phase="direction", message=f"d{i}", action=f"a{i}",
                direction="web" if i % 2 == 0 else "pwn",
            )
        r = lane_board.check_drift(self.solve, now="2026-01-01T00:00:00+00:00")
        self.assertIn("oscillation", r["lanes"]["demo-L3"]["signals"])

    def test_drift_confidence_and_resource(self) -> None:
        lane_report.update_summary(self.solve, self.lane, confidence="low")
        r = lane_board.check_drift(self.solve, now="2026-01-01T00:00:00+00:00")
        self.assertIn("confidence_low", r["lanes"][self.lane]["signals"])

        lane_board.register(self.solve, "demo-L2", "env")
        lane_report.update_summary(self.solve, "demo-L2", elapsed=10000)
        r = lane_board.check_drift(self.solve, now="2026-01-01T00:00:00+00:00")
        self.assertIn("resource", r["lanes"]["demo-L2"]["signals"])

    # ---- merge / render ----------------------------------------------

    def test_merge_render_bounded_and_deduped(self) -> None:
        lane_report.update_summary(
            self.solve, self.lane, status="running", last_summary="y" * 5000, elapsed=30
        )
        lines = lane_board.render(self.solve)
        self.assertEqual(len(lines), 1)
        self.assertIn(self.lane, lines[0])
        self.assertIn("elapsed=30s", lines[0])
        self.assertLess(len(lines[0]), 1200)
        # unchanged lane is not re-printed
        self.assertEqual(lane_board.render(self.solve), [])
        # changed summary prints again
        lane_report.update_summary(self.solve, self.lane, last_summary="new state")
        lines = lane_board.render(self.solve)
        self.assertEqual(len(lines), 1)
        self.assertIn("new state", lines[0])
        # progress.md merged with 30s throttle
        lane_report.append_event(self.solve, self.lane, phase="explore", message="same")
        lane_board.merge(self.solve)
        progress = (self.solve / "state" / "progress.md").read_text(encoding="utf-8")
        self.assertIn("same", progress)


if __name__ == "__main__":
    unittest.main()
