#!/usr/bin/env python3
"""Lightweight attachment "体检" (triage) run while/ before dispatching a lane.

Pure inspection only: never executes the target file. Runs a small batched set
of deterministic checks (sha256, file, strings, exiftool, binwalk, archive
listing), writes the full evidence to ``artifacts/triage/`` inside the solve and
prints a short summary for the leader to paste into the lane mission.

Usage:
    python3 scripts/attachment_triage.py <solve> <file> [<file> ...] [--json]

Outputs (inside the solve):
    artifacts/triage/report.json
    artifacts/triage/report.md
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ctf_common import now_iso, resolve_solve, write_json  # noqa: E402

MAX_TEXT = 8000
KEYWORD_RE = re.compile(
    r"(?i)(flag\{|ctf\{|nssctf\{|dasctf\{|secret|password|passwd|token|hint|key|/api/|https?://)"
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _run(cmd: list[str], timeout: float = 10.0, limit: int = MAX_TEXT) -> dict:
    exe = shutil.which(cmd[0])
    if not exe:
        return {"available": False, "cmd": cmd, "output": ""}
    try:
        proc = subprocess.run(
            [exe, *cmd[1:]],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        out = (proc.stdout or b"") + (proc.stderr or b"")
        text = out.decode("utf-8", errors="replace")
        return {
            "available": True,
            "cmd": cmd,
            "returncode": proc.returncode,
            "output": text[:limit],
        }
    except subprocess.TimeoutExpired:
        return {"available": True, "cmd": cmd, "returncode": None, "output": "(timeout)"}
    except Exception as exc:  # inspection must not break the batch
        return {"available": True, "cmd": cmd, "returncode": None, "output": f"(error: {exc})"}


def _strings(path: Path, limit_lines: int = 60) -> dict:
    res = _run(["strings", "-n", "6", str(path)], limit=MAX_TEXT * 2)
    lines = [ln for ln in res.get("output", "").splitlines() if ln.strip()]
    keywords = [ln for ln in lines if KEYWORD_RE.search(ln)][:30]
    return {
        "available": res.get("available", False),
        "line_count": len(lines),
        "head": lines[:limit_lines],
        "keywords": keywords,
    }


def _archive_listing(path: Path) -> dict:
    suffix = path.suffix.lower()
    if suffix == ".zip":
        try:
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
            return {"kind": "zip", "entries": names[:200], "count": len(names)}
        except Exception as exc:
            return {"kind": "zip", "error": str(exc), "entries": [], "count": 0}
    if suffix in (".tar", ".tgz", ".gz", ".bz2", ".xz", ".tbz2", ".txz") or tarfile.is_tarfile(path):
        try:
            with tarfile.open(path) as tf:
                names = tf.getnames()
            return {"kind": "tar", "entries": names[:200], "count": len(names)}
        except Exception:
            pass
    for exe, args in (("7z", ["l", str(path)]), ("unzip", ["-l", str(path)])):
        if shutil.which(exe):
            res = _run([exe, *args], limit=4000)
            text = res.get("output", "")
            if res.get("returncode") == 0 and text.strip():
                lines = [ln for ln in text.splitlines() if ln.strip()]
                return {"kind": exe, "entries": lines[:120], "count": len(lines)}
    return {"kind": "", "entries": [], "count": 0}


def inspect_file(path: Path) -> dict:
    if not path.is_file():
        return {"path": str(path), "error": "not a file"}
    size = path.stat().st_size
    file_out = _run(["file", "-b", str(path)], limit=2000)
    strings = _strings(path)
    archive = _archive_listing(path)
    extra = {}
    for name in ("exiftool", "binwalk"):
        res = _run([name, str(path)], limit=4000)
        if res.get("available"):
            extra[name] = res.get("output", "")[:4000]
    return {
        "path": str(path),
        "name": path.name,
        "size": size,
        "sha256": _sha256(path),
        "file": file_out.get("output", "").strip(),
        "strings": strings,
        "archive": archive,
        "extra": extra,
    }


def render_markdown(solve_name: str, reports: list[dict]) -> str:
    lines = [
        f"# 附件体检 · {solve_name}",
        "",
        f"生成时间：{now_iso()}",
        "",
        "> 仅静态轻量检查，不执行附件；深入分析由 lane 完成。",
        "",
    ]
    for rep in reports:
        lines.append(f"## {rep.get('name') or rep.get('path')}")
        if rep.get("error"):
            lines.append(f"- 错误：{rep['error']}")
            lines.append("")
            continue
        lines.extend(
            [
                f"- 路径：`{rep.get('path')}`",
                f"- 大小：{rep.get('size')} bytes",
                f"- sha256：`{rep.get('sha256')}`",
                f"- file：`{rep.get('file') or '-'}`",
            ]
        )
        arch = rep.get("archive") or {}
        if arch.get("kind"):
            lines.append(f"- 归档（{arch.get('kind')}）：{arch.get('count', 0)} 项")
            for entry in (arch.get("entries") or [])[:40]:
                lines.append(f"  - `{entry}`")
        strings = rep.get("strings") or {}
        if strings.get("keywords"):
            lines.append("- 关键词命中（strings）：")
            for ln in strings.get("keywords") or []:
                lines.append(f"  - `{ln[:200]}`")
        elif strings.get("head"):
            lines.append("- strings 前几行：")
            for ln in (strings.get("head") or [])[:15]:
                lines.append(f"  - `{ln[:200]}`")
        for name, text in (rep.get("extra") or {}).items():
            lines.append(f"- {name} 摘要：")
            for ln in [x for x in str(text).splitlines() if x.strip()][:15]:
                lines.append(f"  - `{ln[:200]}`")
        lines.append("")
    return "\n".join(lines)


def triage(solve: str, files: list[str]) -> dict:
    solve_dir = resolve_solve(solve)
    if not solve_dir.is_dir():
        raise SystemExit(f"[FAIL] solve 目录不存在：{solve_dir}")
    if not files:
        raise SystemExit("[FAIL] 至少提供一个附件路径")
    out_dir = solve_dir / "artifacts" / "triage"
    out_dir.mkdir(parents=True, exist_ok=True)
    reports = [inspect_file(Path(f).expanduser().resolve()) for f in files]
    json_path = out_dir / "report.json"
    md_path = out_dir / "report.md"
    payload = {
        "generated_at": now_iso(),
        "solve": solve_dir.name,
        "files": reports,
    }
    write_json(json_path, payload)
    md_path.write_text(render_markdown(solve_dir.name, reports), encoding="utf-8")
    return {
        "solve": solve_dir.name,
        "report_path": str(md_path),
        "json_path": str(json_path),
        "files": [
            {
                "path": r.get("path"),
                "name": r.get("name"),
                "size": r.get("size"),
                "sha256": r.get("sha256"),
                "file": r.get("file"),
                "error": r.get("error"),
                "archive_count": (r.get("archive") or {}).get("count", 0),
                "keyword_hits": len((r.get("strings") or {}).get("keywords") or []),
            }
            for r in reports
        ],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="lightweight static attachment triage (体检)")
    ap.add_argument("solve")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    res = triage(args.solve, args.files)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    print(f"[OK] 附件体检报告：{res['report_path']}")
    for f in res["files"]:
        if f.get("error"):
            print(f"  [FAIL] {f.get('path')} :: {f['error']}")
        else:
            print(
                f"  {f.get('name')} | {f.get('size')}B | {(f.get('file') or '-')[:80]} | "
                f"archive={f.get('archive_count')} | keywords={f.get('keyword_hits')} | "
                f"sha256={str(f.get('sha256') or '')[:16]}…"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
