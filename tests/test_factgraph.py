#!/usr/bin/env python3
"""Regression tests for the typed fact graph, rollback, mission, and STATE checks."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import factgraph  # noqa: E402
from ctf_common import write_json  # noqa: E402

SCOPE = "# 范围红线\n\n- only the challenge host\n- no scanning outside scope"


def copy_scripts(dest: Path) -> Path:
    """Copy scripts/*.py into a throwaway tree so ROOT-relative writers stay isolated."""
    scripts = dest / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for path in SCRIPTS.glob("*.py"):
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


class FactGraphCase(unittest.TestCase):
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

    def make_solve(self, name: str, *, with_graph: bool = True) -> Path:
        d = self.solves / name
        subs = ["artifacts", "work", "scripts"]
        if with_graph:
            subs += ["facts", "state"]
        for sub in subs:
            (d / sub).mkdir(parents=True)
        (d / "00-brief.md").write_text(
            "# case\n- category: web\n- files: one\n- flag: ctf{}\n- budget: 20\n- src: local\n- env: kali\n",
            encoding="utf-8",
        )
        (d / "journal.md").write_text(
            "现象：x\n判断：y\n动作：z\n结果：w\n", encoding="utf-8"
        )
        if with_graph:
            write_json(d / "facts" / "index.json", {"generated_at": "", "facts": []})
            (d / "state" / "latest.md").write_text(
                "# STATE\n\n## 已验证\n- target up\n\n## 已排除\n- \n\n## 待定\n- \n\n## 下一步\n- probe\n",
                encoding="utf-8",
            )
            (d / "state" / "scope.md").write_text(SCOPE, encoding="utf-8")
        return d

    def run_script(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, *map(str, args)],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            env=env,
        )


class TestRollback(FactGraphCase):
    def test_invalidate_cascades_and_opens_paths(self) -> None:
        d = self.make_solve("case")
        host = factgraph.add_fact(d, "host", "target", "10.0.0.1", confidence="high", basis="direct_exec")
        svc = factgraph.add_fact(d, "service", "http", "80/tcp nginx", parents=[host["id"]])
        loot = factgraph.add_fact(d, "loot", "db creds", "user:pass", parents=[svc["id"]])
        flag = factgraph.add_fact(d, "flag", "flag", "ctf{demo}", parents=[loot["id"]])
        note = factgraph.add_fact(d, "note", "sqli dead end", "no sqli here", parents=[svc["id"]])

        revision, affected = factgraph.invalidate_fact(
            d,
            svc["id"],
            "port 80 is a decoy",
            "artifacts/lane-1.log:12",
            reopened=["sqlmap time-based blind"],
        )

        self.assertEqual(set(affected), {loot["id"], flag["id"], note["id"]})
        facts = factgraph.load_facts(d)
        for fid in affected:
            self.assertEqual(facts[fid]["status"], "needs_recheck")
            self.assertIn(f"upstream:{svc['id']}", facts[fid]["recheck_reasons"])
        self.assertEqual(facts[svc["id"]]["status"], "invalidated")
        self.assertTrue(facts[svc["id"]]["invalidations"])

        text = revision.read_text(encoding="utf-8")
        for fid in affected:
            self.assertIn(fid, text)
        self.assertIn("sqlmap time-based blind", text)
        self.assertIn("state/latest.md", text)

        errors, _ = factgraph.check_graph(d, strict=True)
        self.assertEqual(errors, [])

        # A keep verdict clears needs_recheck.
        factgraph.recheck_fact(d, loot["id"], "keep", "creds still valid from a second path")
        self.assertEqual(factgraph.load_facts(d)[loot["id"]]["status"], "active")
        errors, _ = factgraph.check_graph(d, strict=True)
        self.assertEqual(errors, [])

    def test_recheck_drop_invalidates_and_cascades(self) -> None:
        d = self.make_solve("drop")
        a = factgraph.add_fact(d, "host", "target", "10.0.0.1")
        b = factgraph.add_fact(d, "vuln", "fake", "not real", parents=[a["id"]])
        c = factgraph.add_fact(d, "loot", "derived", "depends on fake", parents=[b["id"]])
        factgraph.invalidate_fact(d, a["id"], "host is a decoy", "artifacts/x.log")

        verdict, revision = factgraph.recheck_fact(d, b["id"], "drop", "vuln was invented")
        self.assertEqual(verdict, "drop")
        self.assertIsNotNone(revision)
        facts = factgraph.load_facts(d)
        self.assertEqual(facts[b["id"]]["status"], "invalidated")
        self.assertTrue(facts[b["id"]]["invalidations"])
        self.assertEqual(facts[c["id"]]["status"], "needs_recheck")
        errors, _ = factgraph.check_graph(d, strict=True)
        self.assertEqual(errors, [])

    def test_invalidated_fact_needs_a_record(self) -> None:
        d = self.make_solve("bad")
        write_json(
            d / "facts" / "vuln-001.json",
            {
                "id": "vuln-001",
                "type": "vuln",
                "title": "broken",
                "summary": "no evidence",
                "confidence": {"level": "high", "basis": "inference"},
                "parent_ids": [],
                "status": "invalidated",
                "created_by": "leader",
                "created_at": "2026-11-24T12:00:00+08:00",
                "updated_at": "2026-11-24T12:00:00+08:00",
                "invalidations": [],
            },
        )
        factgraph.rebuild_index(d)
        errors, _ = factgraph.check_graph(d, strict=True)
        self.assertTrue(any("invalidation" in e for e in errors), errors)

    def test_path_rollback_marks_later_facts(self) -> None:
        d = self.make_solve("path")
        before = factgraph.add_fact(d, "host", "target", "10.0.0.1")
        checkpoint = factgraph.checkpoint(d, "before second pane")
        later = factgraph.add_fact(d, "service", "http", "80/tcp", parents=[before["id"]])

        old = checkpoint.stat().st_mtime - 120
        os.utime(checkpoint, (old, old))

        revision, affected = factgraph.rollback_to_checkpoint(
            d, checkpoint, reason="wrong strategy"
        )
        self.assertIn(later["id"], affected)
        self.assertEqual(factgraph.load_facts(d)[later["id"]]["status"], "needs_recheck")
        self.assertIn("target up", (d / "state" / "latest.md").read_text(encoding="utf-8"))
        errors, _ = factgraph.check_graph(d, strict=True)
        self.assertEqual(errors, [])
        self.assertIsNotNone(revision)
        self.assertIn(later["id"], revision.read_text(encoding="utf-8"))

    def test_recheck_drop_cascades_two_levels(self) -> None:
        d = self.make_solve("deepdrop")
        a = factgraph.add_fact(d, "host", "target", "10.0.0.1")
        b = factgraph.add_fact(d, "vuln", "fake vuln", "not real", parents=[a["id"]])
        c = factgraph.add_fact(d, "loot", "derived loot", "user:pass", parents=[b["id"]])
        e = factgraph.add_fact(d, "flag", "derived flag", "ctf{x}", parents=[c["id"]])
        factgraph.invalidate_fact(d, a["id"], "host is a decoy", "artifacts/x.log")

        verdict, revision = factgraph.recheck_fact(d, b["id"], "drop", "vuln was invented")
        self.assertEqual(verdict, "drop")
        self.assertIsNotNone(revision)
        facts = factgraph.load_facts(d)
        for fid in (c["id"], e["id"]):
            self.assertEqual(facts[fid]["status"], "needs_recheck")
            self.assertIn(f"upstream:{b['id']}", facts[fid]["recheck_reasons"])
            self.assertIn(f"upstream:{a['id']}", facts[fid]["recheck_reasons"])
        errors, _ = factgraph.check_graph(d, strict=True)
        self.assertEqual(errors, [])


class TestList(FactGraphCase):
    def test_list_filters_by_type_and_status(self) -> None:
        d = self.make_solve("case")
        host = factgraph.add_fact(d, "host", "target", "10.0.0.1")
        vuln = factgraph.add_fact(d, "vuln", "SSTI", "49", parents=[host["id"]])
        loot = factgraph.add_fact(d, "loot", "creds", "user:pass", parents=[vuln["id"]])
        factgraph.invalidate_fact(d, vuln["id"], "disproved", "artifacts/x.log")

        pending = self.run_script(SCRIPTS / "factgraph.py", "list", d, "--status", "needs_recheck")
        self.assertEqual(pending.returncode, 0, pending.stderr)
        self.assertIn(loot["id"], pending.stdout)
        self.assertNotIn(host["id"], pending.stdout)

        hosts = self.run_script(SCRIPTS / "factgraph.py", "list", d, "--type", "host")
        self.assertIn(host["id"], hosts.stdout)
        self.assertNotIn(loot["id"], hosts.stdout)


class TestMission(FactGraphCase):
    def test_mission_injects_scope_revision_and_family(self) -> None:
        current = self.make_solve("case")
        factgraph.add_fact(current, "host", "target", "10.0.0.1")
        bad = factgraph.add_fact(current, "vuln", "fake vuln", "not real")
        _, affected = factgraph.invalidate_fact(
            current, bad["id"], "probe disproved it", "artifacts/lane-2.log"
        )
        revision = next(iter(sorted((current / "state").glob("revision-*.md"))), None)
        self.assertIsNotNone(revision)
        assert revision is not None

        old = self.make_solve("old")
        factgraph.add_fact(
            old, "vuln", "SSTI in profile", "{{7*7}} -> 49",
            tags=["framework:flask", "vuln:ssti"], confidence="high", basis="direct_exec",
        )
        factgraph.add_fact(
            old, "flag", "old flag", "ctf{old_secret}",
            tags=["framework:flask"], confidence="high",
        )

        proc = self.run_script(
            SCRIPTS / "mission.py",
            "--solve", current,
            "--lane", "2",
            "--hypothesis", "SSTI in name",
            "--do", "probe {{7*7}}",
            "--revision", revision.stem,
            "--family", "framework:flask",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout
        self.assertIn("state/latest.md", out)
        self.assertIn("facts/index.json", out)
        self.assertIn("only the challenge host", out)
        self.assertIn("REVISION ORDER", out)
        for fid in affected:
            self.assertIn(fid, out)
        self.assertIn("[vuln-001] old", out)
        self.assertNotIn("ctf{old_secret}", out)

    def test_brief_skips_template_and_flag(self) -> None:
        current = self.make_solve("case")
        old = self.make_solve("old")
        factgraph.add_fact(old, "vuln", "SSTI", "49", tags=["framework:flask"])
        factgraph.add_fact(old, "flag", "flag", "ctf{secret}", tags=["framework:flask"])
        rows = factgraph.family_brief(current, ["framework:flask"])
        self.assertEqual([r["type"] for r in rows], ["vuln"])


class TestCheckSolve(FactGraphCase):
    def test_state_over_150_lines_fails(self) -> None:
        d = self.make_solve("longstate")
        (d / "state" / "latest.md").write_text(
            "# STATE\n" + "\n".join(f"- line {i}" for i in range(160)), encoding="utf-8"
        )
        proc = self.run_script(SCRIPTS / "check_solve.py", d, "--strict-graph")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("150", proc.stdout)

    def test_legacy_solve_only_warns(self) -> None:
        d = self.make_solve("legacy", with_graph=False)
        proc = self.run_script(SCRIPTS / "check_solve.py", d)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("未启用", proc.stdout)

    def test_old_workspace_still_green_without_facts(self) -> None:
        # A real pre-v1.1 solve has no facts/state and must stay green by default.
        d = self.make_solve("ccccha-like", with_graph=False)
        proc = self.run_script(SCRIPTS / "check_solve.py", d, "--during-contest")
        self.assertEqual(proc.returncode, 0, proc.stdout)


class TestFactgraphCLI(FactGraphCase):
    """The CLI is what the leader actually types; argparse wiring deserves its own tests."""

    def fg(self, *args) -> subprocess.CompletedProcess:
        return self.run_script(SCRIPTS / "factgraph.py", *args)

    def fg_ok(self, *args) -> subprocess.CompletedProcess:
        proc = self.fg(*args)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc

    def test_add_invalidate_recheck_roundtrip(self) -> None:
        d = self.make_solve("cli")
        add = self.fg_ok("add", d, "--type", "host", "--title", "target",
                         "--summary", "10.0.0.1", "--confidence", "high",
                         "--basis", "direct_exec")
        self.assertIn("[ OK ] host-001", add.stdout)
        self.assertTrue((d / "facts" / "host-001.json").is_file())
        index = json.loads((d / "facts" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual([e["id"] for e in index["facts"]], ["host-001"])
        self.assertEqual(index["facts"][0]["confidence"], "high")

        self.fg_ok("add", d, "--type", "vuln", "--title", "SSTI",
                   "--summary", "{{7*7}} -> 49", "--parent", "host-001")
        self.fg_ok("add", d, "--type", "loot", "--title", "creds",
                   "--summary", "user:pass", "--parent", "vuln-001")

        inv = self.fg_ok("invalidate", d, "vuln-001", "--reason", "port 80 is a decoy",
                         "--evidence", "artifacts/lane-1.log:4",
                         "--reopened", "sqlmap time-based blind")
        self.assertIn("loot-001", inv.stdout)
        revisions = sorted((d / "state").glob("revision-*.md"))
        self.assertEqual(len(revisions), 1)
        text = revisions[0].read_text(encoding="utf-8")
        self.assertIn("loot-001", text)
        self.assertIn("sqlmap time-based blind", text)
        facts = factgraph.load_facts(d)
        self.assertEqual(facts["vuln-001"]["status"], "invalidated")
        self.assertEqual(facts["loot-001"]["status"], "needs_recheck")

        keep = self.fg_ok("recheck", d, "loot-001", "--verdict", "keep",
                          "--note", "creds confirmed from a second path")
        self.assertIn("keep", keep.stdout)
        self.assertEqual(factgraph.load_facts(d)["loot-001"]["status"], "active")
        self.assertIn("[ OK ]", self.fg_ok("check", d, "--strict").stdout)

    def test_add_rejects_bad_input(self) -> None:
        d = self.make_solve("cli-bad")
        bad_type = self.fg("add", d, "--type", "bogus", "--title", "t", "--summary", "s")
        self.assertEqual(bad_type.returncode, 2, bad_type.stdout + bad_type.stderr)

        base = ("add", d, "--type", "host", "--title", "t", "--summary", "s")
        for extra, needle in (
            (("--title", "  "), "title 不能为空"),
            (("--summary", "  "), "summary 不能为空"),
            (("--parent", "host-404"), "不存在的 fact"),
            (("--doc", "x" * 4097), "超过 4096"),
        ):
            proc = self.fg(*base, *extra)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn(needle, proc.stdout)
        self.assertEqual(factgraph.load_facts(d), {})

    def test_cli_checkpoint_rollback_and_check(self) -> None:
        d = self.make_solve("cli-rollback")
        self.fg_ok("add", d, "--type", "host", "--title", "target", "--summary", "10.0.0.1")
        self.fg_ok("checkpoint", d, "--note", "before second pane")
        cp = next(iter(sorted((d / "state").glob("checkpoint-*.md"))), None)
        self.assertIsNotNone(cp)
        assert cp is not None
        old = cp.stat().st_mtime - 120
        os.utime(cp, (old, old))
        self.fg_ok("add", d, "--type", "service", "--title", "http",
                   "--summary", "80/tcp nginx", "--parent", "host-001")

        rolled = self.fg_ok("rollback", d, "--checkpoint", cp, "--reason", "wrong strategy")
        self.assertIn("service-001", rolled.stdout)
        self.assertIn("target up", (d / "state" / "latest.md").read_text(encoding="utf-8"))
        self.assertEqual(factgraph.load_facts(d)["service-001"]["status"], "needs_recheck")
        self.fg_ok("check", d, "--strict")

        missing = self.fg("rollback", d, "--checkpoint", d / "state" / "nope.md",
                          "--reason", "x")
        self.assertEqual(missing.returncode, 1, missing.stdout)
        self.assertIn("[FAIL]", missing.stdout)

    def test_cli_supersede_tree_and_list(self) -> None:
        d = self.make_solve("cli-tree")
        self.fg_ok("add", d, "--type", "vuln", "--title", "old ssti", "--summary", "49")
        self.fg_ok("add", d, "--type", "vuln", "--title", "new ssti", "--summary", "49",
                   "--tag", "vuln:ssti")
        sup = self.fg_ok("supersede", d, "vuln-001", "--by-fact", "vuln-002")
        self.assertIn("superseded by vuln-002", sup.stdout)
        facts = factgraph.load_facts(d)
        self.assertEqual(facts["vuln-001"]["status"], "superseded")
        self.assertEqual(facts["vuln-001"]["superseded_by"], "vuln-002")
        self.fg_ok("check", d, "--strict")

        tree = self.fg_ok("tree", d)
        self.assertIn("vuln-001 [superseded]", tree.stdout)
        self.assertIn("vuln-002", tree.stdout)

        tagged = self.fg_ok("list", d, "--tag", "vuln:ssti")
        self.assertIn("vuln-002", tagged.stdout)
        self.assertNotIn("vuln-001", tagged.stdout)

        bad = self.fg("supersede", d, "vuln-001", "--by-fact", "vuln-404")
        self.assertEqual(bad.returncode, 1, bad.stdout)
        self.assertIn("[FAIL]", bad.stdout)

    def test_cli_brief_reads_sibling_solves(self) -> None:
        current = self.make_solve("case")
        old = self.make_solve("old")
        factgraph.add_fact(old, "vuln", "SSTI in profile", "{{7*7}} -> 49",
                           tags=["framework:flask"], confidence="high", basis="direct_exec")
        factgraph.add_fact(old, "flag", "old flag", "ctf{secret}", tags=["framework:flask"])

        proc = self.fg_ok("brief", current, "--tag", "framework:flask")
        self.assertIn("[vuln-001] old", proc.stdout)
        self.assertNotIn("ctf{secret}", proc.stdout)
        self.assertIn("无同家族线索", self.fg_ok("brief", current, "--tag", "framework:django").stdout)

    def test_cli_init_and_index_repair(self) -> None:
        d = self.make_solve("cli-init", with_graph=False)
        self.assertIn("[ OK ]", self.fg_ok("init", d).stdout)
        self.assertTrue((d / "facts" / "index.json").is_file())
        (d / "state" / "latest.md").write_text(
            "# STATE\n\n## 已验证\n- target up\n", encoding="utf-8")
        (d / "state" / "scope.md").write_text(SCOPE, encoding="utf-8")

        self.fg_ok("add", d, "--type", "host", "--title", "t", "--summary", "s")
        (d / "facts" / "index.json").write_text(
            '{"generated_at": "", "facts": []}', encoding="utf-8")
        stale = self.fg("check", d, "--strict")
        self.assertEqual(stale.returncode, 1, stale.stdout)
        self.assertIn("index.json", stale.stdout)

        self.fg_ok("index", d)
        self.fg_ok("check", d, "--strict")
        self.assertIn("目录不存在", self.fg("check", self.root / "nowhere").stdout)


class TestAddFactGuards(FactGraphCase):
    def test_rejects_invalid_values(self) -> None:
        d = self.make_solve("guards")
        bad_calls = [
            ("nope", "t", "s", {}),
            ("host", "t", "s", {"confidence": "certain"}),
            ("host", "t", "s", {"basis": "vibes"}),
            ("host", "   ", "s", {}),
            ("host", "t", "   ", {}),
            ("host", "t", "s", {"doc": "x" * 4097}),
            ("host", "t", "s", {"parents": ["host-404"]}),
        ]
        for fact_type, title, summary, kwargs in bad_calls:
            with self.assertRaises(factgraph.FactError, msg=(fact_type, title, kwargs)):
                factgraph.add_fact(d, fact_type, title, summary, **kwargs)
        self.assertEqual(factgraph.load_facts(d), {})

    def test_refs_must_point_into_artifacts(self) -> None:
        d = self.make_solve("guards3")
        for bad in ("work/lane.log", "artifacts/../work/x", "/etc/passwd",
                    "https://example.invalid/x"):
            with self.assertRaises(factgraph.FactError, msg=bad):
                factgraph.add_fact(d, "note", "t", "s", refs=[bad])
        ok = factgraph.add_fact(d, "note", "t", "s", refs=["artifacts/lane-1.log"])
        self.assertEqual(ok["refs"], ["artifacts/lane-1.log"])

    def test_doc_limit_boundary_and_invalidated_parent(self) -> None:
        d = self.make_solve("guards2")
        host = factgraph.add_fact(d, "host", "target", "10.0.0.1", doc="x" * 4096)
        self.assertEqual(len(host["doc"]), 4096)

        factgraph.invalidate_fact(d, host["id"], "decoy", "artifacts/x.log")
        with self.assertRaises(factgraph.FactError) as ctx:
            factgraph.add_fact(d, "service", "http", "80/tcp", parents=[host["id"]])
        self.assertIn("已失效", str(ctx.exception))


class TestWorkspaceScripts(FactGraphCase):
    """Workspace-level scripts: new_solve, index_pitfalls, ctx_peak, pick_model, vendor_sync."""

    def _repo(self, name: str) -> Path:
        return copy_scripts(self.root / name)

    def _opencode_stub(self, body: str, name: str) -> Path:
        bin_dir = self.root / name
        bin_dir.mkdir()
        exe = bin_dir / "opencode"
        exe.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
        exe.chmod(0o755)
        return bin_dir

    def test_new_solve_creates_the_directory_contract(self) -> None:
        scripts = self._repo("repo")
        src = self.root / "att.bin"
        src.write_bytes(b"PK\x03\x04demo")

        proc = self.run_script(scripts / "new_solve.py", "My Chal/1", "--src", src,
                               "--category", "web", "--family", "framework:flask")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        d = self.root / "repo" / "solves" / "My-Chal-1"
        for sub in ("artifacts", "work", "scripts", "facts", "state"):
            self.assertTrue((d / sub).is_dir(), sub)
        for rel in ("00-brief.md", "journal.md", "flag.txt", "facts/index.json",
                    "state/latest.md", "state/scope.md", "state/decisions.md"):
            self.assertTrue((d / rel).is_file(), rel)
        self.assertIn("framework:flask", (d / "00-brief.md").read_text(encoding="utf-8"))
        self.assertIn("My Chal/1", (d / "state" / "latest.md").read_text(encoding="utf-8"))
        self.assertEqual((d / "artifacts" / "att.bin").read_bytes(), src.read_bytes())

        again = self.run_script(scripts / "new_solve.py", "My Chal/1")
        self.assertEqual(again.returncode, 1, again.stdout)
        self.assertIn("已存在", again.stdout)

        # --force only re-opens an existing workspace; it must not clobber notes.
        (d / "journal.md").write_text("keep me\n", encoding="utf-8")
        forced = self.run_script(scripts / "new_solve.py", "My Chal/1", "--force")
        self.assertEqual(forced.returncode, 0, forced.stdout + forced.stderr)
        self.assertEqual((d / "journal.md").read_text(encoding="utf-8"), "keep me\n")

    def test_index_pitfalls_cli_and_selftest(self) -> None:
        idx = self.root / "INDEX.md"
        idx.write_text(
            "# t\n\n<!-- pitfalls:start -->\n"
            "| 日期 | 坑 | 触发条件 | 正确做法 | 出处 |\n|---|---|---|---|---|\n"
            "<!-- pitfalls:end -->\n最后更新：x\n",
            encoding="utf-8",
        )
        add = self.run_script(SCRIPTS / "index_pitfalls.py", "--index", idx,
                              "--add", "A 坑|触发|做法", "--src", "solves/x#y")
        self.assertEqual(add.returncode, 0, add.stdout + add.stderr)
        self.assertIn("added=1", add.stdout)
        archive = self.root / "_archive"
        self.assertEqual(len(list(archive.glob("pitfalls-*.jsonl.gz"))), 1)

        dup = self.run_script(SCRIPTS / "index_pitfalls.py", "--index", idx, "--add", "a坑|t|f")
        self.assertIn("skip dup", dup.stdout)
        listed = self.run_script(SCRIPTS / "index_pitfalls.py", "--index", idx, "--list")
        self.assertIn("A 坑", listed.stdout)
        self.assertIn("total=1/60", listed.stdout)

        malformed = self.run_script(SCRIPTS / "index_pitfalls.py", "--index", idx, "--add", "只有一段")
        self.assertEqual(malformed.returncode, 1, malformed.stdout)
        self.assertIn("[FAIL]", malformed.stdout)
        missing = self.run_script(SCRIPTS / "index_pitfalls.py", "--index",
                                  self.root / "nope.md", "--list")
        self.assertEqual(missing.returncode, 1, missing.stdout)

        selftest = self.run_script(SCRIPTS / "index_pitfalls.py", "--selftest")
        self.assertEqual(selftest.returncode, 0, selftest.stdout + selftest.stderr)
        self.assertIn("selftest ok", selftest.stdout)

    def test_ctx_peak_selftest_and_synthetic_session(self) -> None:
        selftest = self.run_script(SCRIPTS / "ctx_peak.py", "--selftest")
        self.assertEqual(selftest.returncode, 0, selftest.stdout + selftest.stderr)

        db_path = self.root / "ctx.db"
        db = sqlite3.connect(db_path)
        try:
            db.execute("create table session_v2(id text, slug text, title text, "
                       "time_compacting integer)")
            db.execute("create table session_message(session_id text, type text, "
                       "seq integer, data text)")
            db.execute("insert into session_v2 values('ses_x','slug','demo',0)")
            user = {"role": "user", "content": [{"type": "text", "text": "line " * 2000}]}
            first = {"tokens": {"input": 9000, "output": 300, "cache": {"read": 0}},
                     "content": [{"type": "tool", "name": "shell",
                                  "state": {"input": {"command": "ls"},
                                            "content": [{"type": "text", "text": "x" * 12000}]}}]}
            second = {"tokens": {"input": 4000, "output": 100, "cache": {"read": 0}},
                      "content": [{"type": "text", "text": "done"}]}
            for seq, (kind, payload) in enumerate(
                (("user", user), ("assistant", first), ("assistant", second)), 1
            ):
                db.execute("insert into session_message values('ses_x',?,?,?)",
                           (kind, seq, json.dumps(payload)))
            db.commit()
        finally:
            db.close()

        out = self.run_script(SCRIPTS / "ctx_peak.py", "--db", db_path, "--session", "ses_x")
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("ses_x", out.stdout)
        self.assertIn("轮次 2", out.stdout)
        self.assertIn("7% of 128k", out.stdout)
        self.assertIn("告警", out.stdout)
        self.assertIn("压缩 1 次", out.stdout)

        no_target = self.run_script(SCRIPTS / "ctx_peak.py", "--db", db_path)
        self.assertEqual(no_target.returncode, 2)
        self.assertIn("--all", no_target.stderr)

    def test_pick_model_v2_api_and_verbose_fallback(self) -> None:
        payload = {
            "data": [
                {"providerID": "opencode", "modelID": "deepseek-v4.1-flash",
                 "variants": [{"id": "low"}, {"id": "max"}],
                 "limit": {"context": 128000}, "status": "active", "type": "chat"},
                {"providerID": "x", "modelID": "y", "variants": [], "status": "active",
                 "type": "chat"},
            ]
        }
        v2_bin = self._opencode_stub(
            "import json, sys\nprint(json.dumps(" + repr(payload) + "))\n", "bin-v2")
        env = {**os.environ, "PATH": str(v2_bin)}
        v2 = self.run_script(SCRIPTS / "pick_model.py", "opencode", "--json", env=env)
        self.assertEqual(v2.returncode, 0, v2.stdout + v2.stderr)
        result = json.loads(v2.stdout)
        self.assertEqual(result["model"], "opencode/deepseek-v4.1-flash")
        self.assertEqual(result["fast"], "low")
        self.assertEqual(result["deep"], "max")
        self.assertEqual(result["context"], 128000)

        fallback_bin = self._opencode_stub(
            "import json, sys\n"
            "if 'api' in sys.argv[1:]:\n"
            "    print(json.dumps({'data': []}))\n"
            "else:\n"
            "    print('opencode/deepseek-v4.1-flash')\n"
            "    print('{\"variants\": {\"low\": {}, \"max\": {}}, \"limit\": "
            "{\"context\": 128000}, \"status\": \"active\", \"type\": \"chat\"}')\n",
            "bin-fallback")
        fallback = self.run_script(SCRIPTS / "pick_model.py", "--json",
                                   env={**os.environ, "PATH": str(fallback_bin)})
        self.assertEqual(fallback.returncode, 0, fallback.stdout + fallback.stderr)
        self.assertEqual(json.loads(fallback.stdout)["model"], "opencode/deepseek-v4.1-flash")

        empty_path = self.root / "bin-empty"
        empty_path.mkdir()
        missing = self.run_script(SCRIPTS / "pick_model.py", "--json",
                                  env={**os.environ, "PATH": str(empty_path)})
        self.assertEqual(missing.returncode, 2, missing.stdout + missing.stderr)
        self.assertIn("找不到 opencode", missing.stderr)

    def test_vendor_sync_verify_fails_loudly_and_info_is_readonly(self) -> None:
        scripts = self._repo("vrepo")
        verify = self.run_script(scripts / "vendor_sync.py", "verify")
        self.assertEqual(verify.returncode, 1, verify.stdout)
        self.assertIn("未落盘", verify.stdout)

        info = self.run_script(scripts / "vendor_sync.py", "info")
        self.assertEqual(info.returncode, 0, info.stdout + info.stderr)
        self.assertIn("上游 commit", info.stdout)
        self.assertIn("上游时间", info.stdout)


if __name__ == "__main__":
    unittest.main()