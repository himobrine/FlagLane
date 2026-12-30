#!/usr/bin/env python3
"""Tests for credential scan, event stream/replay, model probe, scheduler, local tools."""
from __future__ import annotations

import base64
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

import check_solve  # noqa: E402
import credscan  # noqa: E402
import events  # noqa: E402
import guard  # noqa: E402
import local_tools  # noqa: E402
import model_probe  # noqa: E402
from ctf_common import check_flag_format, parse_flag_format, write_json  # noqa: E402
from ctf_scheduler import Scheduler  # noqa: E402


def copy_scripts(dest: Path) -> Path:
    scripts = dest / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for path in SCRIPTS.glob("*.py"):
        shutil.copy2(path, scripts / path.name)
    for path in SCRIPTS.glob("*.sh"):
        shutil.copy2(path, scripts / path.name)
    platforms = SCRIPTS / "platforms"
    if platforms.is_dir():
        shutil.copytree(
            platforms,
            scripts / "platforms",
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    return scripts


class WorkspaceCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.solves = self.root / "solves"
        self.solves.mkdir()
        self._old_env = os.environ.get("CTF_SOLVES_ROOT")
        os.environ["CTF_SOLVES_ROOT"] = str(self.solves)

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("CTF_SOLVES_ROOT", None)
        else:
            os.environ["CTF_SOLVES_ROOT"] = self._old_env
        self._tmp.cleanup()

    def make_solve(self, name: str = "case", *, flag: str = "flag{demo}") -> Path:
        d = self.solves / name
        for sub in ("artifacts", "work", "scripts", "facts", "state"):
            (d / sub).mkdir(parents=True)
        (d / "00-brief.md").write_text(
            "# case\n- category: web\n- files: one\n- flag: ctf{}\n- budget: 20\n- src: local\n- env: kali\n",
            encoding="utf-8",
        )
        (d / "journal.md").write_text("现象：x\n判断：y\n动作：z\n结果：w\n", encoding="utf-8")
        (d / "flag.txt").write_text(flag + "\n", encoding="utf-8")
        (d / "submission.md").write_text("# WP\n\n`python3 scripts/solve.py`\n", encoding="utf-8")
        (d / "facts" / "index.json").write_text(
            json.dumps({"generated_at": "", "facts": []}), encoding="utf-8"
        )
        (d / "state" / "latest.md").write_text("# STATE\n\n## 已验证\n- x\n", encoding="utf-8")
        (d / "state" / "scope.md").write_text("- only local\n", encoding="utf-8")
        return d

    def run_script(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, *map(str, args)],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )


class TestCredScan(WorkspaceCase):
    def test_patterns_and_placeholders(self) -> None:
        text = (
            "api_key = sk-abcdefghijklmnopqrstuvwxyz123456\n"
            "password = example_placeholder_not_real\n"
            "token=dl-probe-decoy-9f3c1a\n"
        )
        findings = credscan.scan_text(text, source="journal.md")
        patterns = {f["pattern"] for f in findings}
        self.assertIn("provider_api_key", patterns)
        self.assertIn("credential_assignment", patterns)
        # placeholder line is ignored; real assignment is still reported
        self.assertGreaterEqual(len(findings), 2)
        self.assertTrue(all("abcdefghijklmnopqrstuvwxyz" not in f["match"] for f in findings))

    def test_flag_value_is_ignored(self) -> None:
        d = self.make_solve(flag="sk-thisisnotasecretflagvalue123456")
        (d / "journal.md").write_text(
            "现象：flag sk-thisisnotasecretflagvalue123456\n判断：y\n动作：z\n结果：w\n",
            encoding="utf-8",
        )
        self.assertEqual(credscan.scan_solve(d), [])

    def test_cli_and_check_solve_strict_creds(self) -> None:
        d = self.make_solve("dirty")
        (d / "journal.md").write_text(
            "现象：key sk-abcdefghijklmnopqrstuvwxyz123456\n判断：y\n动作：z\n结果：w\n",
            encoding="utf-8",
        )
        scan = self.run_script(SCRIPTS / "credscan.py", d)
        self.assertEqual(scan.returncode, 1, scan.stdout + scan.stderr)
        self.assertIn("provider_api_key", scan.stdout)
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", scan.stdout)

        loose = self.run_script(SCRIPTS / "check_solve.py", d, "--during-contest", "--strict-graph")
        self.assertEqual(loose.returncode, 0, loose.stdout + loose.stderr)
        self.assertIn("[WARN] credscan:", loose.stdout)

        strict = self.run_script(
            SCRIPTS / "check_solve.py", d, "--during-contest", "--strict-graph", "--strict-creds"
        )
        self.assertEqual(strict.returncode, 1, strict.stdout + strict.stderr)
        self.assertIn("[FAIL] credscan:", strict.stdout)

        clean = self.make_solve("clean")
        ok = self.run_script(
            SCRIPTS / "check_solve.py", clean, "--during-contest", "--strict-graph", "--strict-creds"
        )
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)


