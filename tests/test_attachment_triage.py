#!/usr/bin/env python3
"""Static attachment triage (体检): outputs report + never executes attachments."""
from __future__ import annotations

import hashlib
import json
import os
import zipfile
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import attachment_triage  # noqa: E402


class AttachmentTriageCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.solves = self.root / "solves"
        (self.solves / "demo").mkdir(parents=True)
        self._old_env = os.environ.get("CTF_SOLVES_ROOT")
        os.environ["CTF_SOLVES_ROOT"] = str(self.solves)

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("CTF_SOLVES_ROOT", None)
        else:
            os.environ["CTF_SOLVES_ROOT"] = self._old_env
        self._tmp.cleanup()

    def test_text_and_zip_reports(self) -> None:
        txt = self.root / "hint.txt"
        txt.write_text("hello\nFLAG{static_precheck_works}\n", encoding="utf-8")
        zpath = self.root / "chal.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("inner/readme.txt", "nothing secret")
            zf.writestr("inner/app.py", "print('hi')")
        res = attachment_triage.triage("demo", [str(txt), str(zpath)])
        self.assertEqual(res["solve"], "demo")
        md = Path(res["report_path"])
        js = Path(res["json_path"])
        self.assertTrue(md.is_file())
        self.assertTrue(js.is_file())
        self.assertEqual(md.parent, self.solves / "demo" / "artifacts" / "triage")
        payload = json.loads(js.read_text(encoding="utf-8"))
        by_name = {f["name"]: f for f in payload["files"]}
        self.assertEqual(
            by_name["hint.txt"]["sha256"],
            hashlib.sha256(txt.read_bytes()).hexdigest(),
        )
        self.assertTrue(any("FLAG{static_precheck_works}" in ln for ln in by_name["hint.txt"]["strings"]["keywords"]))
        self.assertEqual(by_name["chal.zip"]["archive"]["kind"], "zip")
        self.assertIn("inner/app.py", by_name["chal.zip"]["archive"]["entries"])
        self.assertIn("sha256", md.read_text(encoding="utf-8"))

    def test_does_not_execute_attachment(self) -> None:
        marker = self.root / "pwned"
        bad = self.root / "bad.sh"
        bad.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
        res = attachment_triage.triage("demo", [str(bad)])
        self.assertFalse(marker.exists())
        self.assertEqual(res["files"][0]["name"], "bad.sh")
        self.assertFalse(marker.exists())

    def test_missing_solve_fails(self) -> None:
        with self.assertRaises(SystemExit):
            attachment_triage.triage("missing", [str(self.root / "x")])


if __name__ == "__main__":
    unittest.main()
