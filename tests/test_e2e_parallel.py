#!/usr/bin/env python3
"""End-to-end CLI flow: env slot gate, drift push -> gate redirect, attachment happy path."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


def copy_scripts(dest: Path) -> Path:
    scripts = dest / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for path in SCRIPTS.glob("*.py"):
        shutil.copy2(path, scripts / path.name)
    for path in SCRIPTS.glob("*.sh"):
        shutil.copy2(path, scripts / path.name)
    platforms = SCRIPTS / "platforms"
    if platforms.is_dir():
        shutil.copytree(
            platforms,
            scripts / "platforms",
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    return scripts


class E2EParallel(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.scripts = copy_scripts(self.repo)
        self.solves = self.repo / "solves"
        self.solves.mkdir(parents=True)
        self.state = self.root / "scheduler" / "state.json"
        self.env = dict(os.environ)
        self.env["CTF_SOLVES_ROOT"] = str(self.solves)
        self.env["CTF_SCHEDULER_STATE"] = str(self.state)
        load_file = self.root / "load.json"
        load_file.write_text(json.dumps({
            "loadavg1": 0.1, "cpu_count": 8, "mem_total_kb": 1000, "mem_available_kb": 700,
        }), encoding="utf-8")
        self.env["CTF_SYSLOAD_FILE"] = str(load_file)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_cli(self, script: str, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(self.scripts / script), *map(str, args)],
            capture_output=True,
            text=True,
            cwd=str(cwd or self.root),
            env=self.env,
        )

    def jrun(self, script: str, *args: str) -> dict:
        proc = self.run_cli(script, *args)
        self.assertEqual(proc.returncode, 0, f"{script} {args}\n{proc.stdout}\n{proc.stderr}")
        return json.loads(proc.stdout)

    def test_env_gate_drift_gate_redirect_and_happy_path(self) -> None:
        for name, rt in (("Alpha", "env"), ("Beta", "env"), ("Gamma", "attachment")):
            proc = self.run_cli("new_solve.py", name, "--category", "web", "--resource-type", rt)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        # Alpha acquires the only env slot; Beta waits
        a = self.jrun("ctf_scheduler.py", "acquire", "--solve", "Alpha", "--resource-type", "env", "--lane-id", "Alpha-L1")
        self.assertTrue(a["granted"])
        b = self.jrun("ctf_scheduler.py", "acquire", "--solve", "Beta", "--resource-type", "env", "--lane-id", "Beta-L1")
        self.assertFalse(b["granted"])
        self.assertEqual(b["wait_reason"], "env_slots_full")

        # register Alpha lane and produce stall evidence (5 distinct steps, no FACT)
        reg = self.jrun("lane_board.py", "register", "--solve", "Alpha", "--lane", "Alpha-L1",
                        "--resource-type", "env", "--token", a["token_id"])
        self.assertEqual(reg["lane_id"], "Alpha-L1")
        for i in range(5):
            ev = self.run_cli("lane_report.py", "event", "--solve", "Alpha", "--lane", "Alpha-L1",
                              "--phase", "explore", "--message", f"step {i}", "--action", f"probe-{i}")
            self.assertEqual(ev.returncode, 0, ev.stdout + ev.stderr)

        drift = self.jrun("lane_board.py", "check-drift", "--solve", "Alpha")
        alpha_action = [x for x in drift["actions"] if x["lane_id"] == "Alpha-L1"]
        self.assertEqual(alpha_action[0]["action"], "light_push")
        self.assertTrue((self.solves / "Alpha" / "work" / "lane" / "Alpha-L1" / "push.md").is_file())

        # one more stuck step -> medium -> open gate
        self.run_cli("lane_report.py", "event", "--solve", "Alpha", "--lane", "Alpha-L1",
                     "--phase", "explore", "--message", "step 5", "--action", "probe-5")
        drift = self.jrun("lane_board.py", "check-drift", "--solve", "Alpha")
        self.assertEqual(drift["lanes"]["Alpha-L1"]["level"], "medium")
        opened = self.jrun("ctf_scheduler.py", "gate", "open", "--solve", "Alpha",
                           "--lane", "Alpha-L1", "--trigger", "stall", "--summary", "stuck")
        self.assertTrue(opened["opened"])

        # human redirects -> steer.md + revision, lane needs re-acquire
        resp = self.jrun("ctf_scheduler.py", "gate", "respond", "--solve", "Alpha",
                         "--lane", "Alpha-L1", "--decision", "redirect", "--note", "try /api instead")
        self.assertTrue(resp["ok"])
        self.assertIn("try /api instead", (self.solves / "Alpha" / "work" / "lane" / "Alpha-L1" / "steer.md").read_text(encoding="utf-8"))
        self.assertTrue(list((self.solves / "Alpha" / "state").glob("revision-*.md")))

        # release Alpha token -> Beta env slot granted
        rel = self.run_cli("ctf_scheduler.py", "release", "--token", a["token_id"], "--reason", "redirect")
        self.assertEqual(rel.returncode, 0, rel.stdout + rel.stderr)
        b2 = self.jrun("ctf_scheduler.py", "acquire", "--solve", "Beta", "--resource-type", "env", "--lane-id", "Beta-L1")
        self.assertTrue(b2["granted"], b2)

        # Gamma attachment happy path: zero human_gate_opened events
        g = self.jrun("ctf_scheduler.py", "acquire", "--solve", "Gamma", "--resource-type", "attachment",
                      "--lane-id", "Gamma-L1", "--kind", "tool")
        self.assertTrue(g["granted"])
        self.jrun("lane_board.py", "register", "--solve", "Gamma", "--lane", "Gamma-L1",
                  "--resource-type", "attachment", "--token", g["token_id"])
        for i in range(2):
            self.run_cli("lane_report.py", "event", "--solve", "Gamma", "--lane", "Gamma-L1",
                         "--phase", "tool", "--message", f"ok {i}", "--action", f"run-{i}")
        self.jrun("lane_report.py", "summary", "--solve", "Gamma", "--lane", "Gamma-L1",
                  "--status", "running", "--last-summary", "normal progress", "--confidence", "high")
        self.assertEqual(self.jrun("lane_board.py", "check-drift", "--solve", "Gamma")["actions"], [])
        lines = self.run_cli("lane_board.py", "render", "--solve", "Gamma")
        self.assertEqual(lines.returncode, 0, lines.stdout + lines.stderr)
        self.assertIn("[Gamma-L1]", lines.stdout)
        evs = [json.loads(x) for x in (self.solves / "Gamma" / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertNotIn("human_gate_opened", [e["event"] for e in evs])

        # scheduler status view + persisted state
        status = self.run_cli("ctf_scheduler.py", "status", "--json")
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        payload = json.loads(status.stdout)
        self.assertEqual(len(payload["tokens"]), 2)  # Beta env + Gamma attachment
        gates = self.jrun("ctf_scheduler.py", "gate", "list")
        self.assertTrue(any(g["decision"] == "redirect" for g in gates["gates"]))
        self.assertTrue((self.solves / "Alpha" / "state" / "gates.json").is_file())
        decisions = (self.solves / "Alpha" / "state" / "decisions.md").read_text(encoding="utf-8")
        self.assertIn("human_gate_redirect", decisions)


if __name__ == "__main__":
    unittest.main()
