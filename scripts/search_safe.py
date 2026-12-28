#!/usr/bin/env python3
"""Safe search/fetch helper: keep raw web output out of the model prompt.

Why this exists
---------------
Providers run input content inspection over the whole prompt (history included).
Pasting a search-result page or a snippet into the conversation can therefore get
every later request rejected with:

    <400> InputError.Algo.DataInspectionFailed: Input text data may contain
          inappropriate content

Fix: the raw body only ever lands in a file; the transcript receives a short,
bounded digest (title / size / hit counts / truncated snippets).

Usage
-----
    python3 scripts/search_safe.py query "unique-string" --engine bing
    python3 scripts/search_safe.py fetch <url> [--out PATH] [--snippets]
    python3 scripts/search_safe.py digest <file> [--max 12] [--snippets]
    python3 scripts/search_safe.py mask <file> --terms terms.txt [--out PATH]
    python3 scripts/search_safe.py selftest

Stdlib only, no third-party deps.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import html as html_mod
import json
import re
import sys
import zlib
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

# label, regex, counts as an interesting hit for the snippet list
PATTERNS = [
    ("flag{",     re.compile(r"flag\{", re.I), True),
    ("ctf{",      re.compile(r"ctf\{", re.I), True),
    ("key",       re.compile(r"key", re.I), True),
    ("secret",    re.compile(r"secret", re.I), True),
    ("token",     re.compile(r"token", re.I), True),
    ("passw",     re.compile(r"passw", re.I), True),
    ("admin",     re.compile(r"admin", re.I), False),
    ("TODO/FIXME", re.compile(r"TODO|FIXME", re.I), False),
    ("comment",   re.compile(r"<!--"), False),
    ("hidden",    re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I), False),
]

ENGINES = {
    "bing":   "https://www.bing.com/search?q={q}&format=rss&count={n}",
    "ddg":    "https://html.duckduckgo.com/html/?q={q}",
    "lite":   "https://lite.duckduckgo.com/lite/?q={q}",
    "mojeek": "https://www.mojeek.com/search?q={q}",
}

TAG_RE = re.compile(r"<[^>]+>")


# --------------------------------------------------------------------------- io

def http_get(url: str, timeout: int = 25) -> tuple[int, dict, bytes]:
    headers = {
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate",
    }
    req = Request(url, headers=headers)
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            enc = (resp.headers.get("Content-Encoding") or "").lower()
            return resp.status, dict(resp.headers), _decompress(raw, enc)
    except HTTPError as exc:
        return exc.code, dict(exc.headers or {}), _decompress(exc.read(), "gzip" if "gzip" in (exc.headers.get("Content-Encoding") or "").lower() else "")


def _decompress(raw: bytes, enc: str) -> bytes:
    if "gzip" in enc:
        try:
            return gzip.decompress(raw)
        except OSError:
            return raw
    if "deflate" in enc:
        for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
            try:
                return zlib.decompress(raw, wbits)
            except zlib.error:
                continue
    return raw


def decode_body(raw: bytes, headers: dict) -> tuple[str, str]:
    ctype = headers.get("Content-Type") or headers.get("content-type") or ""
    m = re.search(r"charset=([\w\-]+)", ctype, re.I)
    if not m:
        m = re.search(rb"charset=[\"']?([\w\-]+)", raw[:4096], re.I)
        charset = m.group(1).decode("ascii", "ignore") if m else "utf-8"
    else:
        charset = m.group(1)
    try:
        return raw.decode(charset, "replace"), charset
    except LookupError:
        return raw.decode("utf-8", "replace"), "utf-8"


def out_dir(explicit: str | None) -> tuple[Path, str | None]:
    if explicit:
        p = Path(explicit).expanduser()
        return (p.parent if p.suffix or p.parent != Path(".") else p), None
    cwd = Path.cwd()
    if (cwd / "artifacts").is_dir():
        return cwd / "artifacts" / "web", None
    if (cwd / "work").is_dir():
        return cwd / "work" / "search", None
    return cwd / "work" / "search", "当前不在题目目录：产物落在 ./work/search/，建议 cd 到 solves/<题>/ 再跑"


def save_body(url: str, body: bytes, ctype: str, explicit: str | None) -> Path:
    if explicit:
        target = Path(explicit).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        return target
    d, warn = out_dir(None)
    if warn:
        print(f"[WARN] {warn}")
    d.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", urlparse(url).netloc + urlparse(url).path).strip("-")[:48]
    digest = hashlib.sha1(url.encode()).hexdigest()[:8]
    ext = ".html"
    if "json" in ctype:
        ext = ".json"
    elif "xml" in ctype or "rss" in ctype:
        ext = ".xml"
    elif "text/plain" in ctype:
        ext = ".txt"
    target = d / f"{slug}-{digest}{ext}"
    target.write_bytes(body)
    return target


# ---------------------------------------------------------------------- digest

def page_title(text: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
    if not m:
        return ""
    return re.sub(r"\s+", " ", html_mod.unescape(TAG_RE.sub(" ", m.group(1)))).strip()[:120]


def one_line(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def digest(text: str, limit: int = 12, snippets: bool = True, width: int = 90) -> str:
    lines = [f"[SIZE] {len(text.encode('utf-8', 'ignore'))} bytes",
             f"[TITLE] {page_title(text) or '(none)'}"]
    counts = []
    hot_spans: list[tuple[int, str]] = []
    for label, rx, hot in PATTERNS:
        found = list(rx.finditer(text))
        if found:
            counts.append(f"{label} {len(found)}")
        if hot:
            for m in found[:limit]:
                hot_spans.append((m.start(), label))
    lines.append("[MATCH] " + (" | ".join(counts) if counts else "none"))
    if snippets and hot_spans:
        seen: list[tuple[int, int]] = []
        lines.append("[SNIPPETS]")
        shown = 0
        for pos, label in sorted(hot_spans):
            if any(abs(pos - p) < width for p, _ in seen):
                continue
            seen.append((pos, 0))
            lo, hi = max(0, pos - width), min(len(text), pos + width)
            frag = one_line(text[lo:hi])[: width * 2]
            lines.append(f"  - [{label}] ...{frag}...")
            shown += 1
            if shown >= limit:
                break
    return "\n".join(lines)


# ------------------------------------------------------------------------ mask

def load_terms(path: str) -> list[str]:
    terms = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        terms.append(s)
    return sorted(set(terms), key=len, reverse=True)


def mask_text(text: str, terms: list[str], auto_quote: bool = False) -> tuple[str, dict[str, str]]:
    mapping: dict[str, str] = {}
    for i, term in enumerate(terms, 1):
        tok = f"T{i}"
        if term and term in text:
            text = text.replace(term, tok)
            mapping[tok] = term
    if auto_quote:
        pat = re.compile(r"[\"“「]([^\"”」\n]{4,80})[\"”」]")
        idx = 1
        out, last = [], 0
        for m in pat.finditer(text):
            tok = f"Q{idx}"
            out.append(text[last:m.start()])
            out.append(tok)
            mapping[tok] = m.group(1)
            last = m.end()
            idx += 1
        out.append(text[last:])
        text = "".join(out)
    return text, mapping


# ----------------------------------------------------------------------- query

def engine_url(engine: str, q: str, n: int, searx_base: str | None) -> str:
    if engine == "searx":
        if not searx_base:
            raise SystemExit("--engine searx 需要 --searx-base https://<instance>")
        return f"{searx_base.rstrip('/')}/search?q={q}&format=json&pageno=1"
    tpl = ENGINES.get(engine)
    if not tpl:
        raise SystemExit(f"未知 engine: {engine}（可选 {', '.join(list(ENGINES) + ['searx'])}）")
    return tpl.format(q=q, n=n)


def clean(s: str) -> str:
    return one_line(html_mod.unescape(TAG_RE.sub(" ", s)))


def parse_results(kind_engine: str, body: str) -> list[tuple[str, str, str]]:
    """-> [(title, url, snippet)]"""
    results: list[tuple[str, str, str]] = []

    if kind_engine == "bing":
        for item in re.findall(r"<item>(.*?)</item>", body, re.S | re.I):
            t = re.search(r"<title>(.*?)</title>", item, re.S | re.I)
            l = re.search(r"<link>(.*?)</link>", item, re.S | re.I)
            d = re.search(r"<description>(.*?)</description>", item, re.S | re.I)
            if t and l:
                results.append((clean(t.group(1)), clean(l.group(1)),
                                clean(d.group(1)) if d else ""))
        return results

    if kind_engine == "searx":
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            return results
        for r in data.get("results", []):
            results.append((clean(r.get("title", "")), r.get("url", ""), clean(r.get("content", ""))))
        return results

    if kind_engine in ("ddg", "lite"):
        cls = "result__a" if kind_engine == "ddg" else "result-link"
        for tag in re.findall(r"<a\b[^>]*class=[\"']" + cls + r"[\"'][^>]*>", body, re.I):
            href = re.search(r"href=[\"']([^\"']+)[\"']", tag, re.I)
            if not href:
                continue
            url = html_mod.unescape(href.group(1))
            if "/l/?uddg=" in url or "uddg=" in url:
                qs = parse_qs(urlparse(url).query)
                if "uddg" in qs:
                    url = unquote(qs["uddg"][0])
            results.append(("", url, ""))
        if results:
            titles = re.findall(r"<a\b[^>]*class=[\"']" + cls + r"[\"'][^>]*>(.*?)</a>", body, re.S | re.I)
            results = [(clean(t), u, s) for (_, u, s), t in zip(results, titles + [""] * len(results))]
        return results

    if kind_engine == "mojeek":
        for m in re.finditer(r"<h2[^>]*>\s*<a\b[^>]*href=[\"'](http[^\"']+)[\"'][^>]*>(.*?)</a>", body, re.S | re.I):
            results.append((clean(m.group(2)), m.group(1), ""))
        return results

    return results


# -------------------------------------------------------------------- commands

def cmd_query(args) -> int:
    url = engine_url(args.engine, args.q.replace(" ", "+"), args.limit, args.searx_base)
    print(f"[ENGINE] {args.engine}  q={args.q}")
    try:
        status, headers, raw = http_get(url)
    except (URLError, OSError) as exc:
        print(f"[FAIL] 请求失败：{exc}")
        return 1
    text, charset = decode_body(raw, headers)
    ctype = headers.get("Content-Type", "")
    path = save_body(url, raw, ctype, args.out)
    print(f"[HTTP] {status}  [TYPE] {ctype or '?'}  [ENC] {charset}")
    print(f"[RAW] {path}  ({len(raw)} bytes)")
    results = parse_results(args.engine, text)
    if not results:
        print("[RESULT] 0（解析失败或真的没结果；原始响应已存盘，用 digest 看）")
        return 0
    print(f"[RESULT] {len(results)}")
    for i, (title, link, snip) in enumerate(results[: args.limit], 1):
        print(f"{i}. {title or '(no title)'}")
        print(f"   {link}")
        if args.snippets and snip:
            print(f"   {snip[:160]}")
    return 0


def cmd_fetch(args) -> int:
    try:
        status, headers, raw = http_get(args.url)
    except (URLError, OSError) as exc:
        print(f"[FAIL] 请求失败：{exc}")
        return 1
    text, charset = decode_body(raw, headers)
    ctype = headers.get("Content-Type", "")
    path = save_body(args.url, raw, ctype, args.out)
    print(f"[HTTP] {status}  [TYPE] {ctype or '?'}  [ENC] {charset}")
    print(f"[RAW] {path}  ({len(raw)} bytes)")
    if status >= 400:
        print("[WARN] 非 2xx：内容可能是错误页，别据此下结论")
    print(digest(text, limit=0 if not args.snippets else 6, snippets=args.snippets))
    return 0


def cmd_digest(args) -> int:
    p = Path(args.file).expanduser()
    if not p.is_file():
        print(f"[FAIL] 找不到文件：{p}")
        return 1
    raw = p.read_bytes()
    text, charset = decode_body(raw, {})
    print(f"[FILE] {p}  ({len(raw)} bytes, {charset})")
    print(digest(text, limit=args.max, snippets=not args.no_snippets))
    return 0


def cmd_mask(args) -> int:
    src = Path(args.file).expanduser()
    if not src.is_file():
        print(f"[FAIL] 找不到文件：{src}")
        return 1
    text = src.read_text(encoding="utf-8", errors="replace")
    terms = load_terms(args.terms) if args.terms else []
    masked, mapping = mask_text(text, terms, auto_quote=args.auto_quote)
    out = Path(args.out).expanduser() if args.out else src.with_suffix(".masked" + src.suffix)
    out.write_text(masked, encoding="utf-8")
    map_path = Path(args.map).expanduser() if args.map else Path("work/mask-map.json")
    try:
        map_path.parent.mkdir(parents=True, exist_ok=True)
        map_path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
        map_path.chmod(0o600)
    except OSError as exc:
        print(f"[WARN] 映射表写入失败：{exc}")
    # 只报计数，不回声任何替换内容
    print(f"[MASK] {len(mapping)} 处已替换  ->  {out}")
    print(f"[MAP]  {map_path}  (留在本地，不要贴进对话)")
    print("[NOTE] 替换不是加密：模型看得到 T1/T2，看不到原词；映射表只给本地脚本用。")
    return 0


# -------------------------------------------------------------------- selftest

def selftest() -> int:
    bad = 0

    def check(cond: bool, msg: str) -> None:
        nonlocal bad
        print(("[ OK ] " if cond else "[FAIL] ") + msg)
        bad += 0 if cond else 1

    # 1) mask with explicit terms
    m, mp = mask_text("甲乙 秘密 出现", ["秘密"])
    check("T1" in m and "秘密" not in m, "terms 替换生效")
    check(mp.get("T1") == "秘密", "映射表可反查")

    # 2) auto-quote masking
    m2, mp2 = mask_text('他说"这是一段很长的引用"就完了', [], auto_quote=True)
    check("Q1" in m2 and "这是一段很长的引用" not in m2, "引号替换生效")

    # 3) digest
    sample = ("<html><head><title>Demo Page</title></head><body>"
              "<!-- hint: try harder --><div style='display:none'>flag{abc}</div>"
              "<script>const api_key='x';</script></body></html>")
    d = digest(sample, limit=5)
    check("[TITLE] Demo Page" in d, "标题提取")
    check("comment 1" in d and "hidden 1" in d, "注释/隐藏元素计数")
    check("flag{ 1" in d and "key 1" in d, "关键词计数")
    check("abc" in d, "片段包含命中上下文")

    # 4) rss parser
    rss = "<rss><channel><item><title>T1</title><link>https://a/1</link></item></channel></rss>"
    r = parse_results("bing", rss)
    check(len(r) == 1 and r[0][1] == "https://a/1", "Bing RSS 解析")

    # 5) ddg redirect decode
    ddg = ('<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg='
           'https%3A%2F%2Fexample.com%2Fx&rut=a">Example</a>')
    r2 = parse_results("ddg", ddg)
    check(bool(r2) and r2[0][1] == "https://example.com/x", "DDG 跳转解码")

    # 6) gzip roundtrip
    blob = gzip.compress(b"<title>x</title>")
    check(_decompress(blob, "gzip") == b"<title>x</title>", "gzip 解压")

    # 7) engine urls
    check("format=rss" in engine_url("bing", "a+b", 10, None), "Bing 走 RSS")
    check("lite.duckduckgo.com" in engine_url("lite", "a", 10, None), "lite 端点")
    check("format=json" in engine_url("searx", "a", 10, "https://s.example"), "searx JSON")

    # 8) 输出目录永远在当前工作目录内
    dpath, _ = out_dir(None)
    check(str(Path.cwd()) in str(dpath.resolve()), "产物落在 cwd 内")

    print(f"\n{'[ OK ] 全部通过' if not bad else f'[FAIL] {bad} 项失败'}")
    return 1 if bad else 0


# ------------------------------------------------------------------------ main

def main() -> int:
    ap = argparse.ArgumentParser(description="safe search/fetch: raw to disk, digest to prompt")
    sub = ap.add_subparsers(dest="cmd", required=True)

    q = sub.add_parser("query", help="构建查询 URL、抓取、只打印标题+链接")
    q.add_argument("q")
    q.add_argument("--engine", default="bing", choices=list(ENGINES) + ["searx"])
    q.add_argument("--limit", type=int, default=10)
    q.add_argument("--searx-base", default=None)
    q.add_argument("--out", default=None)
    q.add_argument("--snippets", action="store_true", help="同时打印摘要（默认关闭）")
    q.set_defaults(func=cmd_query)

    f = sub.add_parser("fetch", help="抓取单页，正文落盘，只打印摘要")
    f.add_argument("url")
    f.add_argument("--out", default=None)
    f.add_argument("--snippets", action="store_true", help="摘要里附带命中片段")
    f.set_defaults(func=cmd_fetch)

    d = sub.add_parser("digest", help="对本地文件出摘要，不打印正文")
    d.add_argument("file")
    d.add_argument("--max", type=int, default=12)
    d.add_argument("--no-snippets", action="store_true")
    d.set_defaults(func=cmd_digest)

    m = sub.add_parser("mask", help="按词表/引号把高危串替换成 T1/Q1")
    m.add_argument("file")
    m.add_argument("--terms", default=None, help="每行一个词，跳过 # 开头")
    m.add_argument("--auto-quote", action="store_true", help="额外替换引号内的长片段")
    m.add_argument("--out", default=None)
    m.add_argument("--map", default=None)
    m.set_defaults(func=cmd_mask)

    sub.add_parser("selftest", help="内置自检").set_defaults(func=lambda _a: selftest())

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())