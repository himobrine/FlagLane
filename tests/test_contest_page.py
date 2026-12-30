#!/usr/bin/env python3
"""Contest-page-only challenge snapshot and update diff."""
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

import contest_page  # noqa: E402

PAGE_URL = "https://ctf.example.com/contest/2026-final/challenges"


class ContestPageCase(unittest.TestCase):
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

    def run_cli(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "contest_page.py"), *map(str, args)],
            capture_output=True,
            text=True,
            cwd=str(self.root),
            env={**os.environ, "CTF_SOLVES_ROOT": str(self.solves)},
            input=stdin,
        )

    def write_data(self, name: str, data) -> Path:
        path = self.root / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def test_first_sync_records_and_second_detects_update(self) -> None:
        first = [
            {"id": "c1", "title": "Web One", "category": "web", "points": 100, "solved": True,
             "url": PAGE_URL + "/c1"},
            {"id": "c2", "title": "Crypto Two", "category": "crypto", "points": 200, "solved": False,
             "url": PAGE_URL + "/c2"},
        ]
        data_file = self.write_data("page.json", first)
        proc = self.run_cli("sync", PAGE_URL, "--platform", "custom-ctf",
                            "--data-file", data_file, "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        res = json.loads(proc.stdout)
        self.assertTrue(res["first_run"])
        self.assertEqual(res["total"], 2)
        self.assertEqual(len(res["added"]), 2)
        snap_path = Path(res["snapshot_path"])
        self.assertTrue(snap_path.is_file())
        self.assertIn("_platform/custom-ctf/contest-page-", str(snap_path))

        # unchanged re-check
        proc2 = self.run_cli("sync", PAGE_URL, "--platform", "custom-ctf",
                             "--data-file", data_file, "--json")
        res2 = json.loads(proc2.stdout)
        self.assertFalse(res2["first_run"])
        self.assertEqual((len(res2["added"]), len(res2["changed"]), len(res2["removed"])), (0, 0, 0))
        self.assertEqual(len(res2["unchanged"]), 2)
        self.assertEqual(res2["unchanged_solved"], ["c1"])

        # update: c2 changes points/solved, c3 is new, c1 removed
        updated = [
            {"id": "c2", "title": "Crypto Two", "category": "crypto", "points": 300, "solved": True,
             "url": PAGE_URL + "/c2"},
            {"id": "c3", "title": "Pwn Three", "category": "pwn", "points": 500, "solved": False,
             "url": PAGE_URL + "/c3"},
        ]
        data_file2 = self.write_data("page2.json", updated)
        proc3 = self.run_cli("sync", PAGE_URL, "--platform", "custom-ctf",
                             "--data-file", data_file2, "--json")
        self.assertEqual(proc3.returncode, 0, proc3.stdout + proc3.stderr)
        res3 = json.loads(proc3.stdout)
        self.assertEqual([c["id"] for c in res3["added"]], ["c3"])
        self.assertEqual([c["id"] for c in res3["changed"]], ["c2"])
        self.assertEqual(sorted(res3["changed"][0]["fields"]), ["points", "solved"])
        self.assertEqual([c["id"] for c in res3["removed"]], ["c1"])
        self.assertEqual(res3["unchanged"], [])

    def test_scope_is_per_contest_page(self) -> None:
        a = [{"id": "a1", "title": "A", "solved": False}]
        b = [{"id": "b1", "title": "B", "solved": False}]
        fa = self.write_data("a.json", a)
        fb = self.write_data("b.json", b)
        url_a = "https://ctf.example.com/contest/one/challenges"
        url_b = "https://ctf.example.com/contest/two/challenges"
        r1 = json.loads(self.run_cli("sync", url_a, "--platform", "p", "--data-file", fa, "--json").stdout)
        r2 = json.loads(self.run_cli("sync", url_b, "--platform", "p", "--data-file", fb, "--json").stdout)
        self.assertNotEqual(r1["snapshot_path"], r2["snapshot_path"])
        self.assertTrue(r2["first_run"])
        self.assertEqual(len(r2["added"]), 1)

    def test_accepts_platform_shapes_and_stdin(self) -> None:
        payload = {"data": {"items": [
            {"challenge_id": "x1", "name": "X1", "score": "50", "is_solved": "false"},
            {"slug": "x2", "title": "X2", "solved": "true"},
        ]}}
        proc = self.run_cli("sync", PAGE_URL, "--platform", "p", "--json",
                            stdin=json.dumps(payload))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        res = json.loads(proc.stdout)
        self.assertEqual({c["id"] for c in res["added"]}, {"x1", "x2"})
        by_id = {c["id"]: c for c in res["added"]}
        self.assertEqual(by_id["x1"]["title"], "X1")
        self.assertEqual(by_id["x1"]["points"], 50)
        self.assertIs(by_id["x1"]["solved"], False)
        self.assertIs(by_id["x2"]["solved"], True)

    def test_rejects_secret_fields(self) -> None:
        bad = [{"id": "c1", "title": "A", "token": "secret-value"}]
        data_file = self.write_data("bad.json", bad)
        proc = self.run_cli("sync", PAGE_URL, "--platform", "p", "--data-file", data_file)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("凭据", proc.stderr)
        self.assertFalse(contest_page.snapshot_path(PAGE_URL, "p").exists())

    def test_no_update_message_in_human_output(self) -> None:
        data = [{"id": "c1", "title": "One", "solved": True}]
        f = self.write_data("one.json", data)
        self.run_cli("sync", PAGE_URL, "--platform", "p", "--data-file", f)
        proc = self.run_cli("sync", PAGE_URL, "--platform", "p", "--data-file", f)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("无更新", proc.stdout)

    def test_duplicate_ids_rejected(self) -> None:
        data = [{"id": "c1", "title": "A"}, {"id": "c1", "title": "B"}]
        f = self.write_data("dup.json", data)
        proc = self.run_cli("sync", PAGE_URL, "--platform", "p", "--data-file", f)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("重复", proc.stderr)

    def test_classifies_env_attachment_and_mixed_at_crawl_time(self) -> None:
        data = [
            {"id": "e1", "title": "Env", "resource_type": "env"},
            {"id": "e2", "title": "EnvBySignal", "start_target": True},
            {"id": "a1", "title": "Att", "attachment_urls": ["https://x/a.zip"]},
            {"id": "a2", "title": "AttObj", "attachments": [{"url": "https://x/b.bin"}]},
            {"id": "m1", "title": "Mixed", "attachment_url": "https://x/c.zip",
             "target_url": "tcp://host:1234"},
            {"id": "m2", "title": "MixedExplicit", "resource_type": "mixed"},
            {"id": "u1", "title": "Unknown"},
        ]
        f = self.write_data("classified.json", data)
        proc = self.run_cli("sync", PAGE_URL, "--platform", "p", "--data-file", f, "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        res = json.loads(proc.stdout)
        self.assertEqual(
            res["resource_counts"],
            {"env": 2, "attachment": 2, "mixed": 2, "unknown": 1},
        )
        self.assertEqual(res["dispatch_plan"]["attachment"], ["a1", "a2"])
        self.assertEqual(res["dispatch_plan"]["env"], ["e1", "e2"])
        self.assertEqual(res["dispatch_plan"]["mixed"], ["m1", "m2"])
        self.assertEqual(res["dispatch_plan"]["unknown"], ["u1"])
        snap = json.loads(Path(res["snapshot_path"]).read_text(encoding="utf-8"))
        by_id = {c["id"]: c for c in snap["challenges"]}
        self.assertEqual(by_id["e1"]["resource_type"], "env")
        self.assertTrue(by_id["e1"]["needs_env"])
        self.assertFalse(by_id["e1"]["has_attachment"])
        self.assertEqual(by_id["a1"]["resource_type"], "attachment")
        self.assertEqual(by_id["a1"]["attachment_urls"], ["https://x/a.zip"])
        self.assertFalse(by_id["a1"]["needs_env"])
        self.assertTrue(by_id["a1"]["has_attachment"])
        self.assertEqual(by_id["a2"]["attachment_urls"], ["https://x/b.bin"])
        self.assertEqual(by_id["m1"]["resource_type"], "mixed")
        self.assertTrue(by_id["m1"]["needs_env"])
        self.assertTrue(by_id["m1"]["has_attachment"])
        self.assertEqual(by_id["m1"]["attachment_urls"], ["https://x/c.zip"])
        self.assertEqual(by_id["m2"]["resource_type"], "mixed")
        self.assertEqual(by_id["u1"]["resource_type"], "unknown")

        # classification change is detected and routes into the new dispatch plan
        updated = [dict(item) for item in data]
        updated[6] = {"id": "u1", "title": "Unknown", "attachment_urls": ["https://x/new.zip"]}
        f2 = self.write_data("classified2.json", updated)
        proc2 = self.run_cli("sync", PAGE_URL, "--platform", "p", "--data-file", f2, "--json")
        res2 = json.loads(proc2.stdout)
        self.assertEqual([c["id"] for c in res2["changed"]], ["u1"])
        self.assertEqual(
            sorted(res2["changed"][0]["fields"]),
            ["attachment_urls", "has_attachment", "resource_type"],
        )
        self.assertEqual(res2["dispatch_plan"]["attachment"], ["u1"])
        self.assertEqual(res2["dispatch_plan"]["env"], [])
        self.assertEqual(res2["dispatch_plan"]["mixed"], [])

        human = self.run_cli("sync", PAGE_URL, "--platform", "p", "--data-file", f2)
        self.assertIn("分类：env", human.stdout)
        self.assertIn("派发计划", human.stdout)


if __name__ == "__main__":
    unittest.main()
