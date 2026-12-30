#!/usr/bin/env python3
"""Platform-neutral target lifecycle records, cleanup gate, release guard."""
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
sys.path.insert(0, str(SCRIPTS))

import targets as targets_mod  # noqa: E402
from ctf_scheduler import Scheduler  # noqa: E402
from platforms.env import get_env_adapter, platform_info  # noqa: E402


class TargetsCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.solves = self.root / "solves"
        self.solve = self.solves / "custom-demo"
        for sub in ("state", "facts", "artifacts", "scripts", "work"):
            (self.solve / sub).mkdir(parents=True)
        self._old_env = os.environ.get("CTF_SOLVES_ROOT")
        os.environ["CTF_SOLVES_ROOT"] = str(self.solves)
        self.sched = Scheduler(
            self.root / "sched" / "state.json",
            config={"env_slots": 1},
            load_reader=lambda: {
                "loadavg1": 0.1, "cpu_count": 8,
                "mem_total_kb": 1000, "mem_available_kb": 700,
            },
        )

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("CTF_SOLVES_ROOT", None)
        else:
            os.environ["CTF_SOLVES_ROOT"] = self._old_env
        self._tmp.cleanup()

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "targets.py"), *map(str, args)],
            capture_output=True,
            text=True,
            cwd=str(self.root),
            env={**os.environ, "CTF_SOLVES_ROOT": str(self.solves)},
        )

    def test_new_solve_initializes_targets_json(self) -> None:
        repo = self.root / "repo"
        scripts = repo / "scripts"
        scripts.mkdir(parents=True)
        for path in SCRIPTS.glob("*.py"):
            shutil.copy2(path, scripts / path.name)
        shutil.copytree(SCRIPTS / "platforms", scripts / "platforms",
                        dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        name = "init-targets"
        proc = subprocess.run(
            [sys.executable, str(scripts / "new_solve.py"), name,
             "--category", "web", "--resource-type", "env"],
            capture_output=True, text=True, cwd=str(self.root),
            env={**os.environ, "CTF_SOLVES_ROOT": str(self.solves)},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads((repo / "solves" / name / "state" / "targets.json").read_text(encoding="utf-8"))
        self.assertEqual(data, {"version": 1, "targets": []})

    def test_custom_platform_uses_generic_adapter_and_recipe(self) -> None:
        adapter = get_env_adapter("SomeInternalCompetition-v9")
        self.assertEqual(adapter.name, "generic")
        self.assertEqual(adapter.auth_mode, "browser_mcp")
        info = platform_info("SomeInternalCompetition-v9")
        self.assertEqual(info["resolved_adapter"], "generic")
        self.assertEqual(info["requested_platform"], "SomeInternalCompetition-v9")
        self.assertTrue(any("销毁" in h for h in info["destroy_hints"]))

        rec = targets_mod.add_target(
            self.solve,
            platform="SomeInternalCompetition-v9",
            url="https://team-box.internal/chal/7",
            target_id="inst-42",
            challenge_url="https://ctf.internal/chal/7",
            cleanup_kind="browser_ui",
            cleanup_page_url="https://ctf.internal/chal/7",
            cleanup_control_text="销毁实例",
            cleanup_verify="page_state",
        )
        self.assertEqual(rec["local_id"], "tgt-1")
        self.assertEqual(rec["adapter"], "generic")
        self.assertEqual(rec["platform"], "SomeInternalCompetition-v9")
        self.assertEqual(rec["cleanup"]["control_text"], "销毁实例")
        self.assertEqual(len(targets_mod.pending_targets(self.solve)), 1)

        # no --verified => still pending; CLI exits 2
        proc = self.run_cli("mark-destroyed", "custom-demo", "--target", "tgt-1")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(len(targets_mod.pending_targets(self.solve)), 1)

        proc = self.run_cli("mark-destroyed", "custom-demo", "--target", "inst-42", "--verified", "--note", "page shows start button")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(targets_mod.pending_targets(self.solve), [])
        pending = self.run_cli("pending", "custom-demo")
        self.assertEqual(pending.returncode, 0, pending.stdout + pending.stderr)

    def test_user_provided_target_not_auto_pending(self) -> None:
        rec = targets_mod.add_target(
            self.solve, platform="unknown", url="http://user-gave-me:8080",
            source="user_provided", cleanup_kind="manual",
        )
        self.assertEqual(rec["cleanup"]["kind"], "manual")
        self.assertEqual(targets_mod.pending_targets(self.solve), [])

    def test_validate_only_blocks_after_flag(self) -> None:
        targets_mod.add_target(
            self.solve, platform="custom-x", url="https://x", target_id="t1",
            cleanup_kind="browser_ui", cleanup_control_text="Destroy", cleanup_verify="page_state",
        )
        errs, warns = targets_mod.validate_solve_targets(self.solve, solved=False)
        self.assertEqual(errs, [])
        self.assertEqual(len(warns), 1)
        errs, warns = targets_mod.validate_solve_targets(self.solve, solved=True)
        self.assertEqual(len(errs), 1)
        self.assertIn("tgt-1", errs[0])
        targets_mod.mark_destroyed(self.solve, "t1", verified=True, note="gone")
        errs, warns = targets_mod.validate_solve_targets(self.solve, solved=True)
        self.assertEqual((errs, warns), ([], []))

    def test_release_blocked_until_target_destroyed(self) -> None:
        tok = self.sched.acquire("custom-demo", "env", "custom-demo-L1")
        self.assertTrue(tok["granted"])
        targets_mod.add_target(
            self.solve, platform="custom-x", url="https://x", target_id="t1",
            cleanup_kind="browser_ui", cleanup_control_text="Destroy", cleanup_verify="page_state",
        )
        blocked = self.sched.release(tok["token_id"], reason="done")
        self.assertFalse(blocked["released"])
        self.assertTrue(blocked["blocked"])
        self.assertEqual(blocked["wait_reason"], "active_targets")
        self.assertEqual(blocked["pending_targets"][0]["target_id"], "t1")
        # token is unchanged, slot still held
        self.assertEqual(len(self.sched.active_tokens_for("custom-demo")), 1)
        self.assertFalse(self.sched.acquire("other-problem", "env", "other-L1")["granted"])

        targets_mod.mark_destroyed(self.solve, "t1", verified=True)
        released = self.sched.release(tok["token_id"], reason="done")
        self.assertTrue(released["released"])

    def test_release_force_without_cleanup(self) -> None:
        tok = self.sched.acquire("custom-demo", "env", "custom-demo-L1")
        targets_mod.add_target(
            self.solve, platform="custom-x", url="https://x", target_id="t1",
            cleanup_kind="manual",
        )
        released = self.sched.release(tok["token_id"], force=True)
        self.assertTrue(released["released"])
        self.assertEqual(len(targets_mod.pending_targets(self.solve)), 1)

    def test_attachment_release_not_blocked(self) -> None:
        tok = self.sched.acquire("custom-demo", "attachment", "custom-demo-L1")
        targets_mod.add_target(
            self.solve, platform="custom-x", url="https://x", cleanup_kind="manual",
        )
        released = self.sched.release(tok["token_id"])
        self.assertTrue(released["released"])

    def test_validate_rejects_credential_field(self) -> None:
        rec = {
            "local_id": "tgt-1", "platform": "x", "source": "agent_started",
            "status": "running", "cleanup": {"kind": "manual", "verify": "manual"},
            "token": "secret",
        }
        errs = targets_mod.validate_record(rec)
        self.assertTrue(any("token" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
