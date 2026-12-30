# CTF Skill Pack

给 opencode 用的 CTF 解题骨架：一个主 agent 管时间与决策，六个专业子 agent 干活，
四层记录保证 writeup 不用事后补写。

配套设计文档：`prd-v2.md`（环境与版本兼容矩阵）、`prd_prive.txt`（v1.1 正式稿：OpenCode + DeepSeek 适配版）。

## 组成

```text
.opencode/agents/ctf-leader.md      primary，分诊 + 派发 + 记录
.opencode/agents/ctf-{web,pwn,rev,crypto,forensics,misc}.md   subagent
.opencode/agents/ctf-writeup.md      subagent：从 journal/solve.py/facts 生成 WP 草稿到 work/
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
scripts/ctf_scheduler.py            调度器：队列、方向配额、timebox、429 冷却/重试、闸门令牌(acquire/renew/release)、env/负载闸门、例外人工 gate
scripts/sysload.py                  负载采样与滞回闸门（CPU=loadavg1/核数，内存=(Total-Available)/Total）
scripts/lane_report.py              子代理侧上报：work/lane/<id>/ 的 summary.json / events.jsonl / progress.md
scripts/lane_board.py               leader 侧：register / merge / render / check-drift（走偏与循环检测）
scripts/model_probe.py              模型端点 probe、Retry-After 解析、候选池冷却切换
scripts/local_tools.py              本地确定性工具：hash / base64 / hex / regex / fingerprint
scripts/auto_submit.py               P2 可选自动提交：候选校验 / 幂等 / 限次限速 / 审计（默认关闭）
scripts/platforms/ctfd.py           CTFd submit_flag 适配器（凭据只读环境变量）
scripts/platforms/env.py            全平台靶机/环境适配提示（未知/定制平台回落 generic，不设白名单）
scripts/targets.py                  全平台靶机生命周期记录：state/targets.json（启动/清理配方/销毁验证）
scripts/contest_page.py             当前比赛页面题目快照/更新对比（新增/变更/移除/资源分类，不查其他页面）
scripts/attachment_triage.py        附件静态体检（sha256/file/strings/归档/exiftool/binwalk，不执行附件）
scripts/nssctf.py                   NSSCTF 登录/每日题检测/提交重试状态机（梯度退避/平台等待/人工选择卡）
scripts/nssctf_submit.py            人工脚本强提（rtoken/登录回退；仅由人 shell 执行，leader 不执行）
scripts/retry_policy.py             瞬时失败等待策略：5/10/20/40/60s，平台明确等待优先
scripts/login_flow.py               登录协作 FSM：IDLE/AGENT_LOGIN/AWAITING_HUMAN/… + collab.jsonl
ctf.config.json                     时间盒、强模型用途、STATE 行数、fact 上限、scheduler/model_probe/auto_submit 默认值
tests/test_factgraph.py             回滚 / mission / STATE / CLI / 工具脚本的回归测试
tests/test_scheduler_events.py      凭据扫描 / 事件流 / probe / scheduler / 本地工具测试
tests/test_parallel_config.py       并行配置默认值与校验
tests/test_gate_tokens.py           闸门令牌 / env 槽位 / 负载闸门 / TTL / 限流
tests/test_lane_report.py           子代理上报与路径安全
tests/test_human_gate.py            走偏检测 / 例外人工闸门 / 状态行
tests/test_state_recovery.py        调度状态恢复与 v1 迁移
tests/test_e2e_parallel.py          并行流程端到端（含 happy path 零闸门）
tests/test_targets.py               全平台靶机记录 / 清理配方 / 销毁校验 / env release 闸门
tests/test_contest_page.py          比赛页面题目快照 / 更新 diff / 资源分类 / 仅当前比赛页范围
tests/test_attachment_triage.py     附件静态体检输出与安全边界
tests/test_retry_policy.py          梯度等待 / 60s 上限 / 平台等待解析
tests/test_nssctf_submit.py         人工强提脚本（凭据不泄露 / 干跑 / 登录回退）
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
# 并行闸门：派发前 acquire，结束 release（env 槽位按题目计，默认 1；附件题走独立 attachment_slots + 负载闸门）
python3 scripts/ctf_scheduler.py acquire --solve 题目名 --resource-type env --lane-id 题目名-L1
python3 scripts/ctf_scheduler.py acquire --solve 题目名 --resource-type attachment --lane-id 题目名-L1
python3 scripts/ctf_scheduler.py renew   --token tok-0001
python3 scripts/ctf_scheduler.py release --token tok-0001 --reason done

# 当前比赛页面题目核对：先读该页全部题目，用户提示更新时重新读取同一页并比 diff
python3 scripts/contest_page.py sync "<比赛页URL>" --platform custom-ctf \
  --data-file work/contest-page.json --json

# 附件静态体检（含附件/混合题先跑；纯附件题体检后立即并行派 lane，不占 env 槽位）
python3 scripts/attachment_triage.py 题目名 solves/题目名/artifacts/chal.zip
# 报告在 solves/题目名/artifacts/triage/report.{md,json}

# 全平台靶机生命周期（环境题拿到 env 槽位后启动，启动即登记清理配方，完成先销毁再 release）
python3 scripts/targets.py platform-info --platform custom-ctf   # 可选：常见开启/销毁文案提示
python3 scripts/targets.py add 题目名 --platform ctf2 --url https://target \
  --target-id <平台实例ID> --cleanup-kind browser_fetch --cleanup-method DELETE \
  --cleanup-endpoint /api/v1/targets/<id>/ --cleanup-verify list_response
python3 scripts/targets.py pending 题目名            # 无残留时 exit 0；有活跃靶机 exit 1
python3 scripts/targets.py mark-destroyed 题目名 --target <local_id|target_id> --verified
python3 scripts/targets.py list 题目名 --json

# 子代理上报（mission.py 已注入；只写 work/lane/<lane_id>/）
python3 scripts/lane_report.py event --solve 题目名 --lane 题目名-L1 --phase explore \
  --message "probe" --action "curl /?x=1"
python3 scripts/lane_report.py summary --solve 题目名 --lane 题目名-L1 \
  --status running --last-summary "..." --confidence medium

# leader 合并/状态行/走偏检测（默认全自动；中偏才 gate open）
python3 scripts/lane_board.py register --solve 题目名 --lane 题目名-L1 --resource-type env
python3 scripts/lane_board.py merge --solve 题目名
python3 scripts/lane_board.py render --solve 题目名
python3 scripts/lane_board.py check-drift --solve 题目名
python3 scripts/ctf_scheduler.py gate open --solve 题目名 --lane 题目名-L1 --trigger stall --summary "..."
python3 scripts/ctf_scheduler.py gate respond --solve 题目名 --lane 题目名-L1 \
  --decision redirect --note "换方向"
python3 scripts/ctf_scheduler.py gate check-timeouts
python3 scripts/ctf_scheduler.py status --view

# 入队一个 lane；command 可为 opencode run / wrapper，占位符 {task_id} {solve} {direction} {lane} {model}
python3 scripts/ctf_scheduler.py enqueue --solve 题目名 --direction web --lane 1 \
  --command 'opencode run "..."' --timeout-min 3 --resource-type env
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

Firefox MCP 浏览器控制与 NSSCTF 流程（官方 `@playwright/mcp`，默认**不使用 rtoken**；仅人工选择的脚本强提例外）：

- opencode 默认已配置 MCP server `firefox-browser`（见 `.opencode/opencode.json`）：
  - `--browser firefox`，headed 模式运行在 Kali `DISPLAY=:0`，人和代理操作同一个 Firefox 窗口；
  - 持久 profile：`/root/.ctf-tools/firefox-mcp-profile`（cookie/登录态跨 MCP 重启保留）；
  - `--user-data-dir` 持久化、`--no-sandbox`、输出目录 `/tmp/opencode/playwright-mcp`；
  - 启动命令显式 `env -u XDG_RUNTIME_DIR DISPLAY=:0 HOME=/root`，避免 root 下 `XDG_RUNTIME_DIR` 归属冲突。
- Playwright 的 Firefox 浏览器已安装到 `~/.cache/ms-playwright/firefox-1588`（对应 `@playwright/mcp@0.0.88`）。
- 代理使用 MCP 工具：`browser_navigate` / `browser_snapshot` / `browser_click` / `browser_type` / `browser_press_key` / `browser_evaluate` / `browser_take_screenshot` 等。

### NSSCTF 操作流程

```bash
# 1) 先用 Firefox MCP 打开 https://www.nssctf.cn/ 检查登录态：
#    browser_evaluate: () => fetch('/api/user/info/', {credentials:'include'}).then(r=>r.json())
#    有 username/uid -> logged_in；否则 not_logged_in
python3 scripts/nssctf.py login-check --status logged_in      # 已登录，继续
python3 scripts/nssctf.py login-check --status not_logged_in  # 输出人工登录提示，exit 3

