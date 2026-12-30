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

    def test_leader_and_agents_require_step_progress_lines(self) -> None:
        leader = (ROOT / ".opencode" / "agents" / "ctf-leader.md").read_text(encoding="utf-8")
        for needle in (
            "[<题目名>]step<N>：<关键进展>；下一步：<具体方向>",
            "wait_reason",
            "继续分析",
            "lane_board.py merge",
        ):
            self.assertIn(needle, leader)
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for needle in (
            "[题目名]step<N>：<关键进展>；下一步：<具体方向>",
            "wait_reason",
            "继续分析",
            "只有 leader 输出该行",
        ):
            self.assertIn(needle, agents)


    def test_leader_and_agents_require_retry_and_human_decision_rules(self) -> None:
        leader = (ROOT / ".opencode" / "agents" / "ctf-leader.md").read_text(encoding="utf-8")
        for needle in (
            "submit-fail",
            "submit-retry",
            "submit-decision",
            "5 retries",
            "5/10/20/40/60",
            "platform-specified wait",
            "HUMAN_DECISION_REQUIRED",
            "1. 手工提交",
            "2. 使用脚本强行提交",
            "MUST NOT execute",
            "nssctf_submit.py",
        ):
            self.assertIn(needle, leader)
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for needle in (
            "submit-fail",
            "submit-retry",
            "submit-decision",
            "5/10/20/40/60s",
            "60s",
            "平台明确显示等待时间",
            "human_decision",
            "1. 手工提交",
            "2. 使用脚本强行提交",
            "必须由人本人在 shell 执行",
            "不得执行 `nssctf_submit.py`",
        ):
            self.assertIn(needle, agents)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for needle in ("retry_policy.py", "submit-fail", "submit-retry",
                       "human_decision", "nssctf_submit.py"):
            self.assertIn(needle, readme)


if __name__ == "__main__":
    unittest.main()
