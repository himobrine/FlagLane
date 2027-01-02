#!/usr/bin/env python3
"""Human-verification pause flow: gate trigger, reports, drift skip, mission contract."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import ctf_common  # noqa: E402
import events as events_mod  # noqa: E402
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


class HumanVerifyCase(unittest.TestCase):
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
        (self.solve / "state" / "decisions.md").write_text("# decisions\n", encoding="utf-8")
        (self.solve / "facts" / "index.json").write_text(
            '{"generated_at": "", "facts": []}', encoding="utf-8"
        )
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

    def test_human_verify_gate_repeatable_no_quota_no_timeout(self) -> None:
        g1 = self.sched.gate_open(
            "demo", self.lane, trigger="human_verify",
            summary="需要完成滑块验证", url="https://example.test/challenge",
        )
        self.assertTrue(g1["opened"])
        gate = g1["gate"]
        self.assertEqual(gate["trigger"], "human_verify")
        self.assertFalse(gate["quota_counted"])
        self.assertIsNone(gate["timeout_at"])
        self.assertEqual(gate["url"], "https://example.test/challenge")
        self.assertTrue(lane_board.load_summary_state(self.solve)["lanes"][self.lane]["needs_human"])

        # second lane can also pause for human verification despite max_per_problem=1
        lane_board.register(self.solve, "demo-L2", "env")
        g2 = self.sched.gate_open(
            "demo", "demo-L2", trigger="human_verify", summary="2FA", url="https://example.test/login"
        )
        self.assertTrue(g2["opened"])

        # no automatic timeout park even after a long wait
        self.sched.gate_check_timeouts("demo", now=1000.0 + 86400)
        gates = {g["gate_id"]: g for g in self.sched.gate_list("demo")}
        self.assertEqual(gates[gate["gate_id"]]["status"], "open")
        state = lane_board.load_summary_state(self.solve)["lanes"]
        self.assertNotEqual(state[self.lane]["status"], "parked")

        # human confirms -> leader resumes with continue
        res = self.sched.gate_respond(
            "demo", self.lane, "continue", note="人工验证完成", trigger="human_verify"
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["lane"]["status"], "running")
        self.assertEqual(res["gate"]["trigger"], "human_verify")
        summary = lane_board.load_summary_state(self.solve)["lanes"][self.lane]
        self.assertFalse(summary["needs_human"])
        decisions = (self.solve / "state" / "decisions.md").read_text(encoding="utf-8")
        self.assertIn("action=human_gate_continue", decisions)

        # can happen again on the same lane later (every time)
        g3 = self.sched.gate_open(
            "demo", self.lane, trigger="human_verify", summary="再次验证", url="https://example.test/again"
        )
        self.assertTrue(g3["opened"])

        evs, errs = events_mod.load_events(self.solve)
        self.assertEqual(errs, [])
        names = [e["event"] for e in evs]
        self.assertIn("human_gate_opened", names)
        self.assertIn("human_decision", names)

    def test_lane_report_human_verify_event_and_waiting_summary(self) -> None:
        lane_report.append_event(
            self.solve, self.lane, phase="human_verify",
            message="HUMAN_VERIFY_REQUIRED url=https://example.test/x need=slider",
        )
        lane_report.update_summary(
            self.solve, self.lane, status="waiting",
            last_summary="HUMAN_VERIFY_REQUIRED url=https://example.test/x need=slider",
        )
        evs = lane_report.read_events(self.solve, self.lane)
        self.assertEqual(evs[-1]["phase"], "human_verify")
        self.assertIn("HUMAN_VERIFY_REQUIRED", evs[-1]["message"])
        summary = lane_report.read_summary(self.solve, self.lane)
        self.assertEqual(summary["status"], "waiting")
        self.assertIn("HUMAN_VERIFY_REQUIRED", summary["last_summary"])

    def test_check_drift_skips_human_verify_paused_lane(self) -> None:
        for i in range(6):
            lane_report.append_event(
                self.solve, self.lane, phase="explore", message=f"same {i}",
                action=f"same command {i}",
            )
        lane_report.update_summary(
            self.solve, self.lane, status="waiting",
            last_summary="HUMAN_VERIFY_REQUIRED url=https://example.test/x need=captcha",
        )
        opened = self.sched.gate_open(
            "demo", self.lane, trigger="human_verify", summary="captcha",
            url="https://example.test/x",
        )
        self.assertTrue(opened["opened"])
        report = lane_board.check_drift(self.solve, now="2026-01-01T00:00:00+00:00")
        self.assertEqual(report["lanes"], {})
        self.assertEqual(report["actions"], [])
        # not auto-pruned or re-gated
        self.assertEqual(self.sched.gate_list("demo")[0]["status"], "open")

    def test_mission_renders_human_verify_hard_stop(self) -> None:
        mission = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "mission.py"),
                "--solve", str(self.solve),
                "--lane", "1",
                "--lane-id", self.lane,
                "--hypothesis", "web probe",
                "--do", "probe url",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(mission.returncode, 0, mission.stdout + mission.stderr)
        for needle in (
            "Human verification (hard stop)",
            "Do NOT retry, refresh, OCR",
            "third-party captcha solvers",
            "--phase human_verify",
            "HUMAN_VERIFY_REQUIRED",
            "--status waiting",
            "STATUS: CONFIRMED|PARTIAL|FAILED|BLOCKED_HUMAN_VERIFY",
            "keep the browser page/session open",
        ):
            self.assertIn(needle, mission.stdout)

    def test_docs_and_config_cover_human_verify_pause(self) -> None:
        self.assertIn("human_verify", ctf_common.GATE_TRIGGERS)
        cfg = json.loads((ROOT / "ctf.config.json").read_text(encoding="utf-8"))
        self.assertIn("human_verify", cfg["scheduler"]["human_gate"]["triggers"])

        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for needle in (
            "人机验证暂停（硬规则）",
            "每次遇到人机验证都必须立即停下",
            "[需要人工验证]",
            "STATUS: BLOCKED_HUMAN_VERIFY",
            "--trigger human_verify",
            "验证后再继续",
            "不 sleep/轮询",
            "不计入 `max_per_problem` 配额",
            "check-drift` 跳过",
        ):
            self.assertIn(needle, agents)

        leader = (ROOT / ".opencode" / "agents" / "ctf-leader.md").read_text(encoding="utf-8")
        for needle in (
            "Human verification pause (mandatory, every time)",
            "--trigger human_verify",
            "--url",
            "BLOCKED_HUMAN_VERIFY",
            "[需要人工验证]",
            "read-only",
            "no automatic",
        ):
            self.assertIn(needle, leader)

        for name in ("ctf-web", "ctf-misc", "ctf-forensics", "ctf-pwn", "ctf-crypto", "ctf-rev", "ctf-writeup"):
            text = (ROOT / ".opencode" / "agents" / f"{name}.md").read_text(encoding="utf-8")
            self.assertIn("Human verification", text, name)
            self.assertIn("BLOCKED_HUMAN_VERIFY", text, name)

        speed = (ROOT / ".opencode" / "skills" / "ctf-speedrun" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("Retrying or refreshing a CAPTCHA", speed)
        self.assertIn("human verification stops the lane immediately", speed)

    def test_amap_is_blacklisted_with_alternatives(self) -> None:
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for needle in (
            "禁止使用高德地图",
            "amap.com",
            "gaode.com",
            "ditu.amap.com",
            "lbs.amap.com",
            "restapi.amap.com",
            "OpenStreetMap",
            "Nominatim",
            "Overpass",
            "一直过不了其人机验证",
        ):
            self.assertIn(needle, agents)

        mission = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "mission.py"),
                "--solve", str(self.solve),
                "--lane", "1",
                "--lane-id", self.lane,
                "--hypothesis", "geo osint probe",
                "--do", "look up location",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(mission.returncode, 0, mission.stdout + mission.stderr)
        for needle in (
            "Banned site: never access Amap / Gaode Maps",
            "amap.com",
            "gaode.com",
            "ditu/lbs/m/restapi",
            "OpenStreetMap",
            "Nominatim",
            "Overpass",
            "cannot pass human verification in the MCP browser",
        ):
            self.assertIn(needle, mission.stdout)

        leader = (ROOT / ".opencode" / "agents" / "ctf-leader.md").read_text(encoding="utf-8")
        for needle in ("Banned map source", "Amap / Gaode Maps", "amap.com", "OpenStreetMap"):
            self.assertIn(needle, leader)

        misc = (ROOT / ".opencode" / "agents" / "ctf-misc.md").read_text(encoding="utf-8")
        for needle in ("Banned map source", "Amap / Gaode Maps", "OpenStreetMap"):
            self.assertIn(needle, misc)

        search = (ROOT / ".opencode" / "skills" / "ctf-search" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        for needle in ("禁用高德地图", "amap.com", "gaode.com", "OpenStreetMap"):
            self.assertIn(needle, search)


if __name__ == "__main__":
    unittest.main()