# 2) 每日题：用 MCP browser_evaluate 把 /api/problem/daily/<date>/problem/ 结果存 JSON，再交给脚本
python3 scripts/nssctf.py check --data-file daily.json
python3 scripts/nssctf.py pull  --data-file daily.json          # dry-run
python3 scripts/nssctf.py pull  --data-file daily.json --apply --yes   # 人工确认后建题

# 3) 人工随时切换 flag 提交模式（每次命令都重新读取配置，无需重启）
python3 scripts/nssctf.py submit-mode get
python3 scripts/nssctf.py submit-mode set mcp     # 用 MCP 尝试提交一次，失败转人工
python3 scripts/nssctf.py submit-mode set manual  # 直接输出人工提交卡片
python3 scripts/nssctf.py submit-mode set off     # 只记录，不提交

# 4) 脚本/agent 传入提交信息（stdin JSON、--input 文件或 --solve 自动取 flag.txt）
python3 scripts/nssctf.py submit-flag --solve solves/题目名
cat sub.json | python3 scripts/nssctf.py submit-flag
python3 scripts/nssctf.py submit-result --task sub-... --result accepted|already_solved|rejected|manual_done --summary "..."

# 5) 瞬时失败：梯度重试（首次 + 最多 5 次，5/10/20/40/60s，单次上限 60s）
#    平台页面显示等待时间时按平台时间（可超过 60s）；rejected/验证码/未登录不重试
python3 scripts/nssctf.py submit-fail --task sub-... --kind timeout|rate_limit|server_error|network \
  --summary "请等待 37 秒后重试"