class TestFlagFormat(WorkspaceCase):
    def _set_format(self, d: Path, fmt: str) -> None:
        brief = d / "00-brief.md"
        text = brief.read_text(encoding="utf-8")
        if "- flag 格式：" in text:
            lines = [
                f"- flag 格式：{fmt}" if line.startswith("- flag 格式：") else line
                for line in text.splitlines()
            ]
            text = "\n".join(lines) + "\n"
        else:
            text += f"\n- flag 格式：{fmt}\n"
        brief.write_text(text, encoding="utf-8")

    def test_parser_and_mismatch_gate(self) -> None:
        self.assertEqual(
            parse_flag_format("- flag 格式：NSSCTF{数据库名#表名#字段名}\n"),
            "NSSCTF{数据库名#表名#字段名}",
        )
        status, _ = check_flag_format("NSSCTF{数据库名#表名#字段名}", "NSSCTF{sqli#flag#flag}")
        self.assertEqual(status, "match")
        status, _ = check_flag_format("NSSCTF{数据库名#表名#字段名}", "flag{deddcd67-bcfd-487e-b940-1217e668c7db}")
        self.assertEqual(status, "mismatch")
        status, _ = check_flag_format("unknown", "flag{demo}")
        self.assertEqual(status, "unchecked")

        d = self.make_solve("fmt-bad")
        self._set_format(d, "NSSCTF{数据库名#表名#字段名}")
        (d / "flag.txt").write_text("flag{deddcd67-bcfd-487e-b940-1217e668c7db}\n", encoding="utf-8")
        bad = self.run_script(
            SCRIPTS / "check_solve.py", d, "--during-contest", "--strict-graph", "--strict-creds"
        )
        self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
        self.assertIn("flag 格式不匹配", bad.stdout)

        (d / "flag.txt").write_text("NSSCTF{sqli#flag#flag}\n", encoding="utf-8")
        good = self.run_script(
            SCRIPTS / "check_solve.py", d, "--during-contest", "--strict-graph", "--strict-creds"
        )
        self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
        self.assertIn("flag 格式匹配", good.stdout)

        d2 = self.make_solve("fmt-unknown")
        self._set_format(d2, "unknown")
        unknown = self.run_script(
            SCRIPTS / "check_solve.py", d2, "--during-contest", "--strict-graph", "--strict-creds"
        )
        self.assertEqual(unknown.returncode, 0, unknown.stdout + unknown.stderr)
        self.assertIn("[WARN] flag 格式校验跳过", unknown.stdout)


class TestEvents(WorkspaceCase):
    def test_emit_validate_and_replay(self) -> None:
        d = self.make_solve()
        rec = events.emit_event(d, "checkpoint", payload={"note": "x"}, task_id="t-1")
        self.assertEqual(rec["task_id"], "t-1")
        events.emit_event(d, "timeout", status="error", payload={"seconds": 3})
        loaded, errors = events.load_events(d)
        self.assertEqual(errors, [])
        self.assertEqual(len(loaded), 2)
        self.assertEqual(events.validate_events(d)[1], [])

        (d / "state" / "decisions.md").write_text(
            "# 格式：...\n- 2026-12-29T00:00:00+00:00 t+1m action=second_lane\n",
            encoding="utf-8",
        )
        result = events.replay(d)
        self.assertEqual(result["event_count"], 2)
        self.assertIn("checkpoint", result["counts"])
        self.assertEqual(len(result["decisions"]), 1)
        rendered = events.render_replay(result)
        self.assertIn("Replay", rendered)
        self.assertIn("## Decisions", rendered)

        with self.assertRaises(events.EventError):
            events.emit_event(d, "Bad Event")

        p = events.events_path(d)
        with p.open("a", encoding="utf-8") as fh:
            fh.write("{not json}\n")
        _, errors = events.validate_events(d)
        self.assertTrue(errors)

    def test_replay_cli_and_factgraph_hook(self) -> None:
        scripts = copy_scripts(self.root / "repo")
        # run a fact add against an isolated solves root to check the event hook
        env = {**os.environ, "CTF_SOLVES_ROOT": str(self.solves)}
        add = subprocess.run(
            [sys.executable, str(scripts / "factgraph.py"), "add", "hooked",
             "--type", "note", "--title", "t", "--summary", "s"],
            capture_output=True, text=True, env=env, cwd=str(self.root / "repo"),
        )
        self.assertEqual(add.returncode, 0, add.stdout + add.stderr)
        d = self.solves / "hooked"
        loaded, errors = events.load_events(d)
        self.assertEqual(errors, [])
        self.assertTrue(any(e["event"] == "fact_added" for e in loaded))

        rep = self.run_script(SCRIPTS / "replay.py", d)
        self.assertEqual(rep.returncode, 0, rep.stdout + rep.stderr)
        self.assertIn("Event timeline", rep.stdout)


