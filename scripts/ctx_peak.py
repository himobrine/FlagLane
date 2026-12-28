#!/usr/bin/env python3
"""Measure real context growth per session from the opencode database.

Answers three questions: would this session have fit in a 128k window, what ate
the window, and which turns broke the AGENTS.md read discipline.

Usage:
    python3 scripts/ctx_peak.py --all
    python3 scripts/ctx_peak.py --session rsa --detail
    python3 scripts/ctx_peak.py --all --strict      # 违规即非零退出
    python3 scripts/ctx_peak.py --session rsa --alert 3000
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

DB = Path.home() / ".local/share/opencode/opencode.db"
ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / ".opencode/skills"

RATIO = 3.32          # chars/token, 实测于 vendor 英文 markdown
BIG_OUTPUT = 8 * 1024  # AGENTS.md: 单次输出 >8KB 必须先 head/grep
ALERT_DELTA = 6000     # 单轮 prompt 增量告警线
KNOWLEDGE = ".opencode/skills"


def load_session(db: sqlite3.Connection, sid: str) -> list[dict]:
    rows = db.execute(
        "select type, seq, data from session_message where session_id=? order by seq",
        (sid,),
    ).fetchall()
    out = []
    for typ, seq, raw in rows:
        d = json.loads(raw)
        parts, chars = [], 0
        if typ == "assistant":
            for part in d.get("content", []):
                ptype = part.get("type", "?")
                label, name, path, skill_id = ptype, None, "", None
                out_chars = 0
                if ptype == "tool":
                    st = part.get("state", {})
                    inp = st.get("input", {}) or {}
                    name = part.get("name") or "tool"
                    path = inp.get("path", "") or ""
                    in_chars = len(json.dumps(inp, ensure_ascii=False))
                    out_chars = sum(len(c.get("text", "")) for c in st.get("content", []))
                    chars += in_chars + out_chars
                    label = name
                    if name == "skill":
                        skill_id = inp.get("id")
                        label = f"skill:{skill_id}"
                    parts.append({
                        "label": label, "name": name, "path": path,
                        "skill_id": skill_id, "chars": in_chars + out_chars,
                        "out_chars": out_chars, "kind": "tool",
                    })
                    continue
                n = len(part.get("text", "") or part.get("thinking", ""))
                chars += n
                parts.append({"label": label, "name": None, "path": "", "skill_id": None,
                              "chars": n, "out_chars": 0, "kind": ptype})
        else:
            chars = len(d.get("text", ""))
            parts.append({"label": "user", "name": None, "path": "", "skill_id": None,
                          "chars": chars, "out_chars": 0, "kind": "user"})
        out.append({
            "type": typ, "seq": seq, "chars": chars,
            "tokens": d.get("tokens") if typ == "assistant" else None,
            "parts": parts,
        })
    return out


def prompt_of(m: dict) -> int:
    t = m["tokens"] or {}
    return int(t.get("input", 0)) + int((t.get("cache") or {}).get("read", 0))


def analyse(msgs: list[dict]) -> dict:
    turns, prev_prompt, prev_parts, prev_chars, pending = [], 0, [], 0, 0
    for m in msgs:
        if m["type"] != "assistant":
            pending += m["chars"]
            continue
        p = prompt_of(m)
        if p == 0:  # 仍在流式输出的最后一轮
            continue
        cause = max(prev_parts, key=lambda x: x["chars"], default=None)
        prev_parts, prev_chars, pending = m["parts"], m["chars"], 0
        turns.append({
            "seq": m["seq"], "prompt": p, "delta": p - prev_prompt,
            "out": int((m["tokens"] or {}).get("output", 0)),
            "cause": cause, "cause_chars": prev_chars + pending,
        })
        prev_prompt = p
    drops = []
    for i, t in enumerate(turns):
        if i and t["delta"] < -1000:
            drops.append({"seq": t["seq"], "before": turns[i - 1]["prompt"],
                          "after": t["prompt"]})
    return {"turns": turns, "drops": drops,
            "peak": max((t["prompt"] for t in turns), default=0),
            "first": turns[0]["prompt"] if turns else 0}


def audit(msgs: list[dict]) -> list[dict]:
    """逐条检查 AGENTS.md 的读取纪律：重复读 SKILL.md / 大输出整读。"""
    loaded, findings = set(), []
    for m in msgs:
        if m["type"] != "assistant":
            continue
        for p in m["parts"]:
            if p["name"] == "skill" and p["skill_id"]:
                loaded.add(p["skill_id"])
                findings.append({"seq": m["seq"], "kind": "常驻", "what": f"加载 {p['label']}",
                                 "chars": p["chars"], "fix": "有意为之，记入常驻成本"})
                continue
            if p["name"] not in ("read", "shell"):
                continue
            path = p["path"]
            if p["name"] == "read" and path.endswith("SKILL.md"):
                owner = (path.split(f"/{KNOWLEDGE}/")[-1].split("/")[0]
                         if f"/{KNOWLEDGE}/" in path else None)
                if owner and owner in loaded:
                    findings.append({"seq": m["seq"], "kind": "违规",
                                     "what": f"load 后重复读 {owner}/SKILL.md",
                                     "chars": p["out_chars"], "fix": "删掉这次 read"})
                    continue
                if owner:
                    findings.append({"seq": m["seq"], "kind": "常驻",
                                     "what": f"直接读 {owner}/SKILL.md",
                                     "chars": p["out_chars"], "fix": "正文已注入时不需要"})
                    continue
            if p["out_chars"] > BIG_OUTPUT and KNOWLEDGE not in path:
                findings.append({"seq": m["seq"], "kind": "告警",
                                 "what": f"{p['name']} 输出 {p['out_chars']/1024:.0f}KB",
                                 "chars": p["out_chars"],
                                 "fix": "先 head/grep 或重定向到 work/"})
    return findings


def skill_report(name: str) -> tuple[int, str]:
    p = SKILLS / name / "SKILL.md"
    if not p.is_file():
        return 0, f"{name}: 找不到"
    idx = len(p.read_bytes())
    topics = sorted(x for x in p.parent.glob("*.md") if x.name != "SKILL.md")
    mean = sum(len(f.read_bytes()) for f in topics) / len(topics) if topics else 0
    tok = int((idx + 2 * mean) / RATIO)
    return tok, (f"{name}: 索引 {idx/1024:.0f}KB + 2×topic(均值 {mean/1024:.0f}KB) "
                 f"≈ {tok/1000:.1f}k tok  [{len(topics)} topics]")


def selftest() -> int:
    """审计规则自检：1 违规（重复读）+ 1 告警（大输出）+ 知识文件不误报。"""
    def part(name, path="", skill_id=None, out_chars=0, label=None):
        return {"label": label or (f"skill:{skill_id}" if skill_id else name),
                "name": name, "path": path, "skill_id": skill_id,
                "chars": out_chars, "out_chars": out_chars, "kind": "tool"}

    msgs = [
        {"type": "assistant", "seq": 1, "chars": 0, "tokens": None, "parts": [
            part("skill", skill_id="ctf-x", out_chars=43000)]},
        {"type": "assistant", "seq": 2, "chars": 0, "tokens": None, "parts": [
            part("read", "/w/.opencode/skills/ctf-x/SKILL.md", out_chars=43000)]},
        {"type": "assistant", "seq": 3, "chars": 0, "tokens": None, "parts": [
            part("shell", out_chars=9000)]},
        {"type": "assistant", "seq": 4, "chars": 0, "tokens": None, "parts": [
            part("read", "/w/.opencode/skills/ctf-y/topic.md", out_chars=21000)]},
    ]
    kinds = [f["kind"] for f in audit(msgs)]
    ok = kinds == ["常驻", "违规", "告警"]
    if not ok:
        print(f"[FAIL] audit selftest: {kinds}")
        return 1
    print("selftest ok: 重复读=违规 / 大输出=告警 / 知识文件不误报")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB))
    ap.add_argument("--session", help="session id / slug / title 片段")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--window", type=int, default=128000)
    ap.add_argument("--alert", type=int, default=ALERT_DELTA)
    ap.add_argument("--detail", action="store_true")
    ap.add_argument("--strict", action="store_true", help="有违规时非零退出")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--project", action="append", default=[])
    args = ap.parse_args()

    if args.selftest:
        return selftest()

    db = sqlite3.connect(args.db)
    rows = db.execute(
        "select id, slug, title, coalesce(time_compacting, 0) from session_v2").fetchall()
    if args.session:
        n = args.session.lower()
        rows = [r for r in rows
                if n in r[0].lower() or n in (r[1] or "").lower() or n in (r[2] or "").lower()]
    elif not args.all:
        ap.error("需要 --all 或 --session")

    worst, bad_total, bad_tok, compact_total = 0.0, 0, 0, 0
    for sid, slug, title, compacted_at in rows:
        msgs = load_session(db, sid)
        res = analyse(msgs)
        if not res["turns"]:
            continue
        peak = res["peak"]
        worst = max(worst, peak / args.window)
        find = audit(msgs)
        bad = [f for f in find if f["kind"] == "违规"]
        warn = [f for f in find if f["kind"] == "告警"]
        bad_total += len(bad)
        bad_tok += sum(f["chars"] for f in bad)
        compact_total += len(res["drops"]) or (1 if compacted_at else 0)

        print(f"\n{sid}  [{slug}]  {title or ''}")
        print(f"  轮次 {len(res['turns'])}  首轮固定成本 {res['first']/1000:.1f}k  "
              f"峰值 {peak/1000:.1f}k = {peak/args.window:.0%} of {args.window//1000}k")
        if res["drops"]:
            for d in res["drops"]:
                print(f"  ⇩ 压缩 @seq {d['seq']}：{d['before']/1000:.1f}k -> "
                      f"{d['after']/1000:.1f}k（峰值按压缩前 {d['before']/1000:.1f}k 计）")
        elif compacted_at:
            print(f"  ⇩ time_compacting 已置位（{compacted_at}），但本轮记录无骤降")
        else:
            print("  ⇩ 压缩：未发生")

        if find:
            print("  纪律审计：")
            for f in find:
                tok = f["chars"] / RATIO / 1000
                mark = {"违规": "✗", "告警": "!", "常驻": "·"}[f["kind"]]
                print(f"    {mark} seq {f['seq']:>4} [{f['kind']}] {f['what']} "
                      f"≈{tok:.1f}k tok — {f['fix']}")
        if bad or warn:
            reclaim = sum(f["chars"] for f in bad + warn) / RATIO / 1000
            print(f"  可回收 ≈ {reclaim:.1f}k tok = {reclaim*1000/args.window:.0%} of "
                  f"{args.window//1000}k（{len(bad)} 违规 + {len(warn)} 告警）")

        if args.detail:
            print(f"  {'seq':>4} {'prompt':>7} {'Δ':>7} {'out':>5}  周期内最大的块")
            for i, t in enumerate(res["turns"]):
                c = t["cause"]
                note = ""
                if c and c["chars"] > 1500:
                    note = f"{c['label']} {c['chars']/1024:.0f}KB"
                    if c["label"].startswith("skill:"):
                        note += "  <== 常驻知识加载"
                flag = "  << 告警" if i and t["delta"] >= args.alert else ""
                print(f"  {t['seq']:>4} {t['prompt']:>7} {t['delta']:>+7} "
                      f"{t['out']:>5}  {note}{flag}")

    if args.project:
        print(f"\n投影（比率 {RATIO}）:")
        total = 0
        for name in args.project:
            tok, line = skill_report(name)
            print(f"  + {line}")
            total += tok
        print(f"  额外常驻合计 ≈ {total/1000:.1f}k tok = {total/args.window:.0%} of "
              f"{args.window//1000}k")

    print(f"\n最差会话占用 {worst:.0%} of {args.window//1000}k；"
          f"违规 {bad_total} 项（约 {bad_tok/RATIO/1000:.1f}k tok 可回收）；"
          f"压缩 {compact_total} 次")
    if worst >= 0.85:
        print("[!] 已到 85% —— 按 AGENTS.md 收口：停止探索，交付或明确放弃")
    return 1 if (args.strict and bad_total) else 0


if __name__ == "__main__":
    raise SystemExit(main())