#!/usr/bin/env python3
"""Tests for NSSCTF browser-MCP login check, daily detection and flag submit."""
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


class NssCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        shutil.copytree(SCRIPTS, self.root / "scripts")
        (self.root / "solves").mkdir()
        self.scripts = self.root / "scripts"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_cli(self, *args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(self.scripts / "nssctf.py"), *args],
            capture_output=True, text=True, cwd="/tmp", input=stdin_text,
        )

    def make_solve(self, name: str = "nssctf-4502-rce-plus",
                   flag: str = "NSSCTF{demo_flag}", problem_id: int = 4502,
                   meta: bool = True, brief_platform: bool = True) -> Path:
        d = self.root / "solves" / name
        for sub in ("artifacts", "work", "scripts", "facts", "state"):
            (d / sub).mkdir(parents=True, exist_ok=True)
        extra = ""
        if brief_platform:
            extra = (f"- 平台题号：NSSCTF {problem_id}\n"
                     f"- 题目链接：https://www.nssctf.cn/problem/{problem_id}\n")
        (d / "00-brief.md").write_text(
            f"# {name}\n- 来源 / 赛事：NSSCTF\n- 分类：web\n- flag 格式：NSSCTF{{...}}\n"
            + extra,
            encoding="utf-8",
        )
        (d / "journal.md").write_text(
            "# log\n\n现象：x\n判断：y\n动作：z\n结果：w\n", encoding="utf-8")
        (d / "flag.txt").write_text(flag + "\n", encoding="utf-8")
        (d / "facts" / "index.json").write_text(
            json.dumps({"generated_at": "", "facts": []}), encoding="utf-8")
        if meta:
            (d / "state" / "platform.json").write_text(json.dumps({
                "platform": "nssctf", "problem_id": problem_id,
                "title": "[SWPUCTF 2023]RCE-PLUS",
                "url": f"https://www.nssctf.cn/problem/{problem_id}",
            }, ensure_ascii=False), encoding="utf-8")
        return d

    def login_ok(self) -> None:
        proc = self.run_cli("login-check", "--status", "logged_in")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("已检测到 NSSCTF 登入信息", proc.stdout)

    def daily_file(self) -> Path:
        path = self.root / "daily.json"
        path.write_text(json.dumps({"code": 200, "data": [
            {"id": 3970, "title": "[LitCTF 2023]Virginia", "tag": ["凯撒密码"],
             "level": 2.6, "info": {"solved": 1}},
            {"id": 4502, "title": "[SWPUCTF 2023 秋季新生赛]RCE-PLUS",
             "tag": ["无回显RCE", "RCE"], "level": 2.9, "info": {"solved": 2}},
        ]}, ensure_ascii=False), encoding="utf-8")
        return path

    def state_path(self) -> Path:
        return self.root / "solves" / "_platform" / "nssctf" / "login_session.json"

    def collab(self) -> list[dict]:
        p = self.root / "solves" / "_platform" / "nssctf" / "collab.jsonl"
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]

    def solve_events(self, solve: Path) -> list[dict]:
        p = solve / "state" / "events.jsonl"
        if not p.is_file():
            return []
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]

    # --------------------------------------------------------------- login

    def test_not_logged_in_prompts_manual_login_and_blocks_ops(self) -> None:
        solve = self.make_solve()
        proc = self.run_cli("login-check", "--status", "not_logged_in")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("未检测到 NSSCTF 登入信息", proc.stdout)
        self.assertIn("https://www.nssctf.cn/login", proc.stdout)
        state = json.loads(self.state_path().read_text(encoding="utf-8"))
        self.assertEqual(state["state"], "AWAITING_HUMAN")
        collab = self.collab()
        self.assertEqual(collab[-1]["to_state"], "AWAITING_HUMAN")

        # check / submit are blocked by the not-logged-in state.
        chk = self.run_cli("check", "--data-file", str(self.daily_file()))
        self.assertEqual(chk.returncode, 3)
        self.assertIn("未检测到 NSSCTF 登入信息", chk.stdout)
        sub = self.run_cli("submit-flag", "--solve", str(solve))
        self.assertEqual(sub.returncode, 3)
        self.assertIn("未检测到 NSSCTF 登入信息", sub.stdout)
        self.assertFalse((solve / "state" / "submit_task.json").exists())

        # Human logs in -> login-check confirms and resumes the FSM.
        ok = self.run_cli("login-check", "--status", "logged_in")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("已检测到 NSSCTF 登入信息", ok.stdout)
        self.assertEqual(json.loads(self.state_path().read_text(encoding="utf-8"))["state"],
                         "LOGIN_COMPLETE")
        states = [c["to_state"] for c in self.collab()]
        for wanted in ("HUMAN_LOGIN", "AGENT_RESUME", "LOGIN_COMPLETE"):
            self.assertIn(wanted, states)

    def test_ops_require_explicit_login_check(self) -> None:
        solve = self.make_solve()
        chk = self.run_cli("check", "--data-file", str(self.daily_file()))
        self.assertEqual(chk.returncode, 3)
        self.assertIn("尚未确认 NSSCTF 登录状态", chk.stdout)
        sub = self.run_cli("submit-flag", "--solve", str(solve))
        self.assertEqual(sub.returncode, 3)
        self.assertIn("尚未确认 NSSCTF 登录状态", sub.stdout)

    def test_abort_resets_awaiting_human(self) -> None:
        self.run_cli("login-check", "--status", "not_logged_in")
        ab = self.run_cli("abort")
        self.assertEqual(ab.returncode, 0, ab.stdout + ab.stderr)
        self.assertEqual(json.loads(self.state_path().read_text(encoding="utf-8"))["state"],
                         "LOGIN_FAILED")
        self.login_ok()

    # --------------------------------------------------------- check/pull

    def test_check_and_pull_from_mcp_data_file(self) -> None:
        self.login_ok()
        (self.root / "solves" / "nssctf-3970-virginia").mkdir()
        data = self.daily_file()
        chk = self.run_cli("check", "--data-file", str(data), "--date", "2026-12-30")
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
        self.assertIn("检测到题目 2 道", chk.stdout)
        self.assertIn("[已有] 3970", chk.stdout)
        self.assertIn("[上新] 4502", chk.stdout)
        self.assertIn("发现上新 1 道", chk.stdout)
        manifest = json.loads(
            (self.root / "solves" / "_platform" / "nssctf" / "seen.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["pending"], [4502])

        dry = self.run_cli("pull", "--data-file", str(data), "--date", "2026-12-30")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("dry-run", dry.stdout)
        self.assertIn("[待创建] 4502", dry.stdout)
        denied = self.run_cli("pull", "--data-file", str(data), "--date", "2026-12-30", "--apply")
        self.assertEqual(denied.returncode, 2)
        self.assertIn("需要人工确认", denied.stdout)

        applied = self.run_cli("pull", "--data-file", str(data), "--date", "2026-12-30",
                               "--apply", "--yes")
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        dests = [p for p in (self.root / "solves").iterdir()
                 if p.name.startswith("nssctf-4502-")]
        self.assertEqual(len(dests), 1)
        dest = dests[0]
        brief = (dest / "00-brief.md").read_text(encoding="utf-8")
        self.assertIn("平台题号：NSSCTF 4502", brief)
        meta = json.loads((dest / "state" / "platform.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["problem_id"], 4502)
        events = self.solve_events(dest)
        self.assertIn("platform_pull", [e["event"] for e in events])

    # ---------------------------------------------------------- submit mode

    def test_submit_mode_manual_off_mcp_and_hot_reload(self) -> None:
        solve = self.make_solve()
        self.login_ok()
        self.assertEqual(self.run_cli("submit-mode", "get").stdout.strip(), "mcp")

        # manual mode -> card only, no task file
        self.assertEqual(self.run_cli("submit-mode", "set", "manual").returncode, 0)
        self.assertEqual(self.run_cli("submit-mode", "get").stdout.strip(), "manual")
        manual = self.run_cli("submit-flag", "--solve", str(solve))
        self.assertEqual(manual.returncode, 0, manual.stdout + manual.stderr)
        self.assertIn("请人工提交 flag", manual.stdout)
        self.assertIn("NSSCTF{demo_flag}", manual.stdout)
        self.assertIn("https://www.nssctf.cn/problem/4502", manual.stdout)
        self.assertFalse((solve / "state" / "submit_task.json").exists())
        events = [e["event"] for e in self.solve_events(solve)]
        self.assertIn("flag_submit_received", events)
        self.assertIn("flag_submit_manual_required", events)

        # off mode -> record only
        self.run_cli("submit-mode", "set", "off")
        off = self.run_cli("submit-flag", "--solve", str(solve))
        self.assertEqual(off.returncode, 0)
        self.assertIn("off：仅记录提交信息", off.stdout)
        self.assertFalse((solve / "state" / "submit_task.json").exists())

        # switch to mcp at any time -> next call uses mcp immediately
        self.run_cli("submit-mode", "set", "mcp")
        first = self.run_cli("submit-flag", "--solve", str(solve), "--json")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        task1 = json.loads(first.stdout)
        self.assertEqual(task1["next_action"], "mcp_submit_once") if "next_action" in task1 else None
        self.assertEqual(task1["task_id"], json.loads(
            (solve / "state" / "submit_task.json").read_text(encoding="utf-8"))["task_id"])
        # duplicate submit while pending returns same task, no second task
        second = self.run_cli("submit-flag", "--solve", str(solve))
        self.assertEqual(second.returncode, 0)
        self.assertIn("已有待执行任务，不重复创建", second.stdout)
        self.assertIn(task1["task_id"], second.stdout)

    def test_submit_flag_accepts_script_json_from_stdin_and_file(self) -> None:
        solve = self.make_solve()
        self.login_ok()
        self.run_cli("submit-mode", "set", "manual")
        payload = {
            "solve": str(solve),
            "challenge_id": 4502,
            "title": "[SWPUCTF 2023]RCE-PLUS",
            "url": "https://www.nssctf.cn/problem/4502",
            "flag": "NSSCTF{demo_flag}",
            "source": "scripts/solve.py",
        }
        proc = self.run_cli("submit-flag", stdin_text=json.dumps(payload))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("请人工提交 flag", proc.stdout)
        got = self.solve_events(solve)[-2]
        self.assertEqual(got["payload"]["source"], "scripts/solve.py")
        infile = self.root / "sub.json"
        infile.write_text(json.dumps(payload), encoding="utf-8")
        proc2 = self.run_cli("submit-flag", "--input", str(infile))
        self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)

    def test_invalid_flag_is_rejected_before_any_task(self) -> None:
        solve = self.make_solve()
        self.login_ok()
        bad = self.run_cli("submit-flag", "--solve", str(solve), "--flag", "wrong{shape}")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("格式闸门", bad.stdout)
        mismatch = self.run_cli("submit-flag", "--solve", str(solve),
                                "--flag", "NSSCTF{other_value}")
        self.assertEqual(mismatch.returncode, 1)
        self.assertIn("flag.txt", mismatch.stdout)
        self.assertFalse((solve / "state" / "submit_task.json").exists())

    def test_submit_result_accepted_and_failure_to_manual(self) -> None:
        solve = self.make_solve()
        self.login_ok()
        created = self.run_cli("submit-flag", "--solve", str(solve), "--json")
        task = json.loads(created.stdout)
        tid = task["task_id"]
        ok = self.run_cli("submit-result", "--task", tid, "--result", "accepted",
                          "--summary", "Correct")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("MCP 提交 flag 成功", ok.stdout)
        saved = json.loads((solve / "state" / "submit_task.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "accepted")
        self.assertEqual(saved["attempts"], 1)
        again = self.run_cli("submit-result", "--task", tid, "--result", "accepted")
        self.assertEqual(again.returncode, 0)
        self.assertIn("幂等", again.stdout)
        self.assertEqual(json.loads((solve / "state" / "submit_task.json")
                                    .read_text(encoding="utf-8"))["attempts"], 1)
        conflict = self.run_cli("submit-result", "--task", tid, "--result", "rejected")
        self.assertEqual(conflict.returncode, 1)

        solve2 = self.make_solve("nssctf-6389-ss2", flag="NSSCTF{second_flag}")
        (solve2 / "state" / "platform.json").write_text(json.dumps({
            "platform": "nssctf", "problem_id": 6389, "title": "[陇剑杯]SS（二）",
            "url": "https://www.nssctf.cn/problem/6389",
        }, ensure_ascii=False), encoding="utf-8")
        t2 = json.loads(self.run_cli("submit-flag", "--solve", str(solve2), "--json").stdout)
        fail = self.run_cli("submit-result", "--task", t2["task_id"], "--result", "rejected",
                            "--summary", "wrong flag / captcha")
        self.assertEqual(fail.returncode, 1, fail.stdout + fail.stderr)
        self.assertIn("MCP 提交 flag 失败", fail.stdout)
        self.assertIn("请人工提交", fail.stdout)
        self.assertIn("NSSCTF{second_flag}", fail.stdout)
        self.assertIn("https://www.nssctf.cn/problem/6389", fail.stdout)
        saved2 = json.loads((solve2 / "state" / "submit_task.json").read_text(encoding="utf-8"))
        self.assertEqual(saved2["status"], "failed")
        self.assertEqual(saved2["attempts"], 1)
        # No automatic retry: replaying the same failure is idempotent,
        # a different result on a failed task is refused.
        again_fail = self.run_cli("submit-result", "--task", t2["task_id"], "--result", "rejected")
        self.assertEqual(again_fail.returncode, 0)
        self.assertEqual(json.loads((solve2 / "state" / "submit_task.json")
                                    .read_text(encoding="utf-8"))["attempts"], 1)
        refused = self.run_cli("submit-result", "--task", t2["task_id"], "--result", "accepted")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("不会自动重试", refused.stdout)
        events = [e["event"] for e in self.solve_events(solve2)]
        self.assertIn("flag_submit_result", events)
        self.assertIn("flag_submit_manual_required", events)
        journal = (solve2 / "journal.md").read_text(encoding="utf-8")
        self.assertIn("flag 提交结果 rejected", journal)

    def test_submit_flag_auto_metadata_from_brief(self) -> None:
        solve = self.make_solve("nssctf-2350-login-normal",
                                flag="NSSCTF{brief_meta}", problem_id=2350,
                                meta=False, brief_platform=True)
        self.assertFalse((solve / "state" / "platform.json").exists())
        self.login_ok()
        proc = self.run_cli("submit-flag", "--solve", str(solve), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        task = json.loads(proc.stdout)
        self.assertEqual(task["challenge_id"], 2350)
        self.assertEqual(task["url"], "https://www.nssctf.cn/problem/2350")
        self.assertIn("nssctf-2350-login-normal", task["title"])

    def test_missing_challenge_id_rejected_and_pending_task_refreshed(self) -> None:
        solve = self.make_solve("nssctf-9999-noid", flag="NSSCTF{no_id}",
                                problem_id=9999, meta=False, brief_platform=False)
        self.login_ok()
        bad = self.run_cli("submit-flag", "--solve", str(solve))
        self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
        self.assertIn("缺少 challenge_id", bad.stdout)
        self.assertFalse((solve / "state" / "submit_task.json").exists())

        # Simulate a legacy pending task created with null metadata.
        task_path = solve / "state" / "submit_task.json"
        task_path.write_text(json.dumps({
            "task_id": "sub-legacy-1", "status": "pending_mcp", "attempts": 0,
            "challenge_id": None, "title": "nssctf-9999-noid", "url": "",
            "flag": "NSSCTF{no_id}", "flag_hash": "x", "source": "script",
            "mode": "mcp", "platform": "nssctf", "result": None, "summary": "",
        }, ensure_ascii=False), encoding="utf-8")
        # Brief now carries platform metadata -> existing pending task is refreshed.
        brief = solve / "00-brief.md"
        brief.write_text(
            brief.read_text(encoding="utf-8")
            + "- 平台题号：NSSCTF 9999\n- 题目链接：https://www.nssctf.cn/problem/9999\n",
            encoding="utf-8",
        )
        fixed = self.run_cli("submit-flag", "--solve", str(solve), "--json")
        self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
        refreshed = json.loads(fixed.stdout)
        self.assertTrue(refreshed["already_pending"])
        self.assertEqual(refreshed["challenge_id"], 9999)
        self.assertEqual(refreshed["url"], "https://www.nssctf.cn/problem/9999")
        saved = json.loads(task_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["challenge_id"], 9999)
        self.assertEqual(saved["task_id"], "sub-legacy-1")

    def test_submit_result_already_solved_is_accepted(self) -> None:
        solve = self.make_solve()
        self.login_ok()
        task = json.loads(self.run_cli("submit-flag", "--solve", str(solve), "--json").stdout)
        proc = self.run_cli("submit-result", "--task", task["task_id"],
                            "--result", "already_solved",
                            "--summary", "page already shows 已解出")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("already_solved", proc.stdout)
        saved = json.loads((solve / "state" / "submit_task.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "accepted")
        self.assertEqual(saved["result"], "already_solved")
        self.assertEqual(saved["attempts"], 1)
        self.assertIn("already_solved",
                      (solve / "journal.md").read_text(encoding="utf-8"))

    def _create_task(self, solve: Path) -> dict:
        created = self.run_cli("submit-flag", "--solve", str(solve), "--json")
        self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
        return json.loads(created.stdout)

    def _advance_retry(self, solve: Path, tid: str) -> None:
        """Drop the due timestamp so the CLI can clear waiting_retry without sleeping."""
        task_path = solve / "state" / "submit_task.json"
        saved = json.loads(task_path.read_text(encoding="utf-8"))
        saved["next_retry_at"] = 0
        saved["next_retry_at_iso"] = "1970-01-01T00:00:00+00:00"
        task_path.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
        ready = self.run_cli("submit-retry", "--task", tid)
        self.assertEqual(ready.returncode, 0, ready.stdout + ready.stderr)
        self.assertIn("NEXT_ACTION: mcp_submit_once", ready.stdout)

    def _exhaust(self, solve: Path, tid: str) -> None:
        for _ in range(5):
            proc = self.run_cli("submit-fail", "--task", tid, "--kind", "timeout",
                                "--summary", "page timeout")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self._advance_retry(solve, tid)
        last = self.run_cli("submit-fail", "--task", tid, "--kind", "timeout",
                            "--summary", "page timeout")
        self.assertEqual(last.returncode, 4, last.stdout + last.stderr)

    def test_transient_failure_gradient_retries_then_human_decision(self) -> None:
        solve = self.make_solve()
        self.login_ok()
        task = self._create_task(solve)
        tid = task["task_id"]
        task_path = solve / "state" / "submit_task.json"
        expected = [5, 10, 20, 40, 60]
        for i, delay in enumerate(expected, start=1):
            proc = self.run_cli("submit-fail", "--task", tid, "--kind", "timeout",
                                "--summary", "navigation timeout")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn(f"WAIT_SECONDS: {delay}", proc.stdout)
            self.assertIn("WAIT_SOURCE: gradient", proc.stdout)
            self.assertIn(f"已安排第 {i}/5 次重试", proc.stdout)
            saved = json.loads(task_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "waiting_retry")
            self.assertEqual(saved["attempts"], i)
            self.assertEqual(saved["retry_count"], i)
            self.assertEqual(saved["last_wait_seconds"], delay)
            self.assertEqual(saved["last_wait_source"], "gradient")
            self.assertEqual(saved["last_failure_kind"], "timeout")
            self.assertGreater(saved["next_retry_at"], 0)

            early = self.run_cli("submit-retry", "--task", tid, "--no-wait")
            self.assertEqual(early.returncode, 0, early.stdout + early.stderr)
            self.assertIn("WAIT_SECONDS:", early.stdout)
            self.assertIn("NEXT_ACTION: wait_then_mcp_submit", early.stdout)
            self.assertEqual(json.loads(task_path.read_text(encoding="utf-8"))["status"],
                             "waiting_retry")

            # duplicate submit-flag must return the waiting task, never create a new one
            dup = self.run_cli("submit-flag", "--solve", str(solve))
            self.assertEqual(dup.returncode, 0, dup.stdout + dup.stderr)
            self.assertIn(tid, dup.stdout)
            self.assertIn("已有待执行任务，不重复创建", dup.stdout)
            self.assertEqual(json.loads(task_path.read_text(encoding="utf-8"))["task_id"], tid)

            self._advance_retry(solve, tid)
            self.assertEqual(json.loads(task_path.read_text(encoding="utf-8"))["status"],
                             "pending_mcp")

        last = self.run_cli("submit-fail", "--task", tid, "--kind", "timeout",
                            "--summary", "still timing out")
        self.assertEqual(last.returncode, 4, last.stdout + last.stderr)
        self.assertIn("[HUMAN_DECISION_REQUIRED]", last.stdout)
        self.assertIn("1. 手工提交", last.stdout)
        self.assertIn("2. 使用脚本强行提交", last.stdout)
        self.assertIn("已执行尝试：6 次", last.stdout)
        saved = json.loads(task_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "human_decision")
        self.assertEqual(saved["attempts"], 6)
        self.assertEqual(saved["retry_count"], 5)
        self.assertIsNone(saved["next_retry_at"])
        self.assertEqual(len(saved["failure_history"]), 6)
        events = [e["event"] for e in self.solve_events(solve)]
        self.assertEqual(events.count("flag_submit_retry_scheduled"), 5)
        self.assertIn("flag_submit_retry_exhausted", events)
        self.assertIn("flag_submit_manual_required", events)
        journal = (solve / "journal.md").read_text(encoding="utf-8")
        self.assertIn("重试 5 次后仍失败", journal)

        # exhausted task is returned as-is and never silently retried
        again = self.run_cli("submit-flag", "--solve", str(solve))
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("[HUMAN_DECISION_REQUIRED]", again.stdout)
        self.assertIn(tid, again.stdout)
        self.assertEqual(json.loads(task_path.read_text(encoding="utf-8"))["task_id"], tid)

    def test_platform_specified_wait_overrides_gradient_cap(self) -> None:
        solve = self.make_solve("nssctf-4601-wait")
        self.login_ok()
        task = self._create_task(solve)
        tid = task["task_id"]
        first = self.run_cli("submit-fail", "--task", tid, "--kind", "rate_limit",
                             "--summary", "操作频繁，请等待 37 秒后重试")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn("WAIT_SECONDS: 37", first.stdout)
        self.assertIn("WAIT_SOURCE: platform", first.stdout)
        saved = json.loads((solve / "state" / "submit_task.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["last_wait_seconds"], 37.0)
        self.assertEqual(saved["last_wait_source"], "platform")
        self.assertEqual(saved["last_failure_kind"], "rate_limit")

        self._advance_retry(solve, tid)
        second = self.run_cli("submit-fail", "--task", tid, "--kind", "rate_limit",
                              "--summary", "请等待 2 分钟后再试")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("WAIT_SECONDS: 120", second.stdout)
        self.assertIn("WAIT_SOURCE: platform", second.stdout)
        saved = json.loads((solve / "state" / "submit_task.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["last_wait_seconds"], 120.0)
        self.assertGreater(saved["last_wait_seconds"], 60.0)

        explicit = self.run_cli("submit-fail", "--task", tid, "--kind", "timeout",
                                "--summary", "timeout", "--wait-seconds", "9")
        self.assertEqual(explicit.returncode, 1, explicit.stdout + explicit.stderr)
        self.assertIn("等待重试", explicit.stdout)

    def test_error_result_enters_retry_and_explicit_rejected_does_not(self) -> None:
        solve = self.make_solve("nssctf-4602-error")
        self.login_ok()
        task = self._create_task(solve)
        err = self.run_cli("submit-result", "--task", task["task_id"], "--result", "error",
                           "--summary", "gateway timeout", "--kind", "server_error")
        self.assertEqual(err.returncode, 0, err.stdout + err.stderr)
        self.assertIn("WAIT_SECONDS: 5", err.stdout)
        saved = json.loads((solve / "state" / "submit_task.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "waiting_retry")
        self.assertEqual(saved["last_failure_kind"], "server_error")

        solve2 = self.make_solve("nssctf-4603-reject")
        task2 = self._create_task(solve2)
        rej = self.run_cli("submit-result", "--task", task2["task_id"], "--result", "rejected",
                           "--summary", "flag incorrect")
        self.assertEqual(rej.returncode, 1, rej.stdout + rej.stderr)
        saved2 = json.loads((solve2 / "state" / "submit_task.json").read_text(encoding="utf-8"))
        self.assertEqual(saved2["status"], "failed")
        self.assertEqual(saved2["attempts"], 1)
        self.assertEqual(saved2["failure_history"], [])

    def test_human_decision_manual_and_script_are_never_auto_executed(self) -> None:
        solve = self.make_solve("nssctf-4604-manual")
        self.login_ok()
        t1 = self._create_task(solve)
        self._exhaust(solve, t1["task_id"])
        manual = self.run_cli("submit-decision", "--task", t1["task_id"], "--choice", "1")
        self.assertEqual(manual.returncode, 0, manual.stdout + manual.stderr)
        self.assertIn("请人工提交 flag", manual.stdout)
        self.assertIn("NSSCTF{demo_flag}", manual.stdout)
        saved = json.loads((solve / "state" / "submit_task.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "human_manual")
        self.assertEqual(saved["human_choice"], "manual")

        solve2 = self.make_solve("nssctf-4605-script", problem_id=4605)
        t2 = self._create_task(solve2)
        self._exhaust(solve2, t2["task_id"])
        script = self.run_cli("submit-decision", "--task", t2["task_id"], "--choice", "2")
        self.assertEqual(script.returncode, 0, script.stdout + script.stderr)
        self.assertIn("[HUMAN_SCRIPT]", script.stdout)
        self.assertIn("scripts/nssctf_submit.py", script.stdout)
        self.assertIn("--pid 4605", script.stdout)
        self.assertIn("--yes", script.stdout)
        self.assertIn("leader 不执行", script.stdout)
        self.assertNotIn("rtoken", script.stdout.lower())
        saved2 = json.loads((solve2 / "state" / "submit_task.json").read_text(encoding="utf-8"))
        self.assertEqual(saved2["status"], "human_script")
        self.assertEqual(saved2["human_choice"], "script")
        self.assertNotIn("token", json.dumps(saved2, ensure_ascii=False).lower())
        # recording the human's result finishes the task
        done = self.run_cli("submit-result", "--task", t2["task_id"], "--result", "accepted",
                            "--summary", "human-run script accepted")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        saved2 = json.loads((solve2 / "state" / "submit_task.json").read_text(encoding="utf-8"))
        self.assertEqual(saved2["status"], "accepted")

    def test_static_no_rtoken_or_login_endpoint(self) -> None:
        text = (self.scripts / "nssctf.py").read_text(encoding="utf-8")
        self.assertNotIn("rtoken", text.lower())
        self.assertNotIn("/api/user/login/", text)
        self.assertNotIn("NSSCTF_RTOKEN", text)


if __name__ == "__main__":
    unittest.main()
