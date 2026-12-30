#!/usr/bin/env python3
"""Tests for the human-run NSSCTF direct-submit script (legacy rtoken/API path)."""
from __future__ import annotations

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

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


class MockNssHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # silence test output
        return

    def _send(self, code: int, payload: dict):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        srv = self.server
        srv.requests.append({
            "path": self.path,
            "cookie": self.headers.get("Cookie", ""),
            "body": raw,
        })
        if self.path == "/api/user/login/":
            self._send(200, {"code": 200, "data": {"token": srv.login_token}})
            return
        if self.path == "/api/problem/submit/4502/":
            if srv.expected_token and srv.expected_token not in self.headers.get("Cookie", ""):
                self._send(401, {"code": 201, "message": "unauthorized"})
                return
            self._send(200, {"code": 200, "data": {"message": "Correct"}})
            return
        self._send(404, {"code": 404, "message": "not found"})


class NssSubmitScriptCase(unittest.TestCase):
    TOKEN = "secret-token-value-9f3c"
    LOGIN_TOKEN = "secret-login-token-7a2e"
    PASSWORD = "secret-password-123"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        shutil.copytree(SCRIPTS, self.root / "scripts")
        self.solves = self.root / "solves"
        self.solves.mkdir()
        self.scripts = self.root / "scripts"
        self.solve = self.solves / "nssctf-4502-rce-plus"
        for sub in ("artifacts", "work", "scripts", "facts", "state"):
            (self.solve / sub).mkdir(parents=True, exist_ok=True)
        (self.solve / "00-brief.md").write_text(
            "# nssctf-4502-rce-plus\n- flag 格式：NSSCTF{...}\n"
            "- 平台题号：NSSCTF 4502\n- 题目链接：https://www.nssctf.cn/problem/4502\n",
            encoding="utf-8",
        )
        (self.solve / "journal.md").write_text(
            "现象：x\n判断：y\n动作：z\n结果：w\n", encoding="utf-8")
        (self.solve / "flag.txt").write_text("NSSCTF{demo_flag}\n", encoding="utf-8")
        (self.solve / "facts" / "index.json").write_text(
            json.dumps({"generated_at": "", "facts": []}), encoding="utf-8")
        (self.solve / "state" / "platform.json").write_text(json.dumps({
            "platform": "nssctf", "problem_id": 4502, "title": "demo",
            "url": "https://www.nssctf.cn/problem/4502",
        }), encoding="utf-8")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MockNssHandler)
        self.server.requests = []
        self.server.login_token = self.LOGIN_TOKEN
        self.server.expected_token = ""
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._old_env = {k: os.environ.get(k) for k in
                         ("NSSCTF_RTOKEN", "NSSCTF_USERNAME", "NSSCTF_PASSWORD",
                          "NSSCTF_BASE_URL")}
        for key in self._old_env:
            os.environ.pop(key, None)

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

    def run_cli(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        full = dict(os.environ)
        full.update(env or {})
        return subprocess.run(
            [sys.executable, str(self.scripts / "nssctf_submit.py"), *args],
            capture_output=True, text=True, cwd=str(self.root), input="", env=full,
        )

    def test_dry_run_needs_no_credentials(self) -> None:
        proc = self.run_cli(str(self.solve), "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("[dry-run]", proc.stdout)
        self.assertEqual(self.server.requests, [])

    def test_env_token_submits_once_without_leaking_token(self) -> None:
        self.server.expected_token = self.TOKEN
        proc = self.run_cli(
            str(self.solve), "--yes", "--base-url", self.base_url,
            "--token-file", str(self.root / "unused_token_file"),
            env={"NSSCTF_RTOKEN": self.TOKEN},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("result=accepted", proc.stdout)
        self.assertNotIn(self.TOKEN, proc.stdout + proc.stderr)
        self.assertEqual(len(self.server.requests), 1)
        self.assertEqual(self.server.requests[0]["path"], "/api/problem/submit/4502/")
        self.assertIn("NSSCTF{demo_flag}", self.server.requests[0]["body"])
        self.assertIn(self.TOKEN, self.server.requests[0]["cookie"])
        self.assertEqual(
            (self.root / "unused_token_file").read_text(encoding="utf-8").strip(),
            self.TOKEN,
        )

    def test_credential_login_fallback_persists_token_safely(self) -> None:
        self.server.expected_token = self.LOGIN_TOKEN
        token_file = self.root / "token_out"
        cred_file = self.root / "cred.json"
        cred_file.write_text(json.dumps({
            "username": "demo_user", "password": self.PASSWORD,
        }), encoding="utf-8")
        proc = self.run_cli(
            str(self.solve), "--yes", "--base-url", self.base_url,
            "--token-file", str(token_file), "--cred-file", str(cred_file),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("result=accepted", proc.stdout)
        combined = proc.stdout + proc.stderr
        for secret in (self.LOGIN_TOKEN, self.PASSWORD, "demo_user"):
            self.assertNotIn(secret, combined)
        self.assertEqual(token_file.read_text(encoding="utf-8").strip(), self.LOGIN_TOKEN)
        paths = [r["path"] for r in self.server.requests]
        self.assertEqual(paths, ["/api/user/login/", "/api/problem/submit/4502/"])
        self.assertIn(self.LOGIN_TOKEN, self.server.requests[-1]["cookie"])


if __name__ == "__main__":
    unittest.main()
