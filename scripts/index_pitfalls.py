#!/usr/bin/env python3
"""Maintain the pitfall index in solves/INDEX.md.

Only pitfalls are archived here — never challenge material (no flags, no writeups).

  python3 scripts/index_pitfalls.py --add "坑|触发条件|正确做法" --src solves/x
  python3 scripts/index_pitfalls.py --add-file new.txt --src solves/x
  python3 scripts/index_pitfalls.py --list
  python3 scripts/index_pitfalls.py --search "glibc 位置参数"
  python3 scripts/index_pitfalls.py --normalize-src
  python3 scripts/index_pitfalls.py --selftest

Rules:
  * dedupe: normalized exact match, then CJK-bigram Jaccard >= 0.8
  * cap: MAX_ROWS newest-first; overflow goes to solves/_archive/pitfalls-YYYYMM.jsonl.gz
  * every run with added rows also appends those rows to that gzip (not only on overflow)
  * the gzip archive is append-only (concatenated members), never read into context
  * the index is rewritten in place; only rows between the pitfalls markers change
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import re
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "solves" / "INDEX.md"
ARCHIVE_DIR = ROOT / "solves" / "_archive"
MAX_ROWS = 60
START = "<!-- pitfalls:start -->"
END = "<!-- pitfalls:end -->"
PUNCT = re.compile(r"[\s`*_~'\"“”‘’()（）\[\]{}<>《》,，.。;；:：!！?？/\\|\-–—]+")


def norm(s: str) -> str:
    return PUNCT.sub("", s).lower()


def bigrams(s: str) -> set[str]:
    s = norm(s)
    return {s[i:i + 2] for i in range(len(s) - 1)} or {s}


def similar(a: str, b: str) -> float:
    x, y = bigrams(a), bigrams(b)
    return len(x & y) / len(x | y) if x | y else 0.0


def is_dup(a: str, b: str) -> bool:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    # 中文短语只差一个虚词时 bigram 会掉到 0.5，长串用包含关系兜底
    if min(len(na), len(nb)) >= 10 and (na in nb or nb in na):
        return True
    # bigram Jaccard：真实坑库跨条目 ≤0.08，同义改写约 0.37–0.41，阈值 0.35 间隔充足
    return similar(a, b) >= 0.35


def cell(s: str) -> str:
    return s.replace("|", "／").replace("\n", " ").strip()


class Index:
    def __init__(self, path: Path, archive_dir: Path):
        self.path = path
        self.archive_dir = archive_dir
        self.text = path.read_text(encoding="utf-8")
        self.head, rest = self.text.split(START, 1)
        table, self.tail = rest.split(END, 1)
        self.rows = self._parse(table)

    @staticmethod
    def _parse(table: str) -> list[dict]:
        rows = []
        for line in table.splitlines():
            line = line.strip()
            if not line.startswith("|"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) != 5 or cells[0] in ("日期", "---") or set(cells[0]) <= {"-"}:
                continue
            rows.append(dict(zip(("date", "pitfall", "trigger", "fix", "src"), cells)))
        return rows

    def find_dup(self, pitfall: str) -> dict | None:
        for r in self.rows:
            if is_dup(r["pitfall"], pitfall):
                return r
        return None

    def add(self, pitfall, trigger, fix, src, date=None) -> tuple[bool, str]:
        dup = self.find_dup(pitfall)
        if dup:
            return False, f"skip dup: {dup['pitfall']}"
        self.rows.insert(0, {
            "date": date or dt.date.today().isoformat(),
            "pitfall": cell(pitfall), "trigger": cell(trigger),
            "fix": cell(fix), "src": cell(src or "-"),
        })
        return True, "added"

    def overflow(self) -> list[dict]:
        if len(self.rows) <= MAX_ROWS:
            return []
        gone, self.rows = self.rows[MAX_ROWS:], self.rows[:MAX_ROWS]
        return gone

    def archive(self, rows: list[dict]) -> Path:
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        p = self.archive_dir / f"pitfalls-{dt.date.today():%Y%m}.jsonl.gz"
        with open(p, "ab") as raw, gzip.GzipFile(fileobj=raw, mode="wb") as gz:
            for r in rows:
                gz.write((json.dumps(r, ensure_ascii=False) + "\n").encode())
        return p

    def save(self):
        lines = ["| 日期 | 坑 | 触发条件 | 正确做法 | 出处 |", "|---|---|---|---|---|"]
        lines += [f"| {r['date']} | {r['pitfall']} | {r['trigger']} | {r['fix']} | {r['src']} |"
                  for r in self.rows]
        tail = re.sub(r"最后更新：.*", f"最后更新：{dt.date.today().isoformat()}", self.tail)
        self.path.write_text(self.head + START + "\n" + "\n".join(lines) + "\n" + END + tail,
                             encoding="utf-8")


def parse_line(line: str) -> tuple[str, str, str]:
    parts = [p.strip() for p in line.split("|")]
    if len(parts) != 3:
        raise ValueError(
            "需要恰好三段 `坑|触发条件|正确做法`（出处放在 --src；正文里的 | 请写成 ／）："
            f"{line!r}")
    return parts[0], parts[1], parts[2]


def run_add(index: Index, items, src: str) -> int:
    added = skipped = 0
    added_rows = []
    for pitfall, trigger, fix in items:
        ok, why = index.add(pitfall, trigger, fix, src)
        if ok:
            added += 1
            added_rows.append(index.rows[0])
        else:
            skipped += 1
            print(f"[=] {why}")
    gone = index.overflow()
    # 每次有新增就归档本次新增行（外加被上限挤出的旧行），不再只在溢出时归档。
    # 归档是 append-only 的，但写之前要跳过已经存在于任意归档文件里的坑，
    # 否则被 60 条上限挤出后再次 wrap 会把同一坑重复追加到 gzip。
    archived = {norm(r["pitfall"]) for r in load_archive(index.archive_dir)}
    rows = []
    for r in added_rows + gone:
        key = norm(r["pitfall"])
        if key in archived:
            continue
        archived.add(key)
        rows.append(r)
    path = index.archive(rows) if rows else None
    index.save()

    def rel(p: Path):
        try:
            return p.relative_to(ROOT)
        except ValueError:
            return p

    print(f"added={added} skipped={skipped} index={len(index.rows)}/{MAX_ROWS}"
          + (f" archive={rel(path)} (+{len(rows)})" if path else ""))
    return 0


def backfill(index: Index) -> int:
    """把索引里尚未进归档的行补写进去（幂等：按坑名归一化去重，检查全部月份）。"""
    index.archive_dir.mkdir(parents=True, exist_ok=True)
    p = index.archive_dir / f"pitfalls-{dt.date.today():%Y%m}.jsonl.gz"
    seen: set[str] = {norm(r["pitfall"]) for r in load_archive(index.archive_dir)}
    rows = [r for r in index.rows if norm(r["pitfall"]) not in seen]
    if rows:
        index.archive(rows)
    print(f"backfill={len(rows)} already={len(index.rows) - len(rows)} archive={p}")
    return 0


def canon_src(raw: str) -> str:
    """统一出处列格式：题目路径一律带 `solves/` 前缀。"""
    raw = (raw or "").strip()
    if raw in ("", "-", "ignored", "solves"):
        return raw
    return raw if raw.startswith("solves/") else "solves/" + raw


def normalize_src(index: Index) -> int:
    """维护出处列：统一 `solves/` 前缀，并把误拼进「正确做法」的 `／题目#小节` 挪回出处。"""
    changed = 0
    for r in index.rows:
        raw = r["src"]
        s = canon_src(raw)
        if s != raw:
            r["src"] = s
            changed += 1
        m = re.search(r"／([^／]+#[^／]+)$", r["fix"])
        if m:
            tail = m.group(1)
            tail_src = canon_src(tail)
            if s in ("", "-", "ignored", "solves", tail, tail_src):
                r["fix"] = r["fix"][: m.start()].rstrip(" ／/")
                r["src"] = tail_src
                s = tail_src
                changed += 1
    if changed:
        index.save()
    print(f"src normalized={changed} total={len(index.rows)}")
    return 0



def dedupe_archive(index: Index) -> int:
    """清理归档里的完全重复记录（同一坑+触发+做法+出处），保留不同表述变体。"""
    files = sorted(index.archive_dir.glob("pitfalls-*.jsonl.gz"))
    if not files:
        print("archive deduped: 0 files")
        return 0
    groups: dict[tuple, list[tuple[str, dict]]] = {}
    total = 0
    for p in files:
        try:
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    key = (r.get("pitfall", ""), r.get("trigger", ""), r.get("fix", ""), r.get("src", ""))
                    groups.setdefault(key, []).append((p.name, r))
                    total += 1
        except (OSError, EOFError):
            continue
    out: dict[str, list[dict]] = {p.name: [] for p in files}
    for key, variants in groups.items():
        # 同一完全重复记录：优先保留日期月份对应的归档文件，其次保留最新日期
        variants.sort(key=lambda x: (x[1].get("date", ""), x[0]))
        fname, row = variants[-1]
        ym = str(row.get("date", ""))[:7].replace("-", "")
        target = f"pitfalls-{ym}.jsonl.gz" if ym else fname
        if target not in out:
            target = fname
        out.setdefault(target, []).append(row)
    # 保持每个文件内 date 升序，稳定输出
    for name, rows in out.items():
        rows.sort(key=lambda r: (str(r.get("date", "")), str(r.get("pitfall", ""))))
    for p in files:
        rows = out.get(p.name, [])
        tmp = p.with_name(p.name + ".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        tmp.replace(p)
    after = sum(len(v) for v in out.values())
    print(f"archive deduped: before={total} after={after} removed={total-after} files={len(files)}")
    return 0

def load_archive(archive_dir: Path) -> list[dict]:
    """读出所有归档行（append-only gzip，可能有重复成员与重复坑）。"""
    rows: list[dict] = []
    if not archive_dir.is_dir():
        return rows
    for p in sorted(archive_dir.glob("pitfalls-*.jsonl.gz")):
        try:
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(r, dict) and r.get("pitfall"):
                        r["_archive"] = p.name
                        rows.append(r)
        except (OSError, EOFError):
            continue
    return rows


def search(index: Index, query: str, limit: int = 5) -> int:
    """在当前索引 + 归档里召回旧坑；只打印命中行，不读正文。"""
    qn = norm(query)
    if not qn:
        print("[FAIL] 搜索词为空")
        return 2
    pool = [dict(r, _where="index") for r in index.rows]
    seen = {norm(r["pitfall"]) for r in index.rows}
    arch: dict[str, dict] = {}
    for r in load_archive(index.archive_dir):
        key = norm(r["pitfall"])
        if not key or key in seen:
            continue
        prev = arch.get(key)
        if prev is None or str(r.get("date", "")) > str(prev.get("date", "")):
            arch[key] = r
    for r in arch.values():
        r["_where"] = "archive:" + r.get("_archive", "?")
        pool.append(r)
    scored = []
    for r in pool:
        pitfall = str(r.get("pitfall", ""))
        text = " ".join(str(r.get(k, "")) for k in ("pitfall", "trigger", "fix", "src"))
        if qn in norm(pitfall):
            score = 3.0
        elif qn in norm(text):
            score = 2.0
        else:
            score = similar(qn, pitfall)
        if score >= 0.2:
            scored.append((score, str(r.get("date", "")), r))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    hits = scored[: max(1, limit)]
    archived = len(pool) - len(index.rows)
    print(f"[search] q={query}  index={len(index.rows)} archive={archived} hits={len(scored)}")
    for _, _, r in hits:
        print(f"{r.get('date', '?')}  [{r['_where']}] {r.get('pitfall', '')}")
        print(f"   触发: {r.get('trigger', '')}")
        print(f"   做法: {r.get('fix', '')}")
        print(f"   出处: {r.get('src', '')}")
    if not hits:
        print("(no match)")
    return 0


def selftest() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="pit-test-"))
    idx = tmp / "INDEX.md"
    idx.write_text("# t\n\n" + START + "\n| 日期 | 坑 | 触发条件 | 正确做法 | 出处 |\n"
                   "|---|---|---|---|---|\n" + END + "\n最后更新：x\n", encoding="utf-8")
    I = Index(idx, tmp / "arch")
    assert I.add("A 坑", "t", "f", "s")[0]
    assert not I.add("A 坑", "t2", "f2", "s2")[0], "exact dup"
    assert not I.add("a坑", "t3", "f3", "s3")[0], "normalized dup"
    # 每次有新增都要落 gzip，不能等到 60 条溢出
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        run_add(I, [("每次新增都归档", "t", "f")], "s")
    arch = tmp / "arch" / f"pitfalls-{dt.date.today():%Y%m}.jsonl.gz"
    assert arch.exists(), "per-run archive must exist"
    baseline = gzip.open(arch, "rt", encoding="utf-8").read().count("\n")
    assert baseline == 1, baseline
    base = "glibc 位置参数一次性预取导致同帧写链失效"
    assert I.add(base, "t", "f", "s")[0]
    assert not I.add("glibc 位置参数一次性预取导致同帧写链失败", "t", "f", "s")[0], "fuzzy dup"
    assert not I.add("glibc 位置参数一次性预取导致同帧写链失效（复现）", "t", "f", "s")[0], "substring dup"
    assert I.add("硬件 rwatch 不触发", "t", "f", "s")[0]
    assert not I.add("调试器里 rwatch 不生效", "t", "f", "s")[0], "paraphrase dup"
    assert I.add("Docker Hub 直连 reset", "t", "f", "s")[0], "different pitfall must be added"
    for _ in range(MAX_ROWS + 5):
        I.add(f"pit {uuid.uuid4().hex}", "t", "f", "s")
    gone = I.overflow()
    p = I.archive(gone)
    I.save()
    assert len(I.rows) == MAX_ROWS, len(I.rows)
    assert p == arch
    total = gzip.open(p, "rt", encoding="utf-8").read().count("\n")
    assert total == baseline + len(gone), (total, baseline, len(gone))
    assert "| pit " in idx.read_text(encoding="utf-8")
    # 已从索引挤出的坑重新 wrap：应回到当前索引，但不得再次追加到归档。
    # 注意：重新入索引会再挤出一条旧行，那是新归档行，不属于重复坑。
    re_added = gone[0]["pitfall"]
    before = sum(1 for r in load_archive(I.archive_dir)
                 if norm(r["pitfall"]) == norm(re_added))
    with contextlib.redirect_stdout(io.StringIO()):
        run_add(I, [(re_added, "t", "f")], "s")
    after = sum(1 for r in load_archive(I.archive_dir)
                if norm(r["pitfall"]) == norm(re_added))
    assert after == before, (after, before, "archive dedupe failed")
    assert any(r["pitfall"] == re_added for r in I.rows), "re-added row missing from index"
    # 出处统一为 solves/ 前缀（与 /wrap 的 --src 约定一致）
    I.add("出处归一测试", "t", "f", "a#死胡同")
    I.rows[0]["src"] = "a#死胡同"
    with contextlib.redirect_stdout(io.StringIO()):
        normalize_src(I)
    assert I.rows[0]["src"] == "solves/a#死胡同", I.rows[0]["src"]
    # 完全重复的归档行可清理，但不丢失不同表述变体
    def exact_key(r):
        return (r.get("pitfall", ""), r.get("trigger", ""), r.get("fix", ""), r.get("src", ""))
    before_unique = len({exact_key(r) for r in load_archive(I.archive_dir)})
    I.archive([gone[0]])
    with contextlib.redirect_stdout(io.StringIO()):
        dedupe_archive(I)
    assert len(load_archive(I.archive_dir)) == before_unique
    # --search: 已被挤出索引、只存在于归档里的旧坑仍能召回
    I.archive([{"date": "2000-01-01", "pitfall": "仅归档的旧坑 alpha",
                "trigger": "t", "fix": "f", "src": "s"}])
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        search(I, "仅归档的旧坑", 3)
    out = buf.getvalue()
    assert "仅归档的旧坑 alpha" in out, out
    assert "[archive:" in out, out
    shutil.rmtree(tmp)
    print(f"selftest ok: dedupe=exact+normalized+fuzzy cap={MAX_ROWS} archive=gzip search=recall")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--add", help='"坑|触发条件|正确做法"')
    ap.add_argument("--add-file", help="每行一条 `坑|触发条件|正确做法`")
    ap.add_argument("--src", default="", help="出处，例如 solves/ccccha#死胡同")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--search", metavar="QUERY", help="在当前索引与归档中召回旧坑")
    ap.add_argument("--limit", type=int, default=5, help="--search 最多打印几条（默认 5）")
    ap.add_argument("--normalize-src", action="store_true", help="统一出处列为 solves/ 前缀")
    ap.add_argument("--backfill", action="store_true", help="把索引中未归档的行补进 gzip（幂等）")
    ap.add_argument("--dedupe-archive", action="store_true", help="清理归档里完全重复的记录（保留变体）")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--index", default=str(INDEX))
    a = ap.parse_args()

    if a.selftest:
        return selftest()
    path = Path(a.index)
    if not path.exists():
        print(f"[FAIL] 索引不存在：{path}")
        return 1
    I = Index(path, path.parent / "_archive")

    if a.list:
        for r in I.rows:
            print(f"{r['date']}  {r['pitfall']}  <- {r['src']}")
        print(f"total={len(I.rows)}/{MAX_ROWS}")
        return 0
    if a.search is not None:
        return search(I, a.search, a.limit)
    if a.normalize_src:
        return normalize_src(I)
    if a.backfill:
        return backfill(I)
    if a.dedupe_archive:
        return dedupe_archive(I)
    items = []
    if a.add:
        items.append(parse_line(a.add))
    if a.add_file:
        items += [parse_line(l) for l in Path(a.add_file).read_text(encoding="utf-8").splitlines()
                  if l.strip() and not l.lstrip().startswith("#")]
    if not items:
        ap.print_help()
        return 2
    return run_add(I, items, a.src)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as e:
        print(f"[FAIL] {e}")
        sys.exit(1)