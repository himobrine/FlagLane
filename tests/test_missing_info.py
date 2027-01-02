#!/usr/bin/env python3
"""Missing-info flow: human_info gate, INFO_NEEDED reports, drift skip, mission/docs."""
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


class MissingInfoCase(unittest.TestCase):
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

    def test_human_info_gate_repeatable_no_quota_no_timeout(self) -> None:
        url = "https://example.test/challenge/abc"
        g1 = self.sched.gate_open(
            "demo", self.lane, trigger="human_info",
            summary="需要的信息：目标页面上被删除的提示原文", url=url,
        )
        self.assertTrue(g1["opened"])
        gate = g1["gate"]
        self.assertEqual(gate["trigger"], "human_info")
        self.assertFalse(gate["quota_counted"])
        self.assertIsNone(gate["timeout_at"])
        self.assertEqual(gate["url"], url)

        lane_board.register(self.solve, "demo-L2", "env")
        g2 = self.sched.gate_open(
            "demo", "demo-L2", trigger="human_info", summary="需要确认题目附件",
            url="https://example.test/challenge/abc/files",
        )
        self.assertTrue(g2["opened"])

        self.sched.gate_check_timeouts("demo", now=1000.0 + 86400)
        gates = {g["gate_id"]: g for g in self.sched.gate_list("demo")}
        self.assertEqual(gates[gate["gate_id"]]["status"], "open")
        self.assertNotEqual(
            lane_board.load_summary_state(self.solve)["lanes"][self.lane]["status"], "parked"
        )

        res = self.sched.gate_respond(
            "demo", self.lane, "continue", note="人工提供：提示原文为 xyz",
            trigger="human_info",
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["lane"]["status"], "running")
        self.assertEqual(res["gate"]["trigger"], "human_info")
        decisions = (self.solve / "state" / "decisions.md").read_text(encoding="utf-8")
        self.assertIn("action=human_gate_continue", decisions)

        g3 = self.sched.gate_open(
            "demo", self.lane, trigger="human_info", summary="还需要另一条信息",
            url=url + "#hint",
        )
        self.assertTrue(g3["opened"])

        evs, errs = events_mod.load_events(self.solve)
        self.assertEqual(errs, [])
        names = [e["event"] for e in evs]
        self.assertIn("human_gate_opened", names)
        self.assertIn("human_decision", names)

    def test_lane_report_missing_info_event_and_waiting_summary(self) -> None:
        msg = "INFO_NEEDED: login-required page content | URL: https://example.test/p"
        lane_report.append_event(self.solve, self.lane, phase="missing_info", message=msg)
        lane_report.update_summary(
            self.solve, self.lane, status="waiting", last_summary=msg,
        )
        evs = lane_report.read_events(self.solve, self.lane)
        self.assertEqual(evs[-1]["phase"], "missing_info")
        self.assertIn("INFO_NEEDED", evs[-1]["message"])
        self.assertIn("https://example.test/p", evs[-1]["message"])
        summary = lane_report.read_summary(self.solve, self.lane)
        self.assertEqual(summary["status"], "waiting")
        self.assertIn("INFO_NEEDED", summary["last_summary"])

    def test_check_drift_skips_human_info_paused_lane(self) -> None:
        for i in range(6):
            lane_report.append_event(
                self.solve, self.lane, phase="explore", message=f"search {i}",
                action=f"same query {i}",
            )
        lane_report.update_summary(
            self.solve, self.lane, status="waiting",
            last_summary="INFO_NEEDED: page content | URL: https://example.test/p",
        )
        opened = self.sched.gate_open(
            "demo", self.lane, trigger="human_info",
            summary="需要的信息：page content", url="https://example.test/p",
        )
        self.assertTrue(opened["opened"])
        report = lane_board.check_drift(self.solve, now="2026-01-01T00:00:00+00:00")
        self.assertEqual(report["lanes"], {})
        self.assertEqual(report["actions"], [])
        self.assertEqual(self.sched.gate_list("demo")[0]["status"], "open")

    def test_mission_renders_missing_info_rules(self) -> None:
        mission = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "mission.py"),
                "--solve", str(self.solve),
                "--lane", "1",
                "--lane-id", self.lane,
                "--hypothesis", "osint probe",
                "--do", "find missing hint",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(mission.returncode, 0, mission.stdout + mission.stderr)
        for needle in (
            "Missing info (ask human early)",
            "INFO_NEEDED: <what info is needed> | URL: <concrete URL>",
            "--phase missing_info",
            "STATUS: BLOCKED_MISSING_INFO",
            "NO restrictions",
            "never impose agent restrictions on the human",
            "STATUS: CONFIRMED|PARTIAL|FAILED|BLOCKED_HUMAN_VERIFY|BLOCKED_MISSING_INFO",
        ):
            self.assertIn(needle, mission.stdout)

    def test_docs_and_config_cover_missing_info_prompt(self) -> None:
        self.assertIn("human_info", ctf_common.GATE_TRIGGERS)
        cfg = json.loads((ROOT / "ctf.config.json").read_text(encoding="utf-8"))
        self.assertIn("human_info", cfg["scheduler"]["human_gate"]["triggers"])

        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for needle in (
            "找不到的信息（人处理，无限制）",
            "[需要人工提供信息]",
            "需要的信息：",
            "网址：<具体 URL",
            "URL 必填",
            "人处理不需要任何限制",
            "agent 自身的禁用/人机验证规则只约束 agent，不适用于人",
            "INFO_NEEDED",
            "STATUS: BLOCKED_MISSING_INFO",
            "--trigger human_info",
            "human_info` gate 不计入 `max_per_problem` 配额",
            "check-drift` 跳过处于 human_info 等待",
        ):
            self.assertIn(needle, agents)

        leader = (ROOT / ".opencode" / "agents" / "ctf-leader.md").read_text(encoding="utf-8")
        for needle in (
            "Missing info → ask human early (human has no restrictions)",
            "INFO_NEEDED",
            "[需要人工提供信息]",
            "--trigger human_info",
            "Never impose agent restrictions on the human",
            "no automatic timeout park",
            "gate respond",
        ):
            self.assertIn(needle, leader)

        for name in ("ctf-web", "ctf-misc", "ctf-forensics", "ctf-pwn", "ctf-crypto", "ctf-rev", "ctf-writeup"):
            text = (ROOT / ".opencode" / "agents" / f"{name}.md").read_text(encoding="utf-8")
            self.assertIn("Missing info", text, name)
            self.assertIn("INFO_NEEDED", text, name)
            self.assertIn("BLOCKED_MISSING_INFO", text, name)
            self.assertIn("restrictions", text, name)

        speed = (ROOT / ".opencode" / "skills" / "ctf-speedrun" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        for needle in ("INFO_NEEDED", "人处理不需要任何限制", "concrete URL"):
            self.assertIn(needle, speed)

        search = (ROOT / ".opencode" / "skills" / "ctf-search" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        for needle in ("INFO_NEEDED", "BLOCKED_MISSING_INFO", "人处理不受任何限制"):
            self.assertIn(needle, search)


if __name__ == "__main__":
    unittest.main()
