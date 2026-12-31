#!/usr/bin/env python3
"""Static checks for cost-balanced tool/script rules and archive knowledge overlay."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOLVE = ROOT / "solves" / "ctf2-misc-tr0b13-2"


class ArchiveRules(unittest.TestCase):
    def test_agents_md_has_cost_balanced_tool_script_rule(self) -> None:
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("工具与脚本取舍（成本平衡）", text)
        for needle in (
            "最低成本优先",
            "7z l -slt",
            "zipinfo -v",
            "6 位 CRC32",
            "口令扫描是有界探测",
            "不在多个 lane 重复手写同一扫描器",
        ):
            self.assertIn(needle, text)

    def test_speedrun_has_metadata_and_repeat_lane_antipatterns(self) -> None:
        text = (ROOT / ".opencode" / "skills" / "ctf-speedrun" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        for needle in (
            "Skipping free metadata",
            "7z l -slt",
            "Re-dispatching the same hypothesis",
            "Treating \"use the tool\" as absolute",
            "Lowest total",
        ):
            self.assertIn(needle, text)

    def test_archive_overlay_staged_and_indexed(self) -> None:
        overlay = ROOT / "scripts" / "skill_overlays" / "ctf-misc" / "archives.md"
        staged = ROOT / ".opencode" / "skills" / "ctf-misc" / "archives.md"
        skill = ROOT / ".opencode" / "skills" / "ctf-misc" / "SKILL.md"
        self.assertTrue(overlay.is_file())
        self.assertTrue(staged.is_file())
        self.assertIn("archives.md", skill.read_text(encoding="utf-8"))
        body = staged.read_text(encoding="utf-8")
        for needle in ("7z l -slt", "zipinfo -v", "CRC32", "hashcat -m 11500", "Cost-balanced"):
            self.assertIn(needle, body)

    def test_solve_script_no_tmp_and_has_metadata_step(self) -> None:
        text = (SOLVE / "scripts" / "solve.py").read_text(encoding="utf-8")
        self.assertNotIn("/tmp", text)
        self.assertIn('WORK / "_easy_txt_ook.txt"', text)
        self.assertIn("show_metadata", text)
        self.assertIn("--scan-passwords", text)

    def test_submission_mainline_uses_metadata_not_mismatch_claim(self) -> None:
        for name in ("submission.md", "work/submission.draft.md"):
            text = (SOLVE / name).read_text(encoding="utf-8")
            self.assertNotIn("不一致", text)
            self.assertNotIn("绕过", text)
            for needle in ("7z l -slt", "Size=6", "B469034E", "CRC32", "123334"):
                self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
