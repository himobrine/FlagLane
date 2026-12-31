#!/usr/bin/env python3
"""Speed observability: time axis, session analyzer, scheduler timings, drift signals."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import analyze_session  # noqa: E402
import lane_board  # noqa: E402
import lane_report  # noqa: E402
import time_axis  # noqa: E402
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
        self.handles: dict[str, FakeHandle] = {}
        self.started: list[str] = []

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


class TestTimeAxis(unittest.TestCase):
    def test_wall_blocked_queue_exec(self) -> None:
        events = [
            {"ts": "2026-12-30T00:00:00+00:00", "event": "queue_enter", "payload": {"task": "t1"}},
            {"ts": "2026-12-30T00:00:10+00:00", "event": "lane_start", "payload": {"task": "t1"}},
            {"ts": "2026-12-30T00:00:30+00:00", "event": "gate_wait_start", "payload": {"lane_id": "L1", "wait_reason": "load_high"}},
            {"ts": "2026-12-30T00:01:10+00:00", "event": "gate_wait_end", "payload": {"lane_id": "L1", "wait_seconds": 40}},
            {"ts": "2026-12-30T00:02:10+00:00", "event": "tool_done", "payload": {"task": "t1"}},
        ]
        res = time_axis.summarize_events(events)
        self.assertEqual(res["wall_seconds"], 130.0)
        self.assertEqual(res["blocked_seconds"], 40.0)
        self.assertEqual(res["queue_seconds"], 10.0)
        self.assertEqual(res["exec_seconds"], 120.0)
        self.assertEqual(res["effective_seconds"], 90.0)
        self.assertEqual(res["waits"][0]["reason"], "load_high")
        self.assertEqual(res["waits"][0]["seconds"], 40.0)

    def test_legacy_gate_waiting_and_cooldown(self) -> None:
        events = [
            {"ts": "2026-12-30T00:00:00+00:00", "event": "gate_waiting", "payload": {"lane_id": "L1", "wait_reason": "max_lanes"}},
            {"ts": "2026-12-30T00:01:00+00:00", "event": "gate_granted", "payload": {"lane_id": "L1"}},
            {"ts": "2026-12-30T00:02:00+00:00", "event": "rate_limit", "payload": {"cooldown_seconds": 30}},
        ]
        res = time_axis.summarize_events(events)
        self.assertEqual(res["blocked_seconds"], 90.0)
        self.assertEqual(res["effective_seconds"], 30.0)

    def test_task_times_open_stages(self) -> None:
        task = {
            "created_epoch": 100.0, "stage": "blocked", "stage_since": 160.0,
            "queued_seconds": 10.0, "blocked_seconds": 20.0, "exec_seconds": 5.0,
        }
        res = time_axis.task_times(task, 200.0)
        self.assertEqual(res["wall_seconds"], 100.0)
        self.assertEqual(res["queued_seconds"], 10.0)
        self.assertEqual(res["blocked_seconds"], 60.0)
        self.assertEqual(res["exec_seconds"], 5.0)
        self.assertEqual(res["effective_seconds"], 40.0)


class TestAnalyzeSession(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = self.root / "opencode.db"
        self.solves = self.root / "solves"
        (self.solves / "demo" / "state").mkdir(parents=True)
        self.base = int(datetime(2026, 12, 30, 12, 0).timestamp() * 1000)
        self._make_db()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_db(self) -> None:
        con = sqlite3.connect(self.db)
        con.executescript(
            """
            create table session_v2 (
              id text primary key, parent_id text, agent text, slug text, title text,
              time_created integer, time_updated integer, time_busy integer, time_idle integer
            );
            create table session_message (
              session_id text, seq integer, type text, time_created integer, data text
            );
            create table session_part (
              session_id text, ordinal integer, type text, call_id text,
              time_created integer, time_updated integer, data text
            );
            """
        )
        b = self.base
        con.execute(
            "insert into session_v2 values (?,?,?,?,?,?,?,?,?)",
            ("lead", None, "ctf-leader", "lead", "demo leader", b, b + 400000, b, b + 400000),
        )
        con.execute(
            "insert into session_v2 values (?,?,?,?,?,?,?,?,?)",
            ("child-old", "lead", "ctf-web", "old", "old child", b + 1000, b + 200000, b, b),
        )
        con.execute(
            "insert into session_v2 values (?,?,?,?,?,?,?,?,?)",
            ("child-new", "lead", "ctf-pwn", "new", "new child", b + 1000, b + 300000, b, b),
        )
        # leader tool parts: next actions after children finish
        for ordinal, tc in ((1, b + 110000), (2, b + 200000)):
            data = {"type": "tool", "id": f"lead-{ordinal}", "name": "execute",
                    "state": {"status": "completed", "input": {"code": "x"}}}
            con.execute(
                "insert into session_part values (?,?,?,?,?,?,?)",
                ("lead", ordinal, "tool", f"lead-{ordinal}", tc, tc + 100, json.dumps(data)),
            )
        # old child: tools inside session_message.content
        tools = [
            ("read", {"path": "solves/demo/state/latest.md"}, b + 2000, b + 3000),
            ("read", {"path": "solves/demo/state/latest.md"}, b + 4000, b + 5000),
            ("read", {"path": "solves/demo/state/latest.md"}, b + 65000, b + 66000),
            ("shell", {"command": "python3 scripts/lane_report.py summary --solve demo --lane L1 --last-summary x --status running"},
             b + 70000, b + 71000),
        ]
        content = [
            {"type": "tool", "id": f"c1-{i}", "name": name,
             "state": {"status": "completed", "input": inp},
             "time": {"created": tc, "completed": done}}
            for i, (name, inp, tc, done) in enumerate(tools, 1)
        ]
        con.execute(
            "insert into session_message values (?,?,?,?,?)",
            ("child-old", 1, "assistant", b + 72000,
             json.dumps({"type": "assistant", "content": content})),
        )
        # new child: tools inside session_part
        new_tools = [
            ("shell", {"command": "ls"}, b + 5000, b + 6000),
            ("shell", {"command": "lane_report.py event --solve demo --lane L2"}, b + 130000, b + 131000),
        ]
        for ordinal, (name, inp, tc, done) in enumerate(new_tools, 1):
            data = {"type": "tool", "id": f"c2-{ordinal}", "name": name,
                    "state": {"status": "completed", "input": inp}}
            con.execute(
                "insert into session_part values (?,?,?,?,?,?,?)",
                ("child-new", ordinal, "tool", f"c2-{ordinal}", tc, done, json.dumps(data)),
            )
        # minimal solve events + decisions for H1/H5
        (self.solves / "demo" / "state" / "events.jsonl").write_text(
            "\n".join([
                json.dumps({"ts": "2026-12-30T08:00:00-05:00", "task_id": "demo", "event": "init",
                            "actor": "leader", "payload": {}, "status": "ok"}),
                json.dumps({"ts": "2026-12-30T08:01:00-05:00", "task_id": "demo", "event": "gate_waiting",
                            "actor": "scheduler", "payload": {"lane_id": "L1", "wait_reason": "load_high"}, "status": "error"}),
                json.dumps({"ts": "2026-12-30T08:02:00-05:00", "task_id": "demo", "event": "gate_granted",
                            "actor": "scheduler", "payload": {"lane_id": "L1"}, "status": "ok"}),
                json.dumps({"ts": "2026-12-30T08:03:00-05:00", "task_id": "demo", "event": "gate_released",
                            "actor": "scheduler", "payload": {"lane_id": "L1"}, "status": "ok"}),
            ]) + "\n",
            encoding="utf-8",
        )
        (self.solves / "demo" / "state" / "decisions.md").write_text(
            "# decisions\n"
            "- 2026-12-30T08:00:00-05:00 t+0m action=start\n"
            "- 2026-12-30T08:30:00-05:00 t+5m action=park\n",
            encoding="utf-8",
        )
        con.commit()
        con.close()

    def test_db_analysis_cli(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "analyze_session.py"), "--db", str(self.db),
             "--since", "2026-12-26", "--solves-root", str(self.solves), "--json"],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["session_counts"]["total"], 3)
        self.assertEqual(data["session_counts"]["leaders"], 1)
        self.assertEqual(data["session_counts"]["children"], 2)
        self.assertEqual(data["h2"]["pairs"], 2)
        self.assertGreaterEqual(data["h2"]["stats"]["median"], 30)
        self.assertEqual(data["h3"]["count_over_threshold"], 2)
        self.assertEqual(data["h3"]["children_with_report"], 2)
        self.assertEqual(data["repeats"]["sessions_with_reread_ge3"], 1)
        self.assertEqual(data["solves"]["gate_waits"]["count"], 1)
        self.assertEqual(data["solves"]["gate_waits"]["stats"]["max"], 60.0)
        self.assertEqual(data["solves"]["decisions"]["divergent"], 1)
        self.assertEqual(data["hypotheses"]["H1"]["verdict"], "证实")
        self.assertEqual(data["hypotheses"]["H2"]["verdict"], "证实")
        self.assertEqual(data["hypotheses"]["H3"]["verdict"], "证实")
        self.assertEqual(data["hypotheses"]["H5"]["verdict"], "证实")

    def test_export_input(self) -> None:
        payload = {
            "info": {"id": "exp-1", "agent": "ctf-web", "title": "exported",
                     "time": {"created": self.base, "updated": self.base + 30000}},
            "messages": [
                {"type": "user", "time": {"created": self.base}, "text": "go"},
                {"type": "assistant", "time": {"created": self.base + 1000},
                 "content": [
                     {"type": "tool", "id": "e1", "name": "shell", "state": {"input": {"command": "ls"}},
                      "time": {"created": self.base + 2000, "completed": self.base + 3000}},
                     {"type": "tool", "id": "e2", "name": "shell", "state": {"input": {"command": "pwd"}},
                      "time": {"created": self.base + 65000, "completed": self.base + 66000}},
                 ]},
            ],
        }
        export_file = self.root / "export.json"
        export_file.write_text(json.dumps(payload), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "analyze_session.py"), "--export", str(export_file),
             "--no-db", "--no-solves", "--json"],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["session_counts"]["total"], 1)
        self.assertEqual(data["tool_calls"], 2)
        self.assertEqual(data["h3"]["gaps"], 1)
        self.assertGreater(data["h3"]["stats"]["max"], 60)

    def test_markdown_render(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "analyze_session.py"), "--db", str(self.db),
             "--since", "2026-12-26", "--solves-root", str(self.solves)],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("# FlagLane 速度偏盲会话诊断", proc.stdout)
        self.assertIn("H1–H5 判定", proc.stdout)
        self.assertIn("H2 leader 决策间隔", proc.stdout)


class TestSchedulerObservability(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.solves = self.root / "solves"
        self.solves.mkdir()
        self.solve = self.solves / "demo"
        for sub in ("state", "work", "facts", "artifacts"):
            (self.solve / sub).mkdir(parents=True)
        (self.solve / "state" / "decisions.md").write_text("# decisions\n", encoding="utf-8")
        self._old = os.environ.get("CTF_SOLVES_ROOT")
        os.environ["CTF_SOLVES_ROOT"] = str(self.solves)
        self.clock = FakeClock()
        self.runner = FakeRunner()
        self.load = {"loadavg1": 0.1, "cpu_count": 8, "mem_total_kb": 1000, "mem_available_kb": 700}
        self.sched = Scheduler(
            self.root / "sched" / "state.json",
            config={"env_slots": 2, "max_lanes_total": 1},
            runner=self.runner, clock=self.clock, load_reader=lambda: dict(self.load),
        )

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("CTF_SOLVES_ROOT", None)
        else:
            os.environ["CTF_SOLVES_ROOT"] = self._old
        self._tmp.cleanup()

    def test_task_timings_history_and_decisions(self) -> None:
        task = self.sched.enqueue("demo", "web", solve_dir=str(self.solve),
                                  command="true", max_retries=0)
        self.clock.advance(3)
        self.sched.tick()
        self.assertEqual(task["status"], "running")
        self.assertEqual(task["queued_seconds"], 3.0)
        self.clock.advance(5)
        self.runner.handles[task["id"]].rc = 0
        self.sched.tick()
        self.assertEqual(task["status"], "done")
        self.assertAlmostEqual(task["exec_seconds"], 5.0, places=3)
        self.assertAlmostEqual(task["blocked_seconds"], 0.0, places=3)
        decisions = (self.solve / "state" / "decisions.md").read_text(encoding="utf-8")
        self.assertIn("t_wall=+0m", decisions)
        self.assertIn("t_exec=+0m", decisions)
        self.assertIn("blocked=0s", decisions)
        events = [json.loads(x)["event"] for x in
                  (self.solve / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        for name in ("queue_enter", "queue_leave", "lane_start", "tool_done"):
            self.assertIn(name, events)
        history = self.sched.history_path.read_text(encoding="utf-8").splitlines()
        hnames = [json.loads(x)["event"] for x in history]
        self.assertIn("queue_enter", hnames)
        self.assertIn("lane_start", hnames)
        self.assertIn("tool_done", hnames)

    def test_gate_wait_first_at_and_wait_seconds(self) -> None:
        a = self.sched.acquire("demo", "env", "demo-L1")
        self.assertTrue(a["granted"])
        denied = self.sched.acquire("demo", "env", "demo-L2")
        self.assertFalse(denied["granted"])
        first = self.sched.state["waiting"][0]["first_at"]
        self.clock.advance(7)
        again = self.sched.acquire("demo", "env", "demo-L2")
        self.assertFalse(again["granted"])
        self.assertEqual(self.sched.state["waiting"][0]["first_at"], first)
        waited = self.sched.state["waiting"][0]
        self.assertGreaterEqual(waited["last_at"], waited["first_at"])
        self.sched.release(a["token_id"])
        granted = self.sched.acquire("demo", "env", "demo-L2")
        self.assertTrue(granted["granted"])
        token = [t for t in self.sched.state["tokens"] if t["token_id"] == granted["token_id"]][0]
        self.assertAlmostEqual(token["wait_seconds"], 7.0, delta=0.01)
        evs = [json.loads(x) for x in
               (self.solve / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        names = [e["event"] for e in evs]
        self.assertIn("gate_wait_start", names)
        self.assertIn("gate_wait_end", names)
        end = [e for e in evs if e["event"] == "gate_wait_end"][0]
        self.assertAlmostEqual(end["payload"]["wait_seconds"], 7.0, delta=0.01)
        # renew is observable
        self.clock.advance(2)
        self.sched.renew(granted["token_id"])
        names = [json.loads(x)["event"] for x in
                 (self.solve / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertIn("token_renewed", names)

    def test_rate_limit_cooldown_tracked_as_blocked(self) -> None:
        sched = Scheduler(
            self.root / "sched2" / "state.json",
            config={"cooldown_seconds": 10, "max_retries": 1},
            runner=self.runner, clock=self.clock, load_reader=lambda: dict(self.load),
        )
        task = sched.enqueue("demo", "web", solve_dir=str(self.solve), command="run",
                             timeout_seconds=60, max_retries=1)
        sched.tick()
        self.runner.handles[task["id"]].rc = 429
        self.clock.advance(4)
        sched.tick()
        self.assertEqual(task["status"], "cooldown")
        self.assertEqual(task["stage"], "blocked")
        self.assertAlmostEqual(task["exec_seconds"], 4.0, places=3)
        self.clock.advance(11)
        sched.tick()
        self.assertEqual(task["status"], "running")
        self.assertGreaterEqual(task["blocked_seconds"], 10.0)
        evs = [json.loads(x)["event"] for x in
               (self.solve / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertIn("cooldown_start", evs)
        self.assertIn("cooldown_end", evs)


class TestDriftSpeedSignals(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.solves = self.root / "solves"
        self.solve = self.solves / "demo"
        for sub in ("state", "work/lane", "facts", "artifacts"):
            (self.solve / sub).mkdir(parents=True)
        (self.solve / "state" / "latest.md").write_text("# STATE\n", encoding="utf-8")
        (self.solve / "state" / "scope.md").write_text("- local\n", encoding="utf-8")
        (self.solve / "state" / "decisions.md").write_text("# decisions\n", encoding="utf-8")
        (self.solve / "facts" / "index.json").write_text('{"facts": []}', encoding="utf-8")
        self._old = os.environ.get("CTF_SOLVES_ROOT")
        os.environ["CTF_SOLVES_ROOT"] = str(self.solves)
        self.lane = "demo-L1"
        lane_board.register(self.solve, self.lane, "env")

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("CTF_SOLVES_ROOT", None)
        else:
            os.environ["CTF_SOLVES_ROOT"] = self._old
        self._tmp.cleanup()

    def test_missing_report_silent_lane_and_reread(self) -> None:
        summary_path = lane_report.summary_path(self.solve, self.lane)
        data = json.loads(summary_path.read_text(encoding="utf-8"))
        data["updated_at"] = "2026-01-01T00:00:00+00:00"
        data["started_at"] = "2026-01-01T00:00:00+00:00"
        summary_path.write_text(json.dumps(data), encoding="utf-8")
        old = datetime(2026, 1, 1, 0, 0).timestamp()
        for i in range(3):
            lane_report.append_event(
                self.solve, self.lane, phase="explore", message="read state",
                action="read solves/demo/state/latest.md", ts=old + i * 10,
            )
        report = lane_board.check_drift(self.solve, now="2026-01-01T00:10:00+00:00")
        signals = report["lanes"][self.lane]["signals"]
        self.assertIn("missing_report", signals)
        self.assertIn("silent_lane", signals)
        self.assertIn("reread_state", signals)


if __name__ == "__main__":
    unittest.main()
