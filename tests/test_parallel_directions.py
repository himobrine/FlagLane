#!/usr/bin/env python3
"""Static and render checks for multi-direction parallel dispatch rules."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class ParallelDirectionRules(unittest.TestCase):
    def test_agents_md_has_direction_details(self) -> None:
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("方向细则（多方向并行）", text)
        for needle in (
            "可证伪假设 + 预期观测 + 成本最低的首探针",
            "同轮",
            "一个方向一个 lane",
            "不得等第一个 lane 返回后再开第二个",
            "t0 直接并行派发",
            "禁止同一假设换个 lane 重复派发",
        ):
            self.assertIn(needle, text)

    def test_leader_dispatch_requires_parallel_multi_direction(self) -> None:
        text = (ROOT / ".opencode" / "agents" / "ctf-leader.md").read_text(encoding="utf-8")
        for needle in (
            "two or more directions are independent",
            "dispatch all of them in parallel in the same assistant turn",
            "one direction = one lane",
            "Do **not** wait for lane 1 to return",
            "single-direction start only",
            "multi-direction triage dispatches all independent directions in parallel at t0",
        ):
            self.assertIn(needle, text)

    def test_orchestrator_and_speedrun_have_parallel_direction_rules(self) -> None:
        orch = (ROOT / ".opencode" / "skills" / "ctf-orchestrator" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        for needle in (
            "multiple **directions**",
            "方向：<dir1> / <dir2>",
            "并行派发：yes/no",
            "dispatch one lane per",
            "direction immediately, in the same turn",
        ):
            self.assertIn(needle, orch)

        speed = (ROOT / ".opencode" / "skills" / "ctf-speedrun" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        for needle in (
            "triage yields two or more independent directions",
            "start all of them in the same turn",
            "Recognising two or more independent directions at triage yet running them serially",
            "stuffing several independent",
        ):
            self.assertIn(needle, speed)

    def test_mission_render_includes_parallel_direction_reminder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mission = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "mission.py"),
                    "--solve", tmp,
                    "--lane", "1",
                    "--hypothesis", "direction A probe",
                    "--do", "test probe",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(mission.returncode, 0, mission.stdout + mission.stderr)
            self.assertIn(
                "sibling lanes may run other directions in parallel",
                mission.stdout,
            )
            self.assertIn("do not duplicate their hypotheses", mission.stdout)


if __name__ == "__main__":
    unittest.main()
