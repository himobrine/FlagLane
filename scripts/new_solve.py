#!/usr/bin/env python3
"""Create a challenge workspace following the solve directory contract.

Usage:
    python3 scripts/new_solve.py "<challenge name>" [--src PATH] [--category CAT] [--family tag,tag]
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BRIEF = """# {name}

- 来源 / 赛事：
- 分类：{category}
- 分值 / 难度：
- flag 格式：unknown
- 附件：{src_note}
- 时间预算：easy/medium 20 min，hard 40 min
- 家族 tags：{family}

## 初始假设

1.
2.

## 范围红线

- 只碰题目给定的主机、域名、文件
- 不扫描题目范围外的目标
- 需要攻击第三方资产时停下来问用户

## 环境

- 平台：
- 关键工具：

## 结论

- flag：
- 分类判定依据：
"""

SCOPE = """# 范围红线（mission.py 逐字注入每个 lane）

- 只碰赛题给定的主机、域名、文件。
- 不做超出题目范围的扫描、枚举、爆破。
- 遇到要求攻击第三方资产或真实目标的题目，停下来问用户。
"""

STATE = """# STATE · {name}

> 硬上限 150 行。换 pane / 升级强模型 / park 前重写。
> 重启后的第一动作是读本文件，不要重读 journal.md 重新推演。

## 已验证

-

## 已排除

-

## 待定

-

## 下一步

-
"""

DECISIONS = """# 调度决策日志

# 格式：<ISO 时间> t+<分钟>m action=tactical|second_lane|escalate_strong|park|path_rollback rule=<时间窗> fact=<id|->
"""

# 复跑入口模板。核心规则：数据路径一律用绝对路径，不依赖 cwd，也不依赖 __file__ 以外的猜测。
# Sage 的 __file__ 指向临时文件，所以非 Python 复跑一律把 artifacts 的绝对路径用 argv 传过去。
SOLVE_PY = '''#!/usr/bin/env python3
"""复跑入口：从任意 cwd 都能跑。

数据文件一律走绝对路径：
    ROOT = Path(__file__).resolve().parent.parent
    ARTIFACTS = ROOT / "artifacts"
不要把 "artifacts/xxx" 这样的相对路径写死，也不要让下游脚本依赖 cwd。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ARTIFACTS = ROOT / "artifacts"

# 下游脚本通过 argv / 环境变量拿绝对路径（Sage 的 __file__ 是临时文件，不可用）。
ENV = dict(os.environ)
ENV.setdefault("SOLVE_ROOT", str(ROOT))
ENV.setdefault("SOLVE_ARTIFACTS", str(ARTIFACTS))


def data(name: str) -> Path:
    """artifacts/<name> 的绝对路径。"""
    return ARTIFACTS / name


def main() -> int:
    # Python 解法直接写在这里；其它语言用下面这种显式调用：
    #   return subprocess.call(
    #       ["sage", str(HERE / "solve.sage"), str(data("out.txt"))],
    #       cwd=ROOT, env=ENV,
    #   )
    print("TODO: 实现 main()；数据用 data(\"<file>\") 取绝对路径")
    return 2


if __name__ == "__main__":
    sys.exit(main())
'''


def slugify(name: str) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", name.strip()).strip("-")
    return s or "challenge"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("--src", default="")
    ap.add_argument("--category", default="unknown")
    ap.add_argument("--family", default="", help="逗号分隔，如 framework:flask,vuln:ssti")
    ap.add_argument("--resource-type", default="unknown", choices=("env", "attachment", "unknown"))
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    dest = ROOT / "solves" / slugify(args.name)
    if dest.exists() and not args.force:
        print(f"[FAIL] 已存在：{dest}（用 --force 覆盖骨架）")
        return 1

    for sub in ("artifacts", "work", "work/lane", "scripts", "facts", "state"):
        (dest / sub).mkdir(parents=True, exist_ok=True)

    src_note = "无"
    if args.src:
        src = Path(args.src).expanduser().resolve()
        src_note = str(src)
        if src.is_file() and src.stat().st_size < 50 * 1024 * 1024:
            target = dest / "artifacts" / src.name
            if not target.exists():
                shutil.copy2(src, target)
            src_note += f"（已复制到 artifacts/{src.name}）"
        elif src.is_dir():
            (dest / "artifacts" / src.name).mkdir(exist_ok=True)
            src_note += f"（目录，请按需复制到 artifacts/{src.name}/）"

    brief = dest / "00-brief.md"
    if not brief.exists():
        brief.write_text(
            BRIEF.format(name=args.name, category=args.category,
                         src_note=src_note, family=args.family or "见下（framework: / vuln: / flag:）"),
            encoding="utf-8",
        )

    journal = dest / "journal.md"
    if not journal.exists():
        journal.write_text(f"# {args.name} · 解题日志\n\n", encoding="utf-8")

    flag = dest / "flag.txt"
    if not flag.exists():
        flag.write_text("", encoding="utf-8")

    index = dest / "facts" / "index.json"
    if not index.exists():
        index.write_text('{\n  "generated_at": "",\n  "facts": []\n}\n', encoding="utf-8")

    latest = dest / "state" / "latest.md"
    if not latest.exists():
        latest.write_text(STATE.format(name=args.name), encoding="utf-8")

    scope = dest / "state" / "scope.md"
    if not scope.exists():
        scope.write_text(SCOPE, encoding="utf-8")

    decisions = dest / "state" / "decisions.md"
    if not decisions.exists():
        decisions.write_text(DECISIONS, encoding="utf-8")

    scheduling = dest / "state" / "scheduling.json"
    if not scheduling.exists() or args.resource_type != "unknown":
        scheduling.write_text(
            '{\n  "resource_type": "' + args.resource_type + '",\n  "problem": "'
            + args.name.replace('"', "'") + '"\n}\n',
            encoding="utf-8",
        )

    for rel, content in (
        ("state/summary.json", '{\n  "generated_at": "",\n  "lanes": {}\n}\n'),
        ("state/gates.json", '{\n  "gates": []\n}\n'),
        ("state/lanes.json", '{\n  "lanes": {}\n}\n'),
        ("state/progress.md", "# merged lane progress\n\n"),
        ("state/targets.json", '{\n  "version": 1,\n  "targets": []\n}\n'),
    ):
        path = dest / rel
        if not path.exists():
            path.write_text(content, encoding="utf-8")

    solve_py = dest / "scripts" / "solve.py"
    if not solve_py.exists():
        solve_py.write_text(SOLVE_PY, encoding="utf-8")
        solve_py.chmod(0o755)

    try:
        import events as events_mod

        events_mod.emit_event(
            dest,
            "init",
            actor="leader",
            payload={"category": args.category, "family": args.family},
        )
    except Exception:
        pass

    print(f"[OK] 工作区：{dest}")
    print("     下一步：写 00-brief.md + state/scope.md，然后开始 triage，每步追加 journal.md 四字段")
    print("     fact 用 scripts/factgraph.py add 落盘；mission 用 scripts/mission.py 渲染")
    return 0


if __name__ == "__main__":
    sys.exit(main())