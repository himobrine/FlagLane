#!/usr/bin/env python3
"""Child-side lane reporting: summary/events/progress and path safety."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import lane_report  # noqa: E402


class LaneReportCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.solves = self.root / "solves"
        self.solve = self.solves / "demo"
        for sub in ("state", "work", "facts", "artifacts"):
            (self.solve / sub).mkdir(parents=True)
        (self.solve / "facts" / "index.json").write_text('{"facts": []}', encoding="utf-8")
        self._old_env = os.environ.get("CTF_SOLVES_ROOT")
        os.environ["CTF_SOLVES_ROOT"] = str(self.solves)

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("CTF_SOLVES_ROOT", None)
        else:
            os.environ["CTF_SOLVES_ROOT"] = self._old_env
        self._tmp.cleanup()

    def test_init_summary_truncation_and_events(self) -> None:
        data = lane_report.init_lane(self.solve, "demo-L1", resource_type="env")
        self.assertEqual(data["lane_id"], "demo-L1")
        self.assertEqual(data["status"], "running")
        self.assertTrue((self.solve / "work" / "lane" / "demo-L1" / "progress.md").is_file())

        long_text = "x" * 5000
        updated = lane_report.update_summary(
            self.solve, "demo-L1", last_summary=long_text, confidence="low", elapsed=42
        )
        self.assertTrue(updated["last_summary_truncated"])
        self.assertLessEqual(len(updated["last_summary"]), 801)
        self.assertTrue(updated["last_summary"].endswith("…"))
        self.assertEqual(updated["confidence"], "low")
        self.assertEqual(updated["elapsed"], 42)

        rec = lane_report.append_event(
            self.solve, "demo-L1", phase="explore", message="probe", action="curl /?x=1", error="boom 500"
        )
        self.assertEqual(rec["phase"], "explore")
        events = lane_report.read_events(self.solve, "demo-L1")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["action"], "curl /?x=1")

        lane_report.append_progress(self.solve, "demo-L1", "step detail")
        self.assertIn("step detail", (self.solve / "work" / "lane" / "demo-L1" / "progress.md").read_text(encoding="utf-8"))

    def test_invalid_lane_id_and_fields_rejected(self) -> None:
        for bad in ("../escape", "a/b", "", "x" * 65):
            with self.assertRaises(lane_report.LaneError):
                lane_report.validate_lane_id(bad)
        lane_report.init_lane(self.solve, "demo-L1")
        with self.assertRaises(lane_report.LaneError):
            lane_report.update_summary(self.solve, "demo-L1", status="weird")
        with self.assertRaises(lane_report.LaneError):
            lane_report.update_summary(self.solve, "demo-L1", confidence="certain")
        with self.assertRaises(lane_report.LaneError):
            lane_report.read_summary(self.solve, "missing-L9")

    def test_cli_roundtrip(self) -> None:
        import subprocess

        def run(*args):
            return subprocess.run(
                [sys.executable, str(SCRIPTS / "lane_report.py"), *map(str, args)],
                capture_output=True,
                text=True,
                cwd=str(ROOT),
            )

        p = run("init", "--solve", "demo", "--lane", "demo-L1", "--resource-type", "env")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p = run("summary", "--solve", "demo", "--lane", "demo-L1", "--status", "running",
                "--last-summary", "hello", "--confidence", "high")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p = run("event", "--solve", "demo", "--lane", "demo-L1", "--phase", "tool",
                "--message", "ran", "--action", "ls")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        data = json.loads((self.solve / "work" / "lane" / "demo-L1" / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(data["last_summary"], "hello")
        self.assertEqual(data["confidence"], "high")


if __name__ == "__main__":
    unittest.main()
