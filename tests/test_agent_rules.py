#!/usr/bin/env python3
"""Static checks for flag-first, immediate-submit and writeup-subagent rules."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class AgentRules(unittest.TestCase):
    def test_writeup_subagent_exists_and_is_referenced(self) -> None:
        agent = ROOT / ".opencode" / "agents" / "ctf-writeup.md"
        self.assertTrue(agent.is_file())
        text = agent.read_text(encoding="utf-8")
        self.assertIn("mode: subagent", text)
        self.assertIn("work/submission.draft.md", text)
        self.assertIn("ctf-writeup", text)
        leader = (ROOT / ".opencode" / "agents" / "ctf-leader.md").read_text(encoding="utf-8")
        self.assertIn("ctf-writeup", leader)
        self.assertIn("work/submission.draft.md", leader)

    def test_leader_requires_flag_output_and_immediate_submit_before_wp(self) -> None:
        leader = (ROOT / ".opencode" / "agents" / "ctf-leader.md").read_text(encoding="utf-8")
        self.assertIn("FLAG: <flag>", leader)
        self.assertIn("submit-flag --solve", leader)
        self.assertIn("submit-result --task", leader)
        # submission must appear before writeup dispatch in the Close section
        close = leader[leader.index("### 8. Close"):]
        pos_submit = close.index("submit-flag --solve")
        pos_wp = close.index("ctf-writeup")
        self.assertLess(pos_submit, pos_wp)
        self.assertIn("do not write the WP yourself", close)

    def test_agents_md_has_flag_first_submit_and_writeup_subagent_rules(self) -> None:
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("flag 前置与即时提交", text)
        self.assertIn("submit-flag", text)
        self.assertIn("ctf-writeup", text)
        self.assertIn("work/submission.draft.md", text)


if __name__ == "__main__":
    unittest.main()
