# CTF Skill Pack

给 opencode 用的 CTF 解题骨架：一个主 agent 管时间与决策，六个专业子 agent 干活，
四层记录保证 writeup 不用事后补写。

配套设计文档：`prd-v2.md`（环境与版本兼容矩阵）、`prd_prive.txt`（v1.1 正式稿：OpenCode + DeepSeek 适配版）。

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
scripts/check_solve.py              校验目录契约、journal、fact schema、revision 覆盖、STATE 行数、凭据扫描
scripts/vendor_sync.py              落地 / 校验 vendor 知识库
scripts/credscan.py                 扫描 solve 记录中的疑似凭据（--strict-creds 阻断导出）
scripts/guard.py                    凭据路径 guard（.env / auth.json / *.enc.json 等 deny）
scripts/events.py                   state/events.jsonl 事件流：emit / list / validate / replay
scripts/replay.py                   按 task_id 重建决策链（events 的 replay 包装）
scripts/ctf_scheduler.py            外部调度器：队列、方向配额、timebox、429 冷却/重试
scripts/model_probe.py              模型端点 probe、Retry-After 解析、候选池冷却切换
scripts/local_tools.py              本地确定性工具：hash / base64 / hex / regex / fingerprint
ctf.config.json                     时间盒、强模型用途、STATE 行数、fact 上限、scheduler/model_probe 默认值
tests/test_factgraph.py             回滚 / mission / STATE / CLI / 工具脚本的回归测试
tests/test_scheduler_events.py      凭据扫描 / 事件流 / probe / scheduler / 本地工具测试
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
python3 scripts/check_solve.py solves/题目名 --during-contest --strict-graph --strict-creds
python3 -m unittest discover tests -v
```

外部调度器（P1）与事件流（P2）：

```bash
# 入队一个 lane；command 可为 opencode run / wrapper，占位符 {task_id} {solve} {direction} {lane} {model}
python3 scripts/ctf_scheduler.py enqueue --solve 题目名 --direction web --lane 1 \
  --command 'opencode run "..."' --timeout-min 3
python3 scripts/ctf_scheduler.py run --poll 0.2
python3 scripts/ctf_scheduler.py status

# 事件流与回放（factgraph/new_solve/scheduler 会自动埋点）
python3 scripts/events.py list solves/题目名
python3 scripts/events.py validate solves/题目名
python3 scripts/replay.py solves/题目名

# 模型 probe（OpenAI 兼容 /models；密钥从环境变量读取，不进日志）
python3 scripts/model_probe.py probe --base-url https://api.example.com/v1 \
  --api-key-env DEEPSEEK_API_KEY

# 本地确定性操作
python3 scripts/local_tools.py fingerprint artifacts/sample.bin
```

凭据隔离：`scripts/setup.sh` 生成的 2.x 配置包含 `.env` / `auth.json` / `service.json` / `*.enc.json` 的 read/edit deny 权限；`check_solve.py` 默认对疑似凭据告警，导出闸门加 `--strict-creds` 阻断。

答案形状闸门：`check_solve.py` 解析 `00-brief.md` 的 `flag 格式` 并校验 `flag.txt` 的前缀/括号/分隔符形状；不匹配直接 FAIL（例如题面要 `NSSCTF{...}` 却落盘 `flag{...}`）。格式缺失或 `unknown` 时给出 WARN。

## 兼容性

- agent 文件使用 1.x 兼容 frontmatter（`permission:`），2.x 会自动翻译，一套文件两版通用。
- 配置文件由 `setup.sh` 按版本生成，不要手写跨版本共用的配置。
- skill 目录名即 skill ID，改名会让路由失效。