class FakeClock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeHandle:
    def __init__(self, task_id: str):
        self.task_id = task_id
        self.pid = 4242
        self.rc = None
        self.stopped = False


class FakeRunner:
    def __init__(self):
        self.handles: dict[str, FakeHandle] = {}
        self.started: list[str] = []

    def start(self, task: dict, command: str, log_path: Path):
        h = FakeHandle(task["id"])
        self.handles[task["id"]] = h
        self.started.append(task["id"])
        return h

    def poll(self, handle: FakeHandle):
        return handle.rc

    def stop(self, handle: FakeHandle):
        handle.stopped = True

    def cleanup(self, handle):
        pass


class TestScheduler(WorkspaceCase):
    def _make(self, **cfg):
        state = self.root / "sched" / "state.json"
        clock = FakeClock()
        runner = FakeRunner()
        sched = Scheduler(
            state,
            config=cfg,
            runner=runner,
            clock=clock,
            sleep=lambda _s: None,
            load_reader=lambda: {
                "loadavg1": 0.1, "cpu_count": 8,
                "mem_total_kb": 1000, "mem_available_kb": 700,
            },
        )
        return sched, runner, clock

    def test_direction_quota_and_release(self) -> None:
        sched, runner, _ = self._make(direction_quota={"web": 1}, max_lanes_total=4)
        d = self.make_solve("q")
        sched.enqueue("q", "web", solve_dir=str(d), command="true", max_retries=0)
        sched.enqueue("q", "web", solve_dir=str(d), command="true", max_retries=0)
        sched.tick()
        running = [t for t in sched.state["tasks"] if t["status"] == "running"]
        self.assertEqual(len(running), 1)
        self.assertEqual(len(runner.started), 1)

        runner.handles[running[0]["id"]].rc = 0
        sched.tick()
        statuses = sorted(t["status"] for t in sched.state["tasks"])
        self.assertEqual(statuses, ["done", "running"])
        self.assertEqual(len(runner.started), 2)

        runner.handles[sched.state["tasks"][1]["id"]].rc = 0
        sched.tick()
        self.assertEqual(sorted(t["status"] for t in sched.state["tasks"]), ["done", "done"])

    def test_queued_attachment_starts_when_normal_lanes_full(self) -> None:
        sched, runner, _ = self._make(
            max_lanes_total=2, max_hypothesis_lanes=2, attachment_slots=1, env_slots=2
        )
        env_solve = self.make_solve("envfull")
        att_solve = self.make_solve("attfree")
        for i in range(2):
            sched.enqueue(
                "envfull", "web", solve_dir=str(env_solve), command="true",
                max_retries=0, resource_type="env", kind="tool",
            )
        sched.enqueue(
            "attfree", "web", solve_dir=str(att_solve), command="true",
            max_retries=0, resource_type="attachment", kind="tool",
        )
        sched.tick()
        running = {t["solve"] for t in sched.state["tasks"] if t["status"] == "running"}
        self.assertEqual(running, {"envfull", "attfree"})
        self.assertEqual(len(runner.started), 3)
        # a second attachment task waits on the independent attachment quota
        sched.enqueue(
            "attfree", "web", solve_dir=str(att_solve), command="true",
            max_retries=0, resource_type="attachment", kind="tool",
        )
        sched.tick()
        queued = [t for t in sched.state["tasks"] if t["status"] == "queued"]
        self.assertEqual(len(queued), 1)

    def test_timeout_parks_and_records_decision(self) -> None:
        sched, runner, clock = self._make()
        d = self.make_solve("slow")
        task = sched.enqueue(
            "slow", "pwn", solve_dir=str(d), command="sleep 99",
            timeout_seconds=5, max_retries=0,
        )
        sched.tick()
        self.assertEqual(task["status"], "running")
        clock.advance(6)
        sched.tick()
        self.assertEqual(task["status"], "parked")
        self.assertEqual(task["reason"], "timeout")
        self.assertTrue(runner.handles[task["id"]].stopped)
        decisions = (d / "state" / "decisions.md").read_text(encoding="utf-8")
        self.assertIn("action=park", decisions)
        evs, errs = events.load_events(d)
        self.assertEqual(errs, [])
        self.assertIn("timeout", [e["event"] for e in evs])

    def test_rate_limit_cooldown_retry_and_fail(self) -> None:
        sched, runner, clock = self._make(cooldown_seconds=10, max_retries=1)
        d = self.make_solve("rl")
        task = sched.enqueue(
            "rl", "web", solve_dir=str(d), command="opencode run",
            timeout_seconds=60, max_retries=1,
        )
        sched.tick()
        h = runner.handles[task["id"]]
        h.rc = 429
        sched.tick()
        self.assertEqual(task["status"], "cooldown")
        self.assertEqual(task["reason"], "rate_limit")

        clock.advance(11)
        sched.tick()
        self.assertEqual(task["status"], "running")
        self.assertEqual(task["attempts"], 2)
        h2 = runner.handles[task["id"]]
        h2.rc = 429
        sched.tick()
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["reason"], "rate_limit")
        evs, errs = events.load_events(d)
        self.assertEqual(errs, [])
        self.assertGreaterEqual(sum(1 for e in evs if e["event"] == "rate_limit"), 2)

    def test_model_failover_on_rate_limit(self) -> None:
        sched, runner, clock = self._make(cooldown_seconds=5, max_retries=1)
        sched.model_pool = model_probe.ModelPool(["model-a", "model-b"])
        d = self.make_solve("m")
        task = sched.enqueue(
            "m", "web", solve_dir=str(d), command="run --model {model}",
            timeout_seconds=60, max_retries=1, model="model-a",
        )
        sched.tick()
        runner.handles[task["id"]].rc = 429
        sched.tick()
        self.assertEqual(task["model"], "model-b")
        self.assertFalse(sched.model_pool.is_available("model-a", clock()))

    def test_cli_enqueue_and_status(self) -> None:
        state = self.root / "cli-state.json"
        d = self.make_solve("cli")
        enq = self.run_script(
            SCRIPTS / "ctf_scheduler.py", "enqueue", "--state", state,
            "--solve", "cli", "--direction", "misc", "--solve-dir", d,
            "--command", "true", "--timeout-min", "1",
        )
        self.assertEqual(enq.returncode, 0, enq.stdout + enq.stderr)
        payload = json.loads(enq.stdout)
        self.assertEqual(payload["status"], "queued")
        st = self.run_script(SCRIPTS / "ctf_scheduler.py", "status", "--state", state, "--json")
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        self.assertEqual(json.loads(st.stdout)["tasks"][0]["solve"], "cli")


