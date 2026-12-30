#!/usr/bin/env python3
"""Tests for the P2 deterministic auto-submit gate (default OFF)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import auto_submit  # noqa: E402
import factgraph  # noqa: E402
from ctf_common import load_config, read_json  # noqa: E402


class MockCTFdHandler(BaseHTTPRequestHandler):
    server_version = "MockCTFd/1.0"

    def log_message(self, fmt, *args):  # silence test output
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {}
        srv = self.server
        srv.requests.append({
            "path": self.path,
            "authorization": self.headers.get("Authorization"),
            "body": body,
        })
        if srv.responses:
            spec = srv.responses.pop(0)
        else:
            spec = {"code": 200, "json": {"success": True, "data": {"status": "correct", "message": "Correct"}}}
        code = int(spec.get("code", 200))
        payload = spec.get("json")
        data = json.dumps(payload if payload is not None else {}).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (spec.get("headers") or {}).items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(data)


class AutoSubmitCase(unittest.TestCase):
    TOKEN = "ctfd_supersecrettoken_9f3c1a"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.solves = self.root / "solves"
        self.solves.mkdir()
        self._old_env = {k: os.environ.get(k) for k in
                         ("CTF_SOLVES_ROOT", "CTFD_URL", "CTFD_TOKEN",
                          "AUTO_SUBMIT_UNATTENDED_AUTHORIZED", "CTF_CHALLENGE_ID")}
        os.environ["CTF_SOLVES_ROOT"] = str(self.solves)
        os.environ.pop("CTF_CHALLENGE_ID", None)
        os.environ.pop("AUTO_SUBMIT_UNATTENDED_AUTHORIZED", None)
        for key in ("CTFD_URL", "CTFD_TOKEN"):
            os.environ.pop(key, None)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MockCTFdHandler)
        self.server.requests = []
        self.server.responses = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        os.environ["CTFD_URL"] = self.base_url
        os.environ["CTFD_TOKEN"] = self.TOKEN

        self.d = self.make_solve("case")

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        for key, val in self._old_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        self._tmp.cleanup()

    # ------------------------------------------------------------- fixtures

    def make_solve(self, name: str = "case", *, flag: str = "ctf{demo_flag}",
                   confidence: str = "high", basis: str = "direct_exec") -> Path:
        d = self.solves / name
        for sub in ("artifacts", "work", "scripts", "facts", "state"):
            (d / sub).mkdir(parents=True)
        (d / "00-brief.md").write_text(
            f"# {name}\n- category: web\n- files: one\n- flag: ctf{{}}\n"
            f"- flag 格式：ctf{{...}}\n- budget: 20\n- src: local\n- env: kali\n",
            encoding="utf-8",
        )
        (d / "journal.md").write_text(
            "现象：x\n判断：y\n动作：z\n结果：w\n", encoding="utf-8")
        (d / "flag.txt").write_text(flag + "\n", encoding="utf-8")
        (d / "submission.md").write_text(
            f"# WP\n\n`python3 scripts/solve.py`\n\n`{flag}`\n", encoding="utf-8")
        (d / "scripts" / "solve.py").write_text("print('ok')\n", encoding="utf-8")
        (d / "state" / "latest.md").write_text("# STATE\n\n## 已验证\n- x\n", encoding="utf-8")
        (d / "state" / "scope.md").write_text("- only local\n", encoding="utf-8")
        factgraph.init_solve(d)
        factgraph.add_fact(
            d, "flag", flag, f"confirmed via direct_exec: {flag}",
            confidence=confidence, basis=basis,
        )
        return d

    def cfg(self, **overrides) -> dict:
        base = {
            "enabled": True,
            "mode": "confirm",
            "platform_whitelist": ["ctfd"],
            "require_check_solve_pass": True,
            "min_confidence": "high",
            "allowed_basis": ["direct_exec", "external"],
            "max_attempts_per_challenge": 1,
            "max_retries": 1,
            "cooldown_seconds": 0,
            "idempotency_key": "challenge_id+flag_hash",
            "rate_limit": {"per_minute": 10},
            "audit": True,
        }
        base.update(overrides)
        return base

    def submit(self, **kwargs):
        cfg = kwargs.pop("cfg", None) or self.cfg()
        kwargs.setdefault("challenge_id", "42")
        kwargs.setdefault("platform", "ctfd")
        kwargs.setdefault("yes", True)
        kwargs.setdefault("authorized_by", "test:operator")
        return auto_submit.submit(self.d, cfg=cfg, **kwargs)

    def list_files_text(self, d: Path) -> str:
        chunks = []
        for p in sorted(d.rglob("*")):
            if p.is_file():
                try:
                    chunks.append(p.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    pass
        return "\n".join(chunks)

    # --------------------------------------------------------------- tests

    def test_default_disabled_makes_no_request(self) -> None:
        cfg = load_config()["auto_submit"]
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["mode"], "confirm")
        res = self.submit(cfg=cfg, yes=True)
        self.assertEqual(res["result"], "rejected_policy")
        self.assertFalse(res["ok"])
        self.assertEqual(self.server.requests, [])
        events = (self.d / "state" / "events.jsonl").read_text(encoding="utf-8")
        self.assertIn("submit_rejected", events)
        self.assertIn("enabled=false", events)

    def test_platform_not_whitelisted(self) -> None:
        res = self.submit(cfg=self.cfg(platform_whitelist=["other"]))
        self.assertEqual(res["result"], "rejected_policy")
        self.assertIn("platform_whitelist", res["reason"])
        self.assertEqual(self.server.requests, [])

    def test_dry_run_records_only(self) -> None:
        res = self.submit(cfg=self.cfg(mode="dry_run"), yes=False)
        self.assertTrue(res["ok"])
        self.assertEqual(res["result"], "dry_run")
        self.assertEqual(self.server.requests, [])
        state = read_json(self.d / "state" / "auto_submit.json")
        self.assertEqual(len(state["submissions"]), 1)
        rec = next(iter(state["submissions"].values()))
        self.assertEqual(rec["result"], "dry_run")
        self.assertFalse(list((self.d / "facts").glob("submission_result-*.json")))
        events = [json.loads(l) for l in (self.d / "state" / "events.jsonl")
                  .read_text(encoding="utf-8").splitlines() if l.strip()]
        names = [e["event"] for e in events]
        self.assertIn("submit_candidate", names)
        self.assertIn("submit_requested", names)
        self.assertIn("submit_result", names)

    def test_confirm_requires_yes_or_tty(self) -> None:
        with mock.patch.object(sys, "stdin") as fake_stdin:
            fake_stdin.isatty.return_value = False
            res = self.submit(cfg=self.cfg(mode="confirm"), yes=False, authorized_by=None)
        self.assertEqual(res["result"], "rejected_policy")
        self.assertIn("confirm", res["reason"])
        self.assertEqual(self.server.requests, [])

    def test_confirm_yes_submits_and_audits(self) -> None:
        res = self.submit(cfg=self.cfg(mode="confirm"), yes=True, authorized_by="alice")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["result"], "accepted")
        self.assertEqual(len(self.server.requests), 1)
        req = self.server.requests[0]
        self.assertEqual(req["path"], "/api/v1/challenges/attempt")
        self.assertEqual(req["authorization"], f"Token {self.TOKEN}")
        self.assertEqual(req["body"]["challenge_id"], "42")
        self.assertEqual(req["body"]["submission"], "ctf{demo_flag}")

        # state
        state = read_json(self.d / "state" / "auto_submit.json")
        key = f"42:{hashlib.sha256(b'ctf{demo_flag}').hexdigest()}"
        rec = state["submissions"][key]
        self.assertEqual(rec["result"], "accepted")
        self.assertEqual(rec["authorized_by"], "alice")
        self.assertEqual(rec["mode"], "confirm")
        self.assertEqual(rec["platform"], "ctfd")

        # fact + journal + events
        facts = factgraph.load_facts(self.d)
        sr = [f for f in facts.values() if f["type"] == "submission_result"]
        self.assertEqual(len(sr), 1)
        self.assertIn("flag-001", sr[0]["parent_ids"])
        self.assertIn("result:accepted", sr[0]["tags"])
        self.assertIn("auto_submit 提交返回 accepted",
                      (self.d / "journal.md").read_text(encoding="utf-8"))

        events = [json.loads(l) for l in (self.d / "state" / "events.jsonl")
                  .read_text(encoding="utf-8").splitlines() if l.strip()]
        names = [e["event"] for e in events]
        for wanted in ("submit_candidate", "submit_requested", "submit_result"):
            self.assertIn(wanted, names)
        result_ev = [e for e in events if e["event"] == "submit_result"][0]
        for field in ("challenge_id", "flag_hash", "flag_source_fact_ids",
                      "confidence", "mode", "platform", "authorized_by",
                      "result", "response_summary", "ts"):
            self.assertIn(field, result_ev["payload"])

        # graph + check_solve still pass after submission_result fact
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "check_solve.py"), str(self.d),
             "--during-contest", "--strict-graph", "--strict-creds"],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("submission_result", proc.stdout)

    def test_unattended_requires_explicit_config_and_authorization(self) -> None:
        no_env = self.submit(cfg=self.cfg(mode="unattended"), authorized_by="bot")
        self.assertEqual(no_env["result"], "rejected_policy")
        self.assertIn("AUTO_SUBMIT_UNATTENDED_AUTHORIZED", no_env["reason"])
        self.assertEqual(self.server.requests, [])

        os.environ["AUTO_SUBMIT_UNATTENDED_AUTHORIZED"] = "1"
        wrong_cfg = self.submit(cfg=self.cfg(mode="confirm"), mode_arg="unattended",
                                authorized_by="bot")
        self.assertEqual(wrong_cfg["result"], "rejected_policy")
        self.assertIn("mode=unattended", wrong_cfg["reason"])
        self.assertEqual(self.server.requests, [])

        ok = self.submit(cfg=self.cfg(mode="unattended"), authorized_by="bot")
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["result"], "accepted")
        self.assertEqual(len(self.server.requests), 1)

    def test_candidate_gates(self) -> None:
        low = self.make_solve("low", flag="ctf{low_flag}", confidence="low")
        res = auto_submit.submit(low, challenge_id="1", cfg=self.cfg(), yes=True,
                                 authorized_by="t")
        self.assertEqual(res["result"], "rejected_policy")
        self.assertIn("flag fact", res["reason"])

        inf = self.make_solve("inf", flag="ctf{inf_flag}", basis="inference")
        res = auto_submit.submit(inf, challenge_id="1", cfg=self.cfg(), yes=True,
                                 authorized_by="t")
        self.assertEqual(res["result"], "rejected_policy")

        ext = self.make_solve("ext", flag="ctf{ext_flag}", basis="external")
        res = auto_submit.submit(ext, challenge_id="1",
                                 cfg=self.cfg(allowed_basis=["external_ref"]),
                                 yes=True, authorized_by="t")
        self.assertTrue(res["ok"], res)  # external_ref alias maps to external
        self.server.requests.clear()

        mismatch = self.make_solve("mismatch", flag="ctf{demo_flag}")
        (mismatch / "flag.txt").write_text("ctf{other}\n", encoding="utf-8")
        res = auto_submit.submit(mismatch, challenge_id="1", cfg=self.cfg(), yes=True,
                                 authorized_by="t")
        self.assertEqual(res["result"], "rejected_policy")
        self.assertIn("flag.txt", res["reason"])
        self.assertEqual(self.server.requests, [])

    def test_check_solve_failure_blocks_submit(self) -> None:
        (self.d / "submission.md").unlink()
        res = self.submit()
        self.assertEqual(res["result"], "rejected_policy")
        self.assertIn("check_solve.py", res["reason"])
        self.assertEqual(self.server.requests, [])

    def test_idempotent_replay_and_max_attempts(self) -> None:
        first = self.submit()
        self.assertTrue(first["ok"])
        self.assertEqual(len(self.server.requests), 1)
        second = self.submit()
        self.assertTrue(second["ok"])
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(second["result"], "accepted")
        self.assertEqual(len(self.server.requests), 1)

        # A different high-confidence candidate for the same challenge hits the cap.
        factgraph.add_fact(self.d, "flag", "ctf{second_flag}", "second candidate",
                           confidence="high", basis="direct_exec")
        (self.d / "flag.txt").write_text("ctf{second_flag}\n", encoding="utf-8")
        blocked = self.submit(fact_id="flag-002")
        self.assertEqual(blocked["result"], "rejected_policy")
        self.assertIn("次数已达上限", blocked["reason"])
        self.assertEqual(len(self.server.requests), 1)

    def test_rate_limit_retry_backoff(self) -> None:
        self.server.responses = [
            {"code": 429, "json": {"success": False, "message": "slow down"},
             "headers": {"Retry-After": "0"}},
            {"code": 200, "json": {"success": True,
                                   "data": {"status": "correct", "message": "Correct"}}},
        ]
        cfg = self.cfg(rate_limit={"per_minute": 2}, cooldown_seconds=0, max_retries=1)
        first = self.submit(cfg=cfg, now=1000.0)
        self.assertEqual(first["result"], "rate_limited")
        self.assertFalse(first["ok"])
        self.assertEqual(len(self.server.requests), 1)
        second = self.submit(cfg=cfg, now=1001.0)
        self.assertEqual(second["result"], "accepted")
        self.assertEqual(len(self.server.requests), 2)
        rec = second["record"]
        self.assertEqual(rec["attempts"], 2)

    def test_rejected_and_error_results(self) -> None:
        self.server.responses = [
            {"code": 200, "json": {"success": True,
                                   "data": {"status": "incorrect",
                                            "message": f"nope {self.TOKEN}"}}},
        ]
        res = self.submit()
        self.assertFalse(res["ok"])
        self.assertEqual(res["result"], "rejected")
        self.assertEqual(res["exit_code"], 1)
        self.assertIn("***", res["record"]["response_summary"])
        self.assertNotIn(self.TOKEN, self.list_files_text(self.d))
        sr = [f for f in factgraph.load_facts(self.d).values()
              if f["type"] == "submission_result"]
        self.assertEqual(len(sr), 1)
        self.assertIn("result:rejected", sr[0]["tags"])

        (self.d / "state" / "auto_submit.json").unlink()
        self.server.responses = [
            {"code": 500, "json": {"success": False, "message": "boom"}},
        ]
        err = self.submit(challenge_id="99")
        self.assertEqual(err["result"], "error")
        self.assertFalse(err["ok"])
        sr = [f for f in factgraph.load_facts(self.d).values()
              if f["type"] == "submission_result" and "99" in f["title"]]
        self.assertEqual(sr, [])  # transient error is not turned into a fact

    def test_credentials_never_leak(self) -> None:
        res = self.submit()
        self.assertTrue(res["ok"])
        blob = self.list_files_text(self.d)
        self.assertNotIn(self.TOKEN, blob)
        self.assertNotIn(self.TOKEN, json.dumps(res, ensure_ascii=False))
        ev = (self.d / "state" / "events.jsonl").read_text(encoding="utf-8")
        self.assertNotIn(self.TOKEN, ev)

    def test_cli_evaluate_and_disabled_submit(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "auto_submit.py"), "evaluate", str(self.d), "--json"],
            capture_output=True, text=True, cwd="/tmp",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["candidate"]["flag_hash"],
                         hashlib.sha256(b"ctf{demo_flag}").hexdigest())
        self.assertNotIn("ctf{demo_flag}", proc.stdout)

        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "auto_submit.py"), "submit", str(self.d),
             "--challenge-id", "42", "--yes"],
            capture_output=True, text=True, cwd="/tmp",
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("enabled=false", proc.stdout)
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main()