python3 scripts/nssctf.py submit-retry --task sub-...   # 等到 next_retry_at 后输出 NEXT_ACTION: mcp_submit_once

# 6) 5 次重试耗尽后由人选择（leader 只输出卡片/命令，不自动重试）
python3 scripts/nssctf.py submit-decision --task sub-... --choice 1   # 手工提交
python3 scripts/nssctf.py submit-decision --task sub-... --choice 2   # 只打印人工执行的 nssctf_submit.py 命令
```

- 未登录时只输出“未检测到 NSSCTF 登入信息 + 手工登录提示”，不做自动填表/登录提交。
- `submit-flag` 会自动从 `state/platform.json` 或 `00-brief.md` 的 `平台题号`/`题目链接` 补全 challenge_id/url；缺少 challenge_id 时拒绝创建残缺任务；已有 `pending_mcp`/`waiting_retry`/`human_decision` 任务会返回原任务并刷新缺失元数据，不重复创建。
- `submit_mode.json` 位于 `solves/_platform/nssctf/`（人可控）；`mcp` 模式每题只创建一个任务 `state/submit_task.json`。瞬时失败用 `submit-fail` 记录（只允许 timeout/rate_limit/server_error/network），等待策略统一由 `scripts/retry_policy.py` 计算：本地退避 5/10/20/40/60s（单次上限 60s），平台给出具体等待时优先且不截断。`submit-retry` 会睡到 `next_retry_at` 才允许再次 MCP 提交；`submit-result --result error` 也会进入同一重试策略。明确 `rejected`、验证码、未登录不重试，直接转人工卡片。
- 5 次重试（共 6 次尝试）仍失败：状态变为 `human_decision`，输出 `[HUMAN_DECISION_REQUIRED]` 选择卡：`1. 手工提交`、`2. 使用脚本强行提交`。选 2 时 `submit-decision --choice 2` 只打印 `python3 scripts/nssctf_submit.py <solve> --pid <id> --yes`；该命令**只能由人本人在 shell 执行**，leader 不执行脚本、不读取 token/凭据文件。
- `nssctf_submit.py` 是人工强提脚本：凭据从 `NSSCTF_RTOKEN` / `~/.ctf-tools/nssctf_rtoken` / `--token-file` 读取，缺失时才回退到 `~/.ctf-tools/nssctf_cred.json` 或环境变量登录；不打印/不写入 solve、日志或事实。
- flag 确认后的固定顺序：会话第一行输出 `[题目结束] <题目名>（FLAG: <flag>）` → 立即提交（`submit-flag` → MCP → 必要时 `submit-fail`/`submit-retry` → 耗尽后人工选择）→ 派 `ctf-writeup` 子代理生成 `work/submission.draft.md` → 主 agent 复核复制到 `submission.md` → `check_solve` → `/wrap`。
- 提交记录写题目 `state/events.jsonl`（`flag_submit_*`）与 `journal.md`；平台审计写 `solves/_platform/nssctf/events.jsonl`；不保存任何 token/cookie。

可选自动提交（P2，默认关闭；LLM 不直接调用）：

```bash
# 仅外部调度器或人工 shell 执行；凭据只放在环境变量，不写进任何文件
export CTFD_URL="https://ctf.example.com" CTFD_TOKEN="ctfd_xxx"
python3 scripts/auto_submit.py evaluate solves/题目名 --challenge-id 42   # 只校验候选，不提交
python3 scripts/auto_submit.py submit   solves/题目名 --challenge-id 42 --mode confirm --yes
python3 scripts/auto_submit.py status   solves/题目名
python3 scripts/auto_submit.py audit    solves/题目名
```

`auto_submit` 默认 `enabled=false` / `mode=confirm`；`dry_run` 只记录不请求，`confirm` 需交互或 `--yes`，
`unattended` 需配置 `mode=unattended` + `AUTO_SUBMIT_UNATTENDED_AUTHORIZED=1` + `--authorized-by`。
候选只接受 active + 高置信度 + `allowed_basis`（`external_ref` 视作 `external`）的 `flag` fact，
且必须通过 `flag.txt`、brief 格式闸门与 `check_solve.py --during-contest --strict-graph --strict-creds`。
审计写 `state/events.jsonl`（`submit_*` 事件）、`state/auto_submit.json`（幂等/次数/限速）、
终态结果写 `submission_result` fact 并在 `journal.md` 追加四字段块。

凭据隔离：`scripts/setup.sh` 生成的 2.x 配置包含 `.env` / `auth.json` / `service.json` / `*.enc.json` 的 read/edit deny 权限；`check_solve.py` 默认对疑似凭据告警，导出闸门加 `--strict-creds` 阻断。

答案形状闸门：`check_solve.py` 解析 `00-brief.md` 的 `flag 格式` 并校验 `flag.txt` 的前缀/括号/分隔符形状；不匹配直接 FAIL（例如题面要 `NSSCTF{...}` 却落盘 `flag{...}`）。格式缺失或 `unknown` 时给出 WARN。

## 兼容性

- agent 文件使用 1.x 兼容 frontmatter（`permission:`），2.x 会自动翻译，一套文件两版通用。
- 配置文件由 `setup.sh` 按版本生成，不要手写跨版本共用的配置。
- skill 目录名即 skill ID，改名会让路由失效。