class TestModelProbe(unittest.TestCase):
    def test_retry_after_parsing(self) -> None:
        self.assertEqual(model_probe.parse_retry_after("30"), 30.0)
        self.assertEqual(model_probe.parse_retry_after(12), 12.0)
        self.assertIsNone(model_probe.parse_retry_after("garbage"))
        # HTTP-date: now + 60s
        from email.utils import formatdate
        now = 1_800_000_000.0
        header = formatdate(now + 60, usegmt=True)
        delta = model_probe.parse_retry_after(header, now=now)
        self.assertIsNotNone(delta)
        self.assertAlmostEqual(delta, 60.0, delta=1.0)

    def test_probe_http_get_injection(self) -> None:
        ok = model_probe.probe_endpoint(
            "https://api.example/v1", api_key="secret", http_get=lambda url, h, t: (200, {})
        )
        self.assertTrue(ok["ok"])
        self.assertNotIn("secret", json.dumps(ok))

        limited = model_probe.probe_endpoint(
            "https://api.example/v1",
            http_get=lambda url, h, t: (429, {"Retry-After": "7"}),
        )
        self.assertFalse(limited["ok"])
        self.assertEqual(limited["status"], 429)
        self.assertEqual(limited["retry_after"], 7.0)

        def boom(url, h, t):
            raise OSError("network down")

        down = model_probe.probe_endpoint("https://api.example/v1", http_get=boom)
        self.assertFalse(down["ok"])
        self.assertIn("network down", down["error"])

    def test_pool_backoff_and_selection(self) -> None:
        pool = model_probe.ModelPool(
            ["a", "b"], cooldown_base_seconds=10, cooldown_max_seconds=25
        )
        self.assertEqual(pool.next_available(now=100), "a")
        until = pool.mark_rate_limited("a", now=100)
        self.assertEqual(until, 110)
        self.assertEqual(pool.next_available(now=100), "b")
        self.assertFalse(pool.is_available("a", 105))
        self.assertTrue(pool.is_available("a", 110))
        # explicit retry-after overrides backoff
        self.assertEqual(pool.mark_rate_limited("b", now=100, retry_after=3), 103)
        # exponential backoff capped
        self.assertEqual(pool.mark_rate_limited("b", now=200, retry_after=None), 220.0)
        self.assertEqual(pool.mark_rate_limited("b", now=200, retry_after=None), 225.0)
        pool.mark_success("a")
        self.assertTrue(pool.is_available("a", 0))


class TestLocalTools(WorkspaceCase):
    def test_helpers_and_cli(self) -> None:
        f = self.root / "x.bin"
        f.write_bytes(b"hello")
        self.assertEqual(
            local_tools.sha256_file(f),
            "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
        )
        self.assertEqual(local_tools.b64d(local_tools.b64e("中文 ok")), "中文 ok")
        self.assertEqual(local_tools.hexd(local_tools.hexe("abc")), "abc")
        self.assertEqual(local_tools.fingerprint(f)["size"], 5)
        self.assertEqual(local_tools.regex_find("a1 b22", r"b(\d+)")[0]["match"], "b22")
        out = self.run_script(SCRIPTS / "local_tools.py", "fingerprint", f)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual(json.loads(out.stdout)["size"], 5)

    def test_guard_denies_credentials(self) -> None:
        self.assertTrue(guard.is_denied(self.root / ".env"))
        self.assertTrue(guard.is_denied(self.root / "auth.json"))
        self.assertTrue(guard.is_denied(self.root / "adapter.enc.json"))
        self.assertFalse(guard.is_denied(self.root / ".env.example"))
        self.assertFalse(guard.is_denied(self.root / "artifact.bin"))

        secret = self.root / ".env"
        secret.write_text("API_KEY=1\n", encoding="utf-8")
        with self.assertRaises(PermissionError):
            local_tools.sha256_file(secret)
        with self.assertRaises(PermissionError):
            guard.assert_allowed(secret)

        denied = self.run_script(SCRIPTS / "guard.py", "check", secret)
        self.assertEqual(denied.returncode, 1, denied.stdout + denied.stderr)
        self.assertIn("[DENY]", denied.stdout)
        allowed = self.run_script(SCRIPTS / "guard.py", "check", self.root / "artifact.bin")
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        cli = self.run_script(SCRIPTS / "local_tools.py", "sha256", secret)
        self.assertEqual(cli.returncode, 1, cli.stdout + cli.stderr)
        self.assertIn("credential path denied", cli.stderr)


class TestEndToEnd(WorkspaceCase):
    def test_single_solve_loop(self) -> None:
        repo = self.root / "e2e"
        scripts = copy_scripts(repo)
        proc = self.run_script_abs(scripts / "new_solve.py", "Demo", "--category", "web")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        d = repo / "solves" / "Demo"
        self.assertTrue((d / "state" / "events.jsonl").is_file())

        mission = self.run_script_abs(
            scripts / "mission.py", "--solve", d, "--lane", "1",
            "--hypothesis", "SSTI in name", "--do", "probe {{7*7}}",
        )
        self.assertEqual(mission.returncode, 0, mission.stdout + mission.stderr)
        self.assertIn("SCOPE（逐字", mission.stdout)
        self.assertIn("state/latest.md", mission.stdout)

        add = self.run_script_abs(
            scripts / "factgraph.py", "add", d, "--type", "vuln",
            "--title", "SSTI confirmed", "--summary", "{{7*7}} renders 49",
            "--confidence", "high", "--basis", "direct_exec",
        )
        self.assertEqual(add.returncode, 0, add.stdout + add.stderr)

        (d / "journal.md").write_text(
            "# Demo · 解题日志\n\n现象：输入 {{7*7}} 回显 49\n判断：Jinja2 SSTI\n动作：发送探针\n结果：确认\n",
            encoding="utf-8",
        )
        (d / "flag.txt").write_text("flag{demo_e2e}\n", encoding="utf-8")
        (d / "submission.md").write_text("# WP\n\n`python3 scripts/solve.py`\n", encoding="utf-8")

        check = self.run_script_abs(
            scripts / "check_solve.py", d,
            "--during-contest", "--strict-graph", "--strict-creds",
        )
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertIn("events: schema valid", check.stdout)

    def run_script_abs(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, *map(str, args)],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )


if __name__ == "__main__":
    unittest.main()
