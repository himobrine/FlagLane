# CTF Skill Pack

给 opencode 用的 CTF 解题骨架：一个主 agent 管时间与决策，六个专业子 agent 干活，
四层记录保证 writeup 不用事后补写。

配套设计文档：`prd-v2.md`。

## 组成

```text
.opencode/agents/ctf-leader.md      primary，分诊 + 派发 + 记录
.opencode/agents/ctf-{web,pwn,rev,crypto,forensics,misc}.md   subagent
.opencode/skills/ctf-speedrun/      时间盒与放弃规则（自写）
.opencode/skills/ctf-orchestrator/  分诊路由（一次只加载一个专业 skill）
.opencode/skills/ctf-solve-teach/   journal 四字段 + 目录契约
.opencode/skills/ctf-writeup/       submission.md 生成
.opencode/skills/ctf-{web,pwn,reverse,crypto,forensics,misc}/
                                    知识库（vendor，上游 ljagiello/ctf-skills，MIT）
scripts/setup.sh                    探测版本并生成配置
scripts/pick_model.py               从 models --verbose 推导快/慢档
scripts/new_solve.py                建题目工作区（含 facts/ state/）
scripts/factgraph.py                typed fact：add / invalidate / recheck / checkpoint / rollback / check
scripts/mission.py                  渲染 lane mission（STATE+graph、SCOPE、REVISION ORDER、家族简报）
scripts/check_solve.py              校验目录契约、journal、fact schema、revision 覆盖、STATE 行数
scripts/vendor_sync.py              落地 / 校验 vendor 知识库
ctf.config.json                     时间盒、强模型用途、STATE 行数、fact 上限等默认值
tests/test_factgraph.py             回滚 / mission / STATE / CLI / 工具脚本的回归测试
vendor/ctf-skills-main/             上游原样快照（不参与运行）
vendor/VENDOR.md                    来源、改动记录、升级流程
```

## 安装

```bash
cd <本目录>
bash scripts/setup.sh            # 自动判断 1.x / 2.x 并写 .opencode/opencode.json
python3 scripts/pick_model.py    # 读出推荐的快档 / 慢档
source scripts/ctf_env.sh        # 激活 ~/.ctf-tools/venv（pwntools/angr/qiling/volatility3 等）
```

把 `pick_model.py` 的输出填进 `AGENTS.md` 的「本次运行参数」，然后重启 opencode。

工具链（上游脚本，装到 `~/.ctf-tools/`）：

```bash
cd vendor/ctf-skills-main
bash scripts/install_ctf_tools.sh --verify   # 看缺什么
bash scripts/install_ctf_tools.sh python     # Python 组（venv）
bash scripts/install_ctf_tools.sh pat        # PayloadsAllTheThings（需联网）
```

pip 走 `~/.ctf-tools/venv/pip.conf` 里的清华镜像；直连 pypi 只有 ~40 kB/s，容易超时。
`pick_model.py` 在 2.x 下读 `opencode api GET /api/model`，1.x 下回落到 `models --verbose`。

Sage 相关（`coppersmith` / `crypto-attacks` 的部分攻击）：

```bash
sage -c "..."          # Kali 打包的 sage 没有 -python 参数
sage some_script.py
```

## 用法

```bash
python3 scripts/new_solve.py "题目名" --src ./attachment.zip --category forensics \
  --family framework:flask,vuln:ssti
opencode                         # 默认 agent 已是 ctf-leader
```

解题过程中每步追加 `journal.md`；lane 返回的 FACT 由 leader 落盘：

```bash
python3 scripts/factgraph.py add solves/题目名 --type vuln --title "..." \
  --summary "..." --confidence high --basis direct_exec --parent service-002
python3 scripts/factgraph.py invalidate solves/题目名 vuln-003 --reason "..." --evidence "..."
python3 scripts/mission.py --solve 题目名 --lane 2 --hypothesis "..." --revision revision-...
```

flag 确认后立刻生成 `submission.md`，最后：

```bash
python3 scripts/check_solve.py solves/题目名 --during-contest --strict-graph
python3 -m unittest discover tests -v
```

## 兼容性

- agent 文件使用 1.x 兼容 frontmatter（`permission:`），2.x 会自动翻译，一套文件两版通用。
- 配置文件由 `setup.sh` 按版本生成，不要手写跨版本共用的配置。
- skill 目录名即 skill ID，改名会让路由失效。
