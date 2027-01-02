#!/usr/bin/env python3
"""Render a subagent mission with the parts leaders forget to copy.

The mission is the subagent's only context. SCOPE and REVISION ORDER must appear
verbatim, and the first instruction must point at STATE + the fact index instead of
the full journal.

Usage:
    python3 scripts/mission.py --solve <name> --lane 2 \
        --hypothesis "SSTI in the name parameter" \
        --do "probe {{7*7}}" --do "read config via SSTI" \
        [--revision revision-20261124-120301] [--family framework:flask] [--family vuln:ssti]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ctf_common import resolve_solve, split_values
from factgraph import family_brief

DEFAULT_SCOPE = """- 只碰赛题给定的主机、域名、文件。
- 不做超出题目范围的扫描、枚举、爆破。
- 遇到要求攻击第三方资产或真实目标的题目，停下来问用户。"""


def resolve_revision(solve: Path, value: str | None) -> Path | None:
    if not value:
        return None
    direct = Path(value).expanduser()
    if direct.is_file():
        return direct
    candidates = [value, f"revision-{value}", f"{value}.md", f"revision-{value}.md"]
    if value.startswith("rev-"):
        short = value[4:]
        candidates += [f"revision-{short}", f"revision-{short}.md"]
    for name in candidates:
        path = solve / "state" / name
        if path.is_file():
            return path
    raise SystemExit(f"[FAIL] REVISION ORDER 不存在：{value}（state/ 下未找到）")


def render(args) -> str:
    solve = resolve_solve(args.solve)
    name = solve.name
    scope_path = solve / "state" / "scope.md"
    if scope_path.is_file():
        scope = scope_path.read_text(encoding="utf-8", errors="replace").strip()
    else:
        scope = DEFAULT_SCOPE
    revision = resolve_revision(solve, args.revision)
    probes = [p for p in (args.probes or []) if p.strip()] or ["见 hypothesis，自选最便宜的两个探针"]
    family_tags = split_values(args.family)
    rows = family_brief(solve, family_tags) if family_tags else []

    out: list[str] = []
    out.append(f"MISSION lane-{args.lane} — {name}" + (f"（{args.category}）" if args.category else ""))
    lane_id = getattr(args, "lane_id", "") or f"{name}-L{args.lane}"
    parent_text = str(getattr(args, "parent", "") or "root")
    step_val = getattr(args, "step", None)
    if step_val is None:
        step_text = "1" if parent_text == "root" else "?"
    else:
        step_text = str(step_val)
    out.append(f"Direction tree: node={lane_id} parent={parent_text} step={step_text} (leader decides expansion and pruning)")
    out.append("")
    out.append(f"Read `solves/{name}/state/latest.md` first, then `solves/{name}/facts/index.json`")
    out.append("(title + summary only). Open a fact's `doc` only after a title/summary hit.")
    out.append("Do not re-read `journal.md` and do not re-plan the challenge.")
    out.append("")
    out.append("## SCOPE（逐字，不可协商）")
    out.append("")
    out.append(scope)
    out.append("")
    if revision:
        out.append(f"## REVISION ORDER {revision.stem}（先执行，再开新探针）")
        out.append("")
        out.append(revision.read_text(encoding="utf-8", errors="replace").strip())
        out.append("")
    if family_tags:
        out.append("## 家族简报（来自其他已解题的 title/summary 层，不含原始证据）")
        out.append("")
        if rows:
            for row in rows:
                out.append(
                    f"- [{row.get('id')}] {row.get('solve')} — {row.get('title')} — {row.get('summary')}"
                )
        else:
            out.append("- （无同家族线索）")
        out.append("")
        out.append("简报只用于选探针，所有结论必须在本题重新验证。")
        out.append("")
    out.append(f"Hypothesis: {args.hypothesis}")
    out.append("Direction is fixed: sibling lanes may run other directions in parallel; stay on your assigned direction and do not duplicate their hypotheses.")
    out.append(f"Budget: {args.budget} seconds, then stop and report.")
    out.append("Do, in order:")
    for i, probe in enumerate(probes, 1):
        out.append(f"{i}. {probe}")
    out.append("")
    out.append(
        "Human verification (hard stop): if any page/action requires CAPTCHA, slider, SMS/email code, "
        "2FA, or an anti-bot 'verify you are human' check, stop immediately. Do NOT retry, refresh, OCR, "
        "use third-party captcha solvers, change IP/account, clear cookies or re-login; keep the browser "
        "page/session open. Report with:"
    )
    out.append(
        f"`python3 scripts/lane_report.py event --solve {name} --lane {lane_id} --phase human_verify "
        "--message \"HUMAN_VERIFY_REQUIRED url=<...> need=<...>\"` and "
        f"`python3 scripts/lane_report.py summary --solve {name} --lane {lane_id} --status waiting "
        "--last-summary \"HUMAN_VERIFY_REQUIRED url=<...> need=<...>\"`, "
        "then return `STATUS: BLOCKED_HUMAN_VERIFY` and stop probing."
    )
    out.append(
        "Banned site: never access Amap / Gaode Maps (amap.com, gaode.com and subdomains such as "
        "ditu/lbs/m/restapi) — it cannot pass human verification in the MCP browser. For maps, "
        "geocoding or OSINT use OpenStreetMap (openstreetmap.org) / Nominatim / Overpass (respect "
        "rate limits) or challenge-provided/local data instead; if any other map source asks for "
        "human verification, stop per the rule above."
    )
    out.append(
        "Missing info (ask human early): if required information cannot be found after a bounded "
        "search (login/paywall/deleted page/unknown target/missing hint, or 2 clean negative probes), "
        "stop searching and report `INFO_NEEDED: <what info is needed> | URL: <concrete URL>` via "
        f"`lane_report.py event --solve {name} --lane {lane_id} --phase missing_info --message "
        "\"INFO_NEEDED: <what> | URL: <url>\"` and `lane_report.py summary --status waiting "
        "--last-summary \"INFO_NEEDED: <what> | URL: <url>\"`, then return "
        "`STATUS: BLOCKED_MISSING_INFO` and stop probing. Always include the concrete URL(s). "
        "The human handles it with NO restrictions (any browser/account/network/tool, including "
        "sites banned for agents); never impose agent restrictions on the human."
    )
    out.append("")
    out.append("Return exactly:")
    out.append("- `STATUS: CONFIRMED|PARTIAL|FAILED|BLOCKED_HUMAN_VERIFY|BLOCKED_MISSING_INFO`")
    out.append("- up to 10 evidence lines")
    out.append("- one reproduce command")
    out.append("- one next step")
    out.append("- candidate next directions (`NEXT_DIRECTIONS: <direction> | <falsifiable hypothesis> | <cheapest first probe>`, one per line; leader decides, omit if none)")
    out.append("- suggested branch prune (`SUGGEST_PRUNE: <evidence summary>` or `SUGGEST_PRUNE: -`; leader decides, never prune yourself)")
    out.append("- `FACT` blocks for anything that should survive this lane:")
    out.append("")
    out.append("```text")
    out.append("FACT type=<host|service|cred|vuln|loot|flag|note> confidence=<high|medium|low> basis=<direct_exec|external|inference> parents=<id,id|->")
    out.append("title: <one line>")
    out.append("summary: <structured summary>")
    out.append("refs: artifacts/<lane-log>")
    out.append("```")
    out.append("")
    out.append(f"Write only under `solves/{name}/artifacts/` and `solves/{name}/work/`.")
    out.append("Never write `facts/`, `state/`, `journal.md`, `flag.txt`, `submission.md`.")
    out.append("Never dispatch subagents. No raw dumps.")
    out.append("")
    lane_id = getattr(args, "lane_id", "") or f"{name}-L{args.lane}"
    out.append(f"## Lane 上报（强制，路径只允许 solves/{name}/work/lane/{lane_id}/）")
    out.append("")
    out.append(f"lane_id: `{lane_id}`" + (f"  token: `{args.token}`" if getattr(args, "token", "") else ""))
    out.append("")
    out.append("开始前先读 `work/lane/<lane_id>/steer.md` 与 `push.md`（若存在），优先执行其中的人工修正/轻推指令。")
    out.append("过程与摘要用下列命令上报（不要直接把长日志粘回父会话）：")
    out.append("")
    out.append(f"```bash")
    out.append(f"python3 scripts/lane_report.py init --solve {name} --lane {lane_id}")
    out.append(f"python3 scripts/lane_report.py summary --solve {name} --lane {lane_id} --status running --last-summary '<一句话进展>' --confidence high|medium|low")
    out.append(f"python3 scripts/lane_report.py event --solve {name} --lane {lane_id} --phase explore --message '<阶段摘要>' --action '<命令/工具签名>' --error '<如报错>'")
    out.append(f"python3 scripts/lane_report.py progress --solve {name} --lane {lane_id} --line '<细节>'")
    out.append("```")
    out.append("")
    out.append("上报节律（强制）：每完成 2–3 次工具调用，或距上次上报超过 60 秒，必须再运行一次 `summary` + `event`；关键结论出现时立即上报，不要等结束一次性返回。")
    out.append("每完成一步探针至少写一条 event；被拒绝/报错时把错误摘要写进 --error，供 leader 检测重复循环。")
    out.append("禁止空转重读：同一个 `state/latest.md` / `facts/index.json` 不要反复读取（同一路径 >2 次即视为空转），除非文件已更新或你刚写入了新 FACT；需要细节时读 `progress.md` 或单个 fact doc。")
    out.append("运行中可执行 `python3 scripts/ctf_scheduler.py renew --token <上述 token>` 续期；结束时由 leader release。")
    out.append("")
    return "\n".join(out)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="render a CTF lane mission")
    ap.add_argument("--solve", required=True)
    ap.add_argument("--lane", default="1")
    ap.add_argument("--category", default="")
    ap.add_argument("--hypothesis", required=True)
    ap.add_argument("--do", dest="probes", action="append", default=[])
    ap.add_argument("--budget", type=int, default=150)
    ap.add_argument("--revision", default="")
    ap.add_argument("--family", action="append", default=[])
    ap.add_argument("--lane-id", default="")
    ap.add_argument("--token", default="")
    ap.add_argument("--parent", default="", help="parent lane id (root if omitted)")
    ap.add_argument("--step", type=int, default=None, help="direction-tree step/layer")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    print(render(args))
    return 0


if __name__ == "__main__":
    sys.exit(main())