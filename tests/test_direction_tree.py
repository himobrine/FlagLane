#!/usr/bin/env python3
"""Direction-tree flow: register hierarchy, tree render, leader-only pruning, drift isolation."""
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

import events as events_mod  # noqa: E402
import lane_board  # noqa: E402
import lane_report  # noqa: E402


class DirectionTreeCase(unittest.TestCase):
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

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("CTF_SOLVES_ROOT", None)
        else:
            os.environ["CTF_SOLVES_ROOT"] = self._old_env
        self._tmp.cleanup()

    # ---- tree registration / merge / render ---------------------------

    def test_register_tree_fields_and_merge_preserves_them(self) -> None:
        lane_board.register(self.solve, "demo-L1", "attachment", parent="root", direction="zip-meta")
        lane_board.register(self.solve, "demo-L2", "attachment", direction="ook-decode")
        lane_board.register(self.solve, "demo-L1-1", "attachment", parent="demo-L1", direction="crc32")
        lane_board.register(
            self.solve, "demo-L1-2", "attachment", parent="demo-L1", step=2, direction="zipcrypto"
        )

        state = lane_board.load_lanes_state(self.solve)["lanes"]
        self.assertIsNone(state["demo-L1"]["parent"])
        self.assertEqual(state["demo-L1"]["step"], 1)
        self.assertEqual(state["demo-L1"]["tree_status"], "expanded")
        self.assertEqual(state["demo-L1"]["children"], ["demo-L1-1", "demo-L1-2"])
        self.assertEqual(state["demo-L1-1"]["parent"], "demo-L1")
        self.assertEqual(state["demo-L1-1"]["step"], 2)
        self.assertEqual(state["demo-L1-2"]["direction"], "zipcrypto")
        self.assertIsNone(state["demo-L2"]["parent"])

        merged = lane_board.merge(self.solve)["lanes"]
        self.assertEqual(merged["demo-L1"]["children"], ["demo-L1-1", "demo-L1-2"])
        self.assertEqual(merged["demo-L1-1"]["parent"], "demo-L1")
        self.assertEqual(merged["demo-L1-1"]["step"], 2)
        self.assertEqual(merged["demo-L1-1"]["direction"], "crc32")
        self.assertEqual(merged["demo-L1-1"]["tree_status"], "active")

        snap = lane_board.tree_snapshot(self.solve)
        self.assertIn("demo-L1", snap["roots"])
        self.assertIn("demo-L2", snap["roots"])
        self.assertEqual(snap["nodes"]["demo-L1"]["children"], ["demo-L1-1", "demo-L1-2"])

        lines = lane_board.tree_lines(self.solve)
        self.assertTrue(any("[demo-L1] step=1" in line for line in lines))
        child = next(line for line in lines if "[demo-L1-1]" in line)
        self.assertTrue(child.startswith("  └─ "), child)
        self.assertIn("step=2", child)
        # parent appears before its children
        idx_root = next(i for i, line in enumerate(lines) if "[demo-L1]" in line)
        idx_child = next(i for i, line in enumerate(lines) if "[demo-L1-1]" in line)
        self.assertLess(idx_root, idx_child)

        sub = lane_board.subtree(self.solve, "demo-L1")
        self.assertEqual(sub["nodes"], ["demo-L1", "demo-L1-1", "demo-L1-2"])

    def test_register_validation_missing_parent_step_depth_cycle(self) -> None:
        with self.assertRaises(lane_report.LaneError):
            lane_board.register(self.solve, "demo-x", "attachment", parent="demo-missing")

        lane_board.register(self.solve, "demo-L1", "attachment", parent="root")
        with self.assertRaises(lane_report.LaneError):
            lane_board.register(self.solve, "demo-L1-1", "attachment", parent="demo-L1", step=3)
        lane_board.register(self.solve, "demo-L1-1", "attachment", parent="demo-L1", step=2)

        # depth cap = 4 from ctf.config.json
        lane_board.register(self.solve, "demo-L1-1-1", "attachment", parent="demo-L1-1")
        lane_board.register(self.solve, "demo-L1-1-1-1", "attachment", parent="demo-L1-1-1")
        with self.assertRaises(lane_report.LaneError):
            lane_board.register(
                self.solve, "demo-L1-1-1-1-1", "attachment", parent="demo-L1-1-1-1"
            )

        # existing lane cannot be re-parented
        with self.assertRaises(lane_report.LaneError):
            lane_board.register(self.solve, "demo-L1-1", "attachment", parent="root")

        # artificial cycle in state is detected
        state = lane_board.load_lanes_state(self.solve)
        state["lanes"]["demo-L1"]["parent"] = "demo-L1-1"
        lane_board.save_lanes_state(self.solve, state)
        with self.assertRaises(lane_report.LaneError):
            lane_board.register(self.solve, "demo-new", "attachment", parent="demo-L1-1")

    # ---- leader-only prune --------------------------------------------

    def test_prune_cascades_to_descendants_and_is_leader_only(self) -> None:
        lane_board.register(self.solve, "demo-L1", "attachment", parent="root", direction="root-a")
        lane_board.register(self.solve, "demo-L1-1", "attachment", parent="demo-L1", direction="branch-b")
        lane_board.register(self.solve, "demo-L1-1-1", "attachment", parent="demo-L1-1", direction="leaf-c")
        lane_board.register(self.solve, "demo-L2", "attachment", parent="root", direction="root-d")

        with self.assertRaises(lane_report.LaneError):
            lane_board.prune(self.solve, "demo-L1-1", "not leader", by="runner")
        with self.assertRaises(lane_report.LaneError):
            lane_board.prune(self.solve, "demo-L1-1", "   ", by="leader")

        res = lane_board.prune(
            self.solve, "demo-L1-1", "two clean negatives; premise disproved", by="leader"
        )
        self.assertEqual(res["nodes"], ["demo-L1-1", "demo-L1-1-1"])
        self.assertEqual(res["by"], "leader")

        state = lane_board.load_lanes_state(self.solve)["lanes"]
        for lid in ("demo-L1-1", "demo-L1-1-1"):
            self.assertEqual(state[lid]["tree_status"], "pruned")
            self.assertEqual(state[lid]["pruned_by"], "leader")
            self.assertEqual(state[lid]["decided_by"], "leader")
            self.assertEqual(state[lid]["prune_reason"], "two clean negatives; premise disproved")
        self.assertNotEqual(state["demo-L1"]["tree_status"], "pruned")
        self.assertNotEqual(state["demo-L2"]["tree_status"], "pruned")

        merged = lane_board.merge(self.solve)["lanes"]
        self.assertEqual(merged["demo-L1-1"]["tree_status"], "pruned")
        self.assertEqual(merged["demo-L1-1-1"]["tree_status"], "pruned")

        decisions = (self.solve / "state" / "decisions.md").read_text(encoding="utf-8")
        self.assertIn("action=prune lane=demo-L1-1 by=leader", decisions)
        self.assertIn("two clean negatives", decisions)
        evs, errs = events_mod.load_events(self.solve)
        self.assertEqual(errs, [])
        self.assertIn("branch_pruned", [e["event"] for e in evs])

        # no new child under a pruned parent
        with self.assertRaises(lane_report.LaneError):
            lane_board.register(self.solve, "demo-L1-1-2", "attachment", parent="demo-L1-1")

    def test_check_drift_never_auto_prunes(self) -> None:
        lane_board.register(self.solve, "demo-L1", "attachment", parent="root", direction="a")
        for i in range(6):
            lane_report.append_event(
                self.solve, "demo-L1", phase="explore", message=f"stuck {i}",
                action=f"same command {i}",
            )
        report = lane_board.check_drift(self.solve, now="2026-01-01T00:00:00+00:00")
        self.assertIn("demo-L1", report["lanes"])
        state = lane_board.load_lanes_state(self.solve)["lanes"]
        self.assertNotEqual(state["demo-L1"].get("tree_status"), "pruned")
        self.assertNotIn("pruned_by", state["demo-L1"])
        evs, _ = events_mod.load_events(self.solve)
        self.assertNotIn("branch_pruned", [e["event"] for e in evs])

    # ---- mission / CLI / docs -----------------------------------------

    def test_mission_renders_tree_position_and_branch_report_format(self) -> None:
        mission = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "mission.py"),
                "--solve", str(self.solve),
                "--lane", "2-1",
                "--lane-id", "demo-L1-1",
                "--parent", "demo-L1",
                "--step", "2",
                "--hypothesis", "crc32 plaintext",
                "--do", "enumerate 6 digits",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(mission.returncode, 0, mission.stdout + mission.stderr)
        self.assertIn("Direction tree: node=demo-L1-1 parent=demo-L1 step=2", mission.stdout)
        self.assertIn("leader decides expansion and pruning", mission.stdout)
        self.assertIn("NEXT_DIRECTIONS:", mission.stdout)
        self.assertIn("SUGGEST_PRUNE:", mission.stdout)
        self.assertIn("leader decides, never prune yourself", mission.stdout)

    def test_tree_cli_and_config_depth(self) -> None:
        lane_board.register(self.solve, "demo-L1", "attachment", parent="root", direction="a")
        lane_board.register(self.solve, "demo-L1-1", "attachment", parent="demo-L1", direction="b")
        cli = subprocess.run(
            [sys.executable, str(SCRIPTS / "lane_board.py"), "tree", "--solve", str(self.solve)],
            capture_output=True, text=True,
        )
        self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
        self.assertIn("[demo-L1] step=1", cli.stdout)
        self.assertIn("└─ [demo-L1-1] step=2", cli.stdout)
        config = json.loads((ROOT / "ctf.config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["scheduler"]["max_direction_depth"], 4)

    def test_docs_describe_leader_driven_direction_tree(self) -> None:
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for needle in (
            "方向树（leader 逐层定方向与剪枝）",
            "剪枝判定仅归 leader",
            "--parent <父 lane|root>",
            "lane_board.py prune",
            "不得自动剪枝方向",
            "max_direction_depth",
        ):
            self.assertIn(needle, agents)
        leader = (ROOT / ".opencode" / "agents" / "ctf-leader.md").read_text(encoding="utf-8")
        for needle in (
            "Direction tree (leader decides every layer and every prune)",
            "--parent <parent-lane|root>",
            "lane_board.py tree",
            "Pruning is **leader-only**",
            "--by leader",
        ):
            self.assertIn(needle, leader)
        orch = (ROOT / ".opencode" / "skills" / "ctf-orchestrator" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("Direction tree", orch)
        self.assertIn("NEXT_DIRECTIONS", orch)
        speed = (ROOT / ".opencode" / "skills" / "ctf-speedrun" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("Directions form a **tree**", speed)
        self.assertIn("Only the leader decides pruning", speed)


if __name__ == "__main__":
    unittest.main()
