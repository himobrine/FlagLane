#!/usr/bin/env python3
"""Config defaults and validation for parallel scheduling."""
from __future__ import annotations

import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from ctf_common import DEFAULTS, load_config, validate_scheduler_config  # noqa: E402
from ctf_scheduler import Scheduler  # noqa: E402


class TestParallelConfig(unittest.TestCase):
    def test_defaults_include_parallel_blocks(self) -> None:
        cfg = load_config()
        sched = cfg["scheduler"]
        self.assertEqual(DEFAULTS["scheduler"]["env_slots"], 1)
        self.assertEqual(DEFAULTS["scheduler"]["attachment_slots"], 4)
        self.assertGreaterEqual(sched["attachment_slots"], 1)
        self.assertIn(sched["env_slots_source"], ("default", "human_confirmed", "auto_suggested"))
        self.assertEqual(sched["human_gate"]["max_per_problem"], 1)
        self.assertEqual(sched["human_gate"]["timeout_action"], "park")
        self.assertIn("stall", sched["human_gate"]["triggers"])
        self.assertEqual(sched["drift"]["loop_repeat_threshold"], 3)
        self.assertEqual(sched["drift"]["oscillation_rounds"], 2)
        self.assertEqual(sched["parallelism"]["summary_max_tokens"], 200)

    def test_validate_rejects_invalid_values(self) -> None:
        cases = [
            ("env_slots_source", "auto", "env_slots_source"),
            ("env_slots", 0, "env_slots"),
            ("attachment_slots", 0, "attachment_slots"),
            ("human_gate", {**DEFAULTS["scheduler"]["human_gate"], "timeout_action": "pause"}, "timeout_action"),
            ("human_gate", {**DEFAULTS["scheduler"]["human_gate"], "triggers": ["first_progress"]}, "triggers"),
            ("drift", {**DEFAULTS["scheduler"]["drift"], "loop_repeat_threshold": 1}, "loop_repeat_threshold"),
        ]
        for key, value, needle in cases:
            cfg = copy.deepcopy(DEFAULTS)
            cfg["scheduler"][key] = value
            with self.assertRaises(SystemExit) as ctx:
                validate_scheduler_config(cfg)
            self.assertIn(needle, str(ctx.exception))

    def test_threshold_range(self) -> None:
        cfg = copy.deepcopy(DEFAULTS)
        cfg["scheduler"]["parallelism"]["attachment_load_thresholds"]["cpu_percent"] = 101
        with self.assertRaises(SystemExit) as ctx:
            validate_scheduler_config(cfg)
        self.assertIn("cpu_percent", str(ctx.exception))

    def test_scheduler_accepts_partial_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("CTF_SOLVES_ROOT")
            os.environ["CTF_SOLVES_ROOT"] = str(Path(tmp) / "solves")
            (Path(tmp) / "solves").mkdir()
            try:
                sched = Scheduler(Path(tmp) / "state.json", config={"env_slots": 2})
                self.assertEqual(sched.cfg["env_slots"], 2)
                self.assertEqual(sched.cfg["human_gate"]["timeout_action"], "park")
            finally:
                if old is None:
                    os.environ.pop("CTF_SOLVES_ROOT", None)
                else:
                    os.environ["CTF_SOLVES_ROOT"] = old


if __name__ == "__main__":
    unittest.main()
