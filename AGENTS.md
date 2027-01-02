# CTF 工作区 · 给所有 agent 的公共约束

本文件对所有会话生效。冲突时，以本文件为准；具体 skill 里的流程细节优先级低于这里的安全与记录约束。

## 本次运行参数（进 Kali 后先填）

- opencode 版本：`v2.6.7`
- 配置语法：`V2`（见 PRD §3）
- 主力模型：`opencode/deepseek-v4.1-flash-free`
- 快档：`#low`　　慢档：`#max`
- 平台：`裸机（Kali GNU/Linux Rolling 2026.3）`
- 缺失工具：`仅 py:coppersmith 为上游 verify 误报（PyPI 无此包；已装 SageMath 10.10 + ~/.ctf-tools/coppersmith + crypto-attacks 覆盖）；python 工具在 ~/.ctf-tools/venv，~/.zshrc 已自动 source；Sage 脚本用 sage -c / sage <file>（Kali 的 sage 无 -python 参数）`

> 这几行必须由 `python3 scripts/pick_model.py` 的输出填进来，不要凭记忆写。

## 目录契约（唯一版本）

```text
solves/<题目名>/
├── 00-brief.md      情报卡
├── journal.md       四字段日志，append-only（给人看，writeup 用）
├── facts/           typed fact：<type>-<seq>.json + index.json（主 agent 唯一写入）
├── state/           latest.md / checkpoint-*.md / scope.md / decisions.md / revision-*.md / events.jsonl / auto_submit.json（P2）
│                    + scheduling.json / summary.json / lanes.json / gates.json / progress.md / display.json（并行调度，主 agent 写）
│                    + targets.json（全平台靶机/环境记录与销毁配方，主 agent 写）
├── flag.txt         单行 flag
├── submission.md    比赛期 WP（唯一验收文件）
├── README.md        赛后复盘（比赛期禁止创建）
├── artifacts/       原始产物（含 artifacts/triage/report.{md,json}：附件静态体检）
├── work/            临时区（含 work/lane/<lane_id>/：子代理上报 summary/events/progress/steer/push）
└── scripts/         可复跑脚本

solves/_platform/nssctf/               平台级审计：events.jsonl + seen.json + login_session.json + collab.jsonl + submit_mode.json
solves/_platform/<platform>/contest-page-<hash>.json  当前比赛页面题目快照（只存该页题目列表，无 token/cookie）
```

- **写入者唯一**：只有主 agent 写 `journal.md`、`flag.txt`、`submission.md`、`facts/`、`state/`；
  子代理只写 `artifacts/` 和 `work/`（含 `work/lane/<lane_id>/`），事实以 `FACT` 块回传。
  子代理通过 `scripts/lane_report.py` 上报摘要/事件；主 agent 用 `scripts/lane_board.py merge/render`
  合并到 `state/`。WP 草稿由 `ctf-writeup` 子代理写到 `work/submission.draft.md`，主 agent 复核后复制到 `submission.md`。
- **并行闸门（派发前置）**：爬取比赛页题目时立即定 `resource_type`（env/attachment/mixed/unknown；
  `mixed` 调度按 env，不确定按 env 保守处理，但需尽早确认）。派发每个 lane 前必须
  `python3 scripts/ctf_scheduler.py acquire --solve <题> --resource-type env|attachment --lane-id <id>`
  并拿到 `granted=true`；结束/放弃后 `release --token`。环境题槽位 `env_slots` 按题目计（默认 1，人确认后写入配置），
  同题多 lane 共享槽位；**纯附件题走独立配额 `scheduler.attachment_slots`（默认 4）+ CPU/内存负载闸门，
  不占 `max_lanes_total`/`max_hypothesis_lanes`，不等待 env 槽位**，下载完立即并行派发。
  mixed/带附件 env 题在开环境同时先跑 `python3 scripts/attachment_triage.py <题> <附件...>` 静态体检，
  把 `artifacts/triage/report.md` 路径写进 lane mission 的 `--do`。
- **环境靶机生命周期（全平台，含定制平台）**：只有 env 槽位 `acquire` 返回 `granted=true` 后才能启动本题环境，
  禁止提前批量开多个环境。启动动作完成后立即
  `python3 scripts/targets.py add <题> --platform <自由字符串或 unknown> --url <URL> --target-id <平台ID> ...`
  写 `state/targets.json`，记录 `source=agent_started` 与**清理配方**（清理方式 `browser_ui`/`browser_fetch`/`shell`/`manual`、
  页面 URL、销毁按钮文案/接口方法+路径/命令、验证方式）；不写 token/cookie。
  平台识别不是前提：CTF²/NSSCTF/CTFd/XCTF/BUUCTF/custom/本地容器/未知平台走同一流程，
  用 `python3 scripts/targets.py platform-info [--platform <名>]` 取常见入口文案；未知平台在 Firefox MCP 中按页面语义
  发现开启/销毁入口（或观察页面自己的请求），必要时保存清理配方。
  解题完成、放弃、超时、park 都要：停占用该靶机的 lane → 按配方销毁 → 验证（页面回到未开启/列表消失/URL 不可达）→
  `python3 scripts/targets.py mark-destroyed <题> --target <id> --verified` → 才 `ctf_scheduler.py release` 释放 env 令牌。
  销毁接口/按钮不存在或无法确认时标 `mark-status --status manual_cleanup_required` 并在会话明确输出需人工清理的链接/实例，
  不得静默或谎称已销毁；`user_provided`/`existing` 的外部靶机默认不销毁。收尾前 `targets.py pending <题>` 必须为空（无残留时 exit 0）。
  未知平台或新平台成功操作一次后，可把非敏感入口特征沉淀到清理配方供后续复用，但每次仍以当前页面验证为准。
- **默认全自动，人工仅异常兜底**：正常流程不调用人工闸门；只由 `lane_board.py check-drift` 的中偏信号触发
  `ctf_scheduler.py gate open`，人可随时 `gate respond --decision continue|redirect|abort`。超时默认 park
  （停该 lane、释放令牌，不阻塞其他题）；轻推只自动做一次。
- `facts/` 的 `doc` ≤4 KB，长证据放 `refs` 指向 `artifacts/`；`index.json` 只放 title/summary 层。
- 所有中间产物必须落在题目目录内。cwd 里出现 `out.png`、`tmp.zip` 之类即为违规。
- **答案形状闸门**：写 `flag.txt` 前必须核对 `00-brief.md` 的 `flag 格式` 与题目要求；候选不匹配（如题面要 `NSSCTF{...}` 却找到 `flag{...}`）不得写入 `flag.txt` 或宣称解出，只能记为低/中置信候选 fact 并继续排查。

## 知识层（vendor skill）

`.opencode/skills/` 下有两类 skill，用法完全不同：

| 类别 | 目录 | 作用 | 怎么用 |
|---|---|---|---|
| 行为层（自写） | `ctf-speedrun` / `ctf-orchestrator` / `ctf-solve-teach` / `ctf-writeup` | 时间盒、路由、journal、WP | 主 agent 加载 |
| 专题层（自写） | `ctf-2dcode` | 2D 条码：定位/采样/纠删/离线解码（QR、汉信码、Data Matrix、Aztec、PDF417、MaxiCode、DotCode） | lane 加载，**只读** |
| 专题层（自写） | `ctf-search` | 搜索阶段：强制字面/dork、干净端点、原始数据、provider 内容审查 400 | lane 加载，**只读** |
| 知识层（vendor，上游 MIT） | `ctf-web` / `ctf-pwn` / `ctf-reverse` / `ctf-crypto` / `ctf-forensics` / `ctf-misc` | 具体技术索引 + 同目录 topic 文件 | lane 加载，**只读** |

- 知识层是知识库，不是编排器：**不派 subagent、不写 journal、不做分类决策**。
- `ctf-2dcode` / `ctf-search` 是自写专题层，不受 `vendor_sync.py` 覆盖；改它们直接改
  `.opencode/skills/<name>/`，不要放进 `vendor/`。
- 单次最多打开 2 个 topic 文件；先看 `SKILL.md` 索引，不要整目录读。
- skill 与 subagent 同名（`ctf-web` 既是 skill 又是 agent）。措辞必须区分：
  「**加载 skill** ctf-web」= 读知识；「**派发 agent** ctf-web」= 起 lane。
- 上游来源、改动记录、升级流程见 `vendor/VENDOR.md`；不要手改 `.opencode/skills/ctf-*/`，
  改 `scripts/vendor_sync.py` 后重跑 `stage --force`。

## 检索协议（省上下文）

- 先读 `solves/INDEX.md`（≤1k tokens）。命中题目后，只读该题 `submission.md` 的对应小节；
  不要整目录 `cat solves/*/*.md`。
- `artifacts/` 一律 `grep / head / file`，**禁止整读**：`dis.txt` 760 KB、`libc*.so` 2 MB×3，
  整读一次就是 20 万 token 级别，直接爆窗。
- **`load skill` 之后禁止再 `read` 同一 `SKILL.md`**：正文已注入，重复读一次实测 **+12.9k token**
  （128k 窗口的 10%）。要细节就直接读同目录 topic。
- 单次工具输出 >8 KB 时先 `head -n N`／`grep`／重定向到 `work/` 再分段读；
  一次 43 KB 输出实测 **+13k token**，等于白烧一个 skill。
- 只允许在 **triage 阶段（≤2 分钟、≤3 条命令）** 先做实验再 `load skill`：加载一个专业 skill
  实测常驻 **+5～13k token**（`ctf-crypto` 12.9k，`ctf-pwn` 6.2k）。一旦需要第二条假设、
  写 exploit/脚本或改代码，必须先 `load skill`，或按派发规则把任务下沉到 lane；
  这条例外不能演变成单人解题。
- **一会话一题**：接新题前先跑
  `python3 scripts/ctx_peak.py --session $OPENCODE_SESSION_ID`。峰值 >60% 或轮次 >60
  → 不要在本会话开新题，新建 `ctf-leader` 会话。实测同会话连做多题到 325k=254% 后，
  web/pwn 都不再 load skill、也不再派 lane，输出退化成通用解题器。
- 自检命令：`python3 scripts/ctx_peak.py --all --detail`（读 opencode 会话库，报每轮真实 prompt 峰值、
  重复读与大输出违规；`--strict` 违规即非零退出，`--selftest` 校验审计规则）。
- 坑库只放坑：flag、地址、附件、解题步骤都不进 `solves/INDEX.md`。
- **搜索阶段原始响应禁止进 prompt**：外部抓取一律走
  `python3 scripts/search_safe.py query|fetch`（正文落 `artifacts/`，对话只留路径 + `digest`
  的命中计数）。整段粘贴搜索结果会触发 provider 输入审查
  （`400 InputError.Algo.DataInspectionFailed`），且检测覆盖历史，会使该会话后续每轮都被拒；
  处置见 skill `ctf-search` 的 `provider-400.md`。

## 上下文预算（128k 本地尤其）

实测：固定首轮 8.6–10.4k；加载一个专业 skill 5–13k；读一个 topic 6.5–8k；一次 43 KB 整读 13k。
128k 下中等题在 45–55%，hard 题会触发压缩。

- **加载口径（唯一版本，与 `ctf-leader` / `ctf-orchestrator` 一致）**：
  - triage 起手先 `load skill ctf-orchestrator`（行为层，约 1k）定类和下一步；
  - **自己解** → 再 load **恰好一个** 专题 skill，按它干活；
  - **派 lane** → 不在自己上下文 load 专题 skill：用
    `grep '^- \[' .opencode/skills/<skill>/SKILL.md`（2.3k，整份是 12.7k）取 topic 行号，
    把「读哪个 topic 的第几行」写进 mission。知识加载下沉到 lane——加载按上下文计费，
    3 个 lane 各加载一次就是 3 份 prefill（本地就是三份等待）。
  - 不允许「不 load 也不派发」直接凭记忆解题。
- **70% 主动 checkpoint**：写 `state/latest.md`，四段：已验证 / 已排除 / 待定 / 下一步
  （与升级前的证据格式同一套，压缩后直接读它）；换 pane / 升级 / park 前先跑
  `python3 scripts/factgraph.py checkpoint solves/<题目名> --note "..."`。
- **85% 收口**：停止探索，交付已有结论或写明放弃理由。不要让自动压缩替你做决定——
  摘要丢的正是偏移、leak 值、试过的 payload。收口阶段仍必须保留逐题 `[题目开始]`/`[题目结束]`、
  关键步骤行与靶机销毁结果，只压缩细节。
- **压缩发生后**：只读 `state/latest.md` + `facts/index.json` + 该题 `flag.txt`/`submission.md`
  相关段，不要重读整份 `journal.md`。
- 监测：`python3 scripts/ctx_peak.py --session <id> --detail`（重复读 / 大输出 / 压缩骤降 / 85% 阈值）。

## 时间盒

| 阶段 | 预算 |
|---|---|
| triage | 3 分钟 |
| 单条假设 lane | 3 分钟 |
| easy / medium 总计 | 20 分钟 |
| hard 总计 | 40 分钟 |

时间盒只定义预算；加 lane、升强模型、弃题按 `ctf-leader` 的决策表执行
（10–20 分钟开第二 lane，20–30 分钟升强档，30–45 分钟 park，30 分钟内第二次路径级回滚直接 park）。
若 triage 得到多个相互独立的方向，不套用“10–20 分钟开第二 lane”，在 t0 直接并行派发（见「方向细则」）。
阈值在 `ctf.config.json`，每次决策往 `state/decisions.md` 追一行 `t+<分钟> action=...`。

## 并行

- 总 lane ≤ 4（含工具 lane），假设 lane ≤ 3。
- **方向细则（多方向并行）**：triage 结束时把候选方向列成清单，每条包含「可证伪假设 + 预期观测 + 成本最低的首探针」。
  若存在 ≥2 个相互独立方向，必须**同轮**为每个方向分别走 `ctf_scheduler.py acquire` →
  `lane_board.py register` → `mission.py` 渲染并派发 subagent（一个方向一个 lane，受总 lane ≤4 /
  假设 lane ≤3 限制），不得等第一个 lane 返回后再开第二个，也不得由 leader 自己串行试方向。
  不同 lane 必须是不同方向，禁止同一假设换个 lane 重复派发；超出并发上限时排队并在 step 行写 `wait_reason`。
  仅当 triage 只有单一方向时才先派一个 lane，后续出现新方向立即补 lane。某 lane 确认 flag 后，
  其余方向按既有规则不再消费结果并收尾资源。
- **方向树（leader 逐层定方向与剪枝）**：根是题目；第 1 步由 leader 定方向集合（可多方向）并行派发，
  每步 lane 返回并 merge 证据后，由 leader 判断下一步是“原方向下分叉出多个子方向 / 另开新方向 / 剪枝”，
  以此类推直到 flag、park 或超时。子节点用 `lane_board.py register --parent <父 lane|root> --direction <名>`
  登记（id 用层级命名如 `<题>-L1-1`），派发前用 `lane_board.py tree` 查看整棵树；`mission.py --parent`
  写入父节点与 step。lane 只能回报 `NEXT_DIRECTIONS` / `SUGGEST_PRUNE` 作为证据建议，是否展开或剪枝
  一律由 leader 决定，剪枝必须显式执行 `lane_board.py prune --lane <id> --reason "<判断依据>" --by leader`
  （级联标记后代 `pruned`、写 `state/decisions.md` 并在 journal 记录）。`check-drift`、gate/timeout
  只告警或做资源级 park，**不得自动剪枝方向**。每层并行仍受 lane 并发上限与 `scheduler.max_direction_depth` 约束。
- **剪枝判定仅归 leader**：依据为连续负证据、前提被其他分支推翻、与已有分支重复、预算耗尽、
  其他分支已确认 flag；不得因单条 `FAILED` 或自动 drift 信号就自行弃分支。
- **比赛页面更新核对（只查当前比赛页）**：进入比赛 / 收到比赛页 URL 时，先用 Firefox MCP 读取该比赛页
  **全部**题目（含该页自身分页），把实时列表写到 `work/contest-page.json` 后执行
  `python3 scripts/contest_page.py sync "<比赛页URL>" --platform <平台> --data-file work/contest-page.json --json`；
  按 `added/changed/removed/unchanged_solved` 决定新建 solve / 重分诊 / 跳过。用户消息提到
  题目更新 / 上新 / 加题 / 改题 / 再次测试 / 重新检查，或重复发送同一比赛页 URL 时，**必须**重新打开
  实时比赛页重新读取全部题目再 sync，不得沿用旧快照、`work/*.json`、`solves/INDEX.md` 或上次会话结论。
  只检查这个比赛页面，不检查平台首页、今日题目、其他合集/比赛或其他页面。diff 为空也要明确输出
  `→ 已检查比赛页面全部 N 题，无更新`，不能去别处找题。
- **禁止主 agent 单人解题**：非单命令题 triage 后（≤2 分钟、≤3 个探测）必须派 `ctf-*` lane 解题；
  主 agent 不跑多步利用 / 爆破 / 脚本探测 / 提取 flag 循环。合集有多道新题或变更题时一题一个 lane，
  同轮并行派发（受调度并发上限约束），不得只做第一题或串行做完一题再下一题。env 令牌必须绑定已
  `lane_board.py register` 的 lane 并渲染 mission 后再派 subagent；禁止 leader 用 hypothesis 令牌自己解题。
- **分类后立即并行启动**：比赛页 diff 后先为新增/变更题逐题输出 `[题目开始]` 并建 solve 目录；
  纯附件题立即下载 + 并行派 lane（不等环境），env 题按槽位串行/受限开启，mixed 题开环境同时
  做附件体检。不要等所有题都分诊/开完环境才启动第一批 lane。
- 子代理一律用**快档**，永不升级。
- 任何版本都**没有中止子代理的 API**。停止 = 不再消费其结果 + 在 journal 记放弃理由。
- 爆破/字典/反复重连不派 agent：写成 scripts/ 下脚本，后台 shell 跑，读日志。
- **多题必须并行**：一题一个 lane，拿到地址/附件后先并行探活再同时派发（不要串行做完一题再下一题）；
  题型→agent：pwn→ctf-pwn，图片/流量/取证→ctf-forensics，zip/misc→ctf-misc，web→ctf-web，crypto→ctf-crypto，rev→ctf-rev。
- **主 AI 复核（子代理写完必检，不直接采信）**：
  1. 复跑子代理的复现脚本，并换 cwd（如 `/tmp`）再跑一次，确认可重复；
  2. 核对 flag 形状闸门（对照 00-brief.md 的格式）；
  3. 查证据链：偏移/哈希/常数是否来自 `artifacts/` 解析而非手抄，脚本有无硬编码 flag 或绕过路径；
  4. 通过后**才**由主 agent 落 `facts/`、`flag.txt`、`submission.md`、`state/latest.md`，跑 `check_solve.py`；
     不通过退回 lane 复核或主 agent 重做，并在 `journal.md` 记四字段块。

## 速度可观测性与上报节律

- **三套时间分开记**：`scripts/time_axis.py` 是唯一口径，`wall_seconds`（墙钟）/ `blocked_seconds`
  （闸门等待 + 排队 + cooldown）/ `effective_seconds = wall - blocked`。
  `state/decisions.md` 的调度行必须同时可读出 `t_wall=+Nm t_exec=+Nm blocked=Ns`，不得把排队或冷却时间算进有效执行。
- **调度埋点**：`ctf_scheduler.py` 落 `queue_enter` / `queue_leave` / `gate_wait_start` / `gate_wait_end` /
  `cooldown_start` / `cooldown_end` / `token_renewed`，并在任务上累计 `queued_seconds` / `blocked_seconds` /
  `exec_seconds`；只追加的 `work/scheduler/history.jsonl` 用于回放，不能只依赖会被覆盖的 `state.json`。
- **子 agent 上报节律**：每 2–3 次工具调用，或距上次上报超过 60 秒，必须运行 `lane_report.py summary`
  与 `event`；出现关键结论立即上报，不等结束一次性返回。`lane_board.py check-drift` 额外检测
  `missing_report` / `silent_lane` / `reread_state`。
- **禁止空转重读**：同一 `state/latest.md` 或 `facts/index.json` 在同一子会话里不要读超过 2 次，
  除非文件已更新或刚写入新 FACT；需要细节走 `progress.md` 或单个 fact doc。
- **leader 决策闭环**：收到子 agent 的 `background-result` 后，先 `lane_board.py merge` + `check-drift`，
  再决定继续/停止/后续派发；不要长时间空等单个子 agent。
- **诊断工具**：`python3 scripts/analyze_session.py --since 2026-12-26` 只读分析 opencode 会话 JSON/DB
  （兼容旧 `session_message.content` 与新 `session_part` 两种工具存储），输出 H1–H5 判定；比赛关键路径上不要跑。

## 模型升级

仅在下列情况之一，主 agent 可从快档升到慢档：

1. 同一假设在快档下显式失败 2 次，且两次失败都已写入 journal；
2. 证据明确指向多步链式推理（多步 ROP、自定义 VM、非线性加密）。

升级前必须把证据压成：`现象 / 已验证 / 已排除 / 待定`。

## 事实图与回滚

- 事实只能经脚本落盘，leader 不做手工 JSON 编辑：
  `scripts/factgraph.py add <solve> --type ... --title ... --summary ... --parent ...`
- 证据推翻 fact 时：`factgraph.py invalidate <solve> <id> --reason ... --evidence ... --reopened ...`
  —— 一次原子完成失效 + 下游 `needs_recheck` + `state/revision-*.md` + 索引重建。
- 下游复核：`factgraph.py recheck <solve> <id> --verdict keep|drop --note ...`。
- 策略级错误：`factgraph.py rollback <solve> --checkpoint state/checkpoint-<ts>.md`，
  恢复 STATE、把 checkpoint 之后的 fact 标 `needs_recheck`、生成 REVISION ORDER。
- 新 lane 的 mission 必须用 `scripts/mission.py` 渲染并逐字粘贴，SCOPE 与 REVISION ORDER
  不允许摘要；子代理启动第一动作是读 `state/latest.md` + `facts/index.json`。
- 检索用 `factgraph.py list <solve> --type vuln --status needs_recheck` 或直接读
  `facts/index.json`（title/summary 层），不要整读 `facts/*.json`。
- 赛后把可迁移经验写到 `memory/<题目名>-solve.md`（≤60 行，不进比赛期验收）；
  F5 家族简报只读 facts，不读 memory。

## 数据与复跑（硬规则）

- **大数/偏移/哈希只从 `artifacts/` 解析，禁止手抄。** `head`/`grep` 的输出可能被截断；
  脚本里一律 `split()`/`read_text()` 取完整值。运行前先过不变量断言：
  `c < n`、`c.bit_length()`、`n % p == 0`、`offset < size` 等，断言失败立即停，不要带着坏参数跑攻击。
- **复跑脚本必须 cwd 无关。** 输入路径由 `scripts/solve.py` 用绝对路径（argv 或
  `SOLVE_ROOT`/`SOLVE_ARTIFACTS` 环境变量）传给下游；禁止写死 `open("artifacts/...")`。
  Sage 的 `__file__` 指向 `/tmp/sage_*/` 临时文件，不能用来定位脚本目录。
- **报错后的固定动作：读 traceback → 用失败时的原命令、原 cwd 复现 → 修根因 → 用同一条命令复跑。**
  禁止原样重跑，也禁止用硬编码/换命令绕过路径问题；绕过不算修复。
- **定稿前至少跑两次**：`cd solves/<题目名> && python3 scripts/solve.py`，以及从另一个
  cwd（如 `/tmp`）用绝对路径执行同一个入口。文档里的 Reproduce 必须是实测过的那条命令。

## 工具与脚本取舍（成本平衡）

- **最低成本优先，不搞“工具原教旨”。** 现成工具能一步给出结果就用工具（如 `7z l -slt`、
  `zipinfo -v`、`unrar l`、`file`、`strings`、`binwalk -e`）；一个 5–10 行短脚本更快时
  就直接写脚本（如 6 位 CRC32 枚举约 0.1 秒，比配置 `hashcat -m 11500` 省事）。
- 不为“必须用工具”调半小时参数，也不重复造复杂工具已有的能力；选用的路径与失败原因
  写入 `journal.md` / WP。
- **先看免费元数据再爆破**：压缩包/文件题先看未加密文件、条目 `Size`/`CRC`/加密标志；
  提示可能指向“小条目明文”而非“压缩包口令”。口令扫描是有界探测：一次 0 命中就停止
  该方向，不在多个 lane 重复手写同一扫描器。
- 爆破/字典/重复重连仍按既有规则落 `scripts/` 后台跑，不派 agent 空转。

## 记录

每个有实质动作的步骤追加一个四字段块：

```text
现象：
判断：
动作：
结果：
```

定稿前跑 `python3 scripts/check_solve.py solves/<题目名> --during-contest --strict-graph --strict-creds`（凭据扫描默认仅告警，加 `--strict-creds` 阻断导出）。
旧题（无 `facts/`、`state/`）不加 `--strict-graph`，只报 WARN。

每道题结束时（flag 确认后立刻）运行用户指令 **`/wrap`**：把本次踩坑压成一行一条写进
`solves/INDEX.md` 的坑库，原文 gzip 归档到 `solves/_archive/`。只归档坑，不归档题目信息。
机械侧唯一写者是 `scripts/index_pitfalls.py`（去重、上限 60、gzip），自检
`python3 scripts/index_pitfalls.py --selftest`。

## 汇报顺序（硬规则）

- **探活前置**：拿到全部地址/附件后第一步先跑探活（TCP connect + 超时，地址一起并行测）。
  任何一条失败**立刻**在工作区里报 `⚠ <host:port> 拒连（<原因>）`，并继续处理其他题；
  不得把拒连信息拖到最后总结里。
- **逐题开始/结束与步骤播报（所有平台统一，阻塞动作不是汇总）**：
  - 每题进入分诊/派发前（`new_solve.py`/探测/派 lane 之前）先单独输出一行 `[题目开始] <题目名>`；
    确认 flag 后在做任何写 flag/提交/销毁/WP 之前先单独输出一行
    `[题目结束] <题目名>（FLAG: <flag>）`；未解出/放弃输出 `[题目结束] <题目名>（未解出：<原因>）`。
    批量题集必须逐题开始/结束，不能事后合并进最后汇总表；漏输出须在下一个工具调用前补输出。
  - 解题过程中的关键进展与下一步方向必须单独输出为
    `[题目名]step<N>：<关键进展>；下一步：<具体方向>`（N 每题从 1 递增；示例：
    `[ciscn2019-es-2]step1：已确认 32 位栈溢出且可泄露 libc；下一步：用 puts 泄露 GOT 地址定位 system`）。
    触发点：分诊确定首方向后、每次 lane 返回并 `lane_board.py merge` 后、新增中/高置信 fact、
    换方向/开第二 lane/升级模型/回滚、以及槽位/负载等待（写 `wait_reason`）、park、超时、放弃。
    `关键进展` 必须是已验证结论，`下一步` 必须是具体攻击/命令/文件/参数，禁止只写“继续分析”“继续尝试”；
    只有 leader 输出该行（子代理通过 `lane_report.py` 上报），必须在下一个工具调用前输出，
    琐碎操作不输出，不重复同一进展；flag 确认时仍先单独输出 `[题目结束]`，再输出该 step 行。
  - 非平凡步骤执行前输出一行 `→ 正在<做什么>`：分诊结论、启动靶机（附 URL/平台）、派发 lane、
    候选 flag/提交结果、销毁靶机及验证、WP/收尾等。`ls/cat/grep`、解析 JSON、重复查状态、
    `check_solve`、`/wrap` 等琐碎操作不播报；子代理细节由 leader 汇总成一行。
  - WP 流程必须可见：派发前单独输出 `→ 正在派发 ctf-writeup 子代理写 WP（<题目名>）` 并真实调用
    `subagent(agent=ctf-writeup)`；草稿复核复制为 `submission.md` 且 `check_solve` 通过后单独输出
    `[WP 完成] <题目名>：submission.md 已生成（check_solve 通过）`；失败/无草稿输出
    `[WP 失败] <题目名>：<原因>`，不得静默继续。leader 不自己写 WP。
- **flag 前置与即时提交**：一旦 flag 确认（主 AI 复核通过），回复**第一行**立即单独写
  `[题目结束] <题目名>（FLAG: <flag>）`，多题逐行 `[题目结束] <题目名>（FLAG: <flag>）`；
  同回合立刻执行 `scripts/nssctf.py submit-flag` → Firefox MCP 提交一次 →
  `submit-result`（`manual` 模式或失败则立刻输出人工提交卡片），**不得等 WP/check_solve/wrap**；
  随后销毁本题 `agent_started` 靶机并验证（`targets.py pending <题>` 为空）再释放 env 令牌；
  之后输出 WP 派发消息并派 `ctf-writeup` 子代理写 `work/submission.draft.md`，主 agent 复核复制到
  `submission.md`，输出 `[WP 完成]`，最后 `check_solve` → `/wrap`。比赛期抢时间，不要等
  `/wrap` 或 `check_solve` 完才报。
- 未出/被拒连的题在开头单独标一行「未出：<题目>（<原因>）」，不埋在长文里。
- 探活仍失败时，把「需要重开实例 / 提供题名或附件」作为待用户确认项放在当轮回复最前面。

## 人机验证暂停（硬规则）

- **每次遇到人机验证都必须立即停下，由人完成验证后再继续。** 触发包括：图形/短信/邮箱验证码、滑块或点选、
  reCAPTCHA/hCaptcha/Geetest、Cloudflare/WAF “verify you are human”、登录 2FA/设备确认、平台风控或
  “请完成验证后继续”。例外：CTF 题目自身考点就是验证码识别/绕过（challenge-owned，journal 记录注明）。
- **禁止绕过**：不重试、不刷新刷验证、不换 UA/IP/账号、不 OCR/自动打码/使用第三方打码、不清 cookie、
  不重新登录；保留 Firefox MCP 当前页面与会话，不关闭浏览器。
- **子代理协议**：立即停止当前操作，执行
  `lane_report.py event --phase human_verify --message "HUMAN_VERIFY_REQUIRED url=<...> need=<...>"` 和
  `lane_report.py summary --status waiting --last-summary "HUMAN_VERIFY_REQUIRED ..."`，返回
  `STATUS: BLOCKED_HUMAN_VERIFY` 后结束，不再发任何探针。
- **Leader 协议**：merge/check-drift 看到 `HUMAN_VERIFY_REQUIRED` 后不再派该方向探针、不重复原动作。执行
  `ctf_scheduler.py gate open --solve <name> --lane <lane> --trigger human_verify --url "<URL>" --summary "<需完成的验证>"`，
  更新 `state/latest.md`（待定=等待人工验证），并在会话单独输出：
  `[需要人工验证] <题目>/<lane>：请在 Firefox 页面 <URL> 完成 <验证>，完成后回复「已验证」或「继续」。`
  随后结束本轮，不 sleep/轮询、不派替代 lane 绕过。
- **共享会话**：若验证发生在共享浏览器/登录态（如 NSSCTF/CTF² 登录或提交），同时暂停所有依赖该会话的 lane
  （含不再派发新 lane）；独立方向可继续，但不得触碰该会话。
- **恢复**：用户回复验证完成后，leader 先用 Firefox MCP 只读确认页面已通过；仍未通过则继续等待、不自动尝试；
  通过后执行 `ctf_scheduler.py gate respond --solve <name> --lane <lane> --decision continue --trigger human_verify --note "人工验证完成"`，
  更新 latest/journal，恢复同一 lane（续用会话或同 lane id 续派 mission，保持同一浏览器会话）继续后续步骤。
- `human_verify` gate 不计入 `max_per_problem` 配额、不设自动超时 park（可重复出现，必须由人确认后 continue 或人工 abort）；
  `check-drift` 跳过处于人机验证等待的 lane，避免等待期间产生假 drift/轻推。
- **已知不可用站点（黑名单）：禁止使用高德地图。** 高德/Amap/Gaode 全站禁止通过 Firefox MCP、webfetch、curl、
  脚本或 API 访问（`amap.com`、`gaode.com` 及其子域，如 `ditu.amap.com`、`lbs.amap.com`、`m.amap.com`、
  `restapi.amap.com`，含分享页与跳转页）。原因：MCP 浏览器访问会一直过不了其人机验证，不要尝试或反复刷新。
  地图/坐标/地点/OSINT 查询改用 OpenStreetMap（`openstreetmap.org`）、Nominatim/Overpass（遵守限速）或
  题目给定/本地地图数据；若替代源也弹出人机验证，按本节「人机验证暂停」停下来交人，不得绕过。

## 找不到的信息（人处理，无限制）

- **触发**：有界搜索/探测后仍找不到继续解题必需的信息——登录墙/付费墙/内容被删/需要人机验证、
  缺少提示或附件、目标信息不明、搜索无结果等（连续 2 次负结果或 lane 预算耗尽即算）。
  **不要反复换关键词或开重复 lane 空转，及时在会话中通知人处理。**
- **通知模板（必须单独输出，必须含网址）**：
  ```text
  [需要人工提供信息] <题目>/<lane>
  - 需要的信息：<具体缺少什么 / 要确认的问题>
  - 网址：<具体 URL；多条全部列出>
  - 请人处理：人处理不需要任何限制，可用任意浏览器/账号/网络/工具查询、登录或复制内容；
    请把结果（文字/截图/文件路径）发回。
  完成后回复结果或「已补充」。
  ```
  URL 必填：至少给一个具体 URL（题目页/目标页/登录页/搜索 URL/平台页）；没有现成页面时给出可用的搜索 URL。
- **子代理协议**：停止搜索，执行
  `lane_report.py event --phase missing_info --message "INFO_NEEDED: <what> | URL: <url>"` 和
  `lane_report.py summary --status waiting --last-summary "INFO_NEEDED: <what> | URL: <url>"`，
  返回 `STATUS: BLOCKED_MISSING_INFO` 后结束，不再发探针。
- **Leader 协议**：执行 `ctf_scheduler.py gate open --solve <name> --lane <lane> --trigger human_info --url "<URL>" --summary "需要的信息：<what>"`，
  更新 `state/latest.md`（待定=等待人工信息），按上面模板在会话中输出，然后结束本轮，
  不 sleep/轮询、不派重复 lane。共享信息影响多 lane 时，同时暂停/不派依赖同一缺失信息的 lane。
- **人处理无限制**：提示人处理时不得限制其工具、站点、账号或网络（包括 agent 自己禁用的高德地图或
  其他黑名单站点）；agent 自身的禁用/人机验证规则只约束 agent，不适用于人。
- **恢复**：人回复所提供的信息后，leader 把非敏感结果记入 `facts/`/`artifacts/`/`journal.md`
  （凭据/token/cookie 不写日志），执行
  `ctf_scheduler.py gate respond --solve <name> --lane <lane> --decision continue --trigger human_info --note "人工提供：<摘要>"`，
  更新 latest 并恢复同一 lane（或按新信息调整方向）继续；若人表示也找不到，leader 决定 prune/park。
- `human_info` gate 不计入 `max_per_problem` 配额、不设自动超时 park，可重复出现；
  `check-drift` 跳过处于 human_info 等待或 `INFO_NEEDED` waiting 的 lane。

## 安全边界

- 只碰赛题给定的主机、域名、文件。
- 不做超出题目范围的扫描、枚举、爆破。
- 遇到要求攻击第三方资产或真实目标的题目，停下来问用户。
- 浏览器操作统一走 MCP `firefox-browser`（官方 `@playwright/mcp`，Firefox headed 运行在 `DISPLAY=:0`，持久 profile `~/.ctf-tools/firefox-mcp-profile`）；禁止绕过 MCP 直接用 `xdotool`/其他自动化注入浏览器输入。NSSCTF 不使用 rtoken/API 登录：每次操作前先用 Firefox MCP 检查 `https://www.nssctf.cn/` 登录态并执行 `nssctf.py login-check --status logged_in|not_logged_in`；未登录时只输出“未检测到 NSSCTF 登入信息”和手工登录提示，禁止自动填表/提交登录表单/重试（唯一例外：用户明确选择“2. 使用脚本强行提交”后，由人本人在 shell 执行 `nssctf_submit.py`；leader 仍不得执行或读取凭据）。浏览器 cookie 不写入 solve、日志或导出；`state/targets.json`、平台 profile 与清理配方同样只存非敏感 URL/入口文案/接口路径，不存 token/cookie/Authorization。
- NSSCTF 每日题检测与建题：`check/pull` 只消费 Firefox MCP 取回的 `--data-file` JSON；`pull` 默认 dry-run，`--apply` 必须人工确认（`--yes` 或交互 y）；禁止后台定时轮询。
- flag 提交：`scripts/nssctf.py submit-flag` 接收脚本/stdin/`--solve` 提交信息；提交模式由 `solves/_platform/nssctf/submit_mode.json` 控制（`mcp`/`manual`/`off`），**只有用户明确要求时才能执行 `submit-mode set` 更改模式**。`mcp` 模式每题只创建一个任务（不重复创建）；瞬时失败（超时/网络/429/5xx/平台显示等待）走 `submit-fail`：首次 + 最多 5 次重试，本地梯度 `5/10/20/40/60s`（单次上限 60s），平台明确显示等待时间时按平台时间（可超过 60s），等待由 `submit-retry` 到期后执行；`accepted|already_solved|rejected|error|manual_done` 由 `submit-result` 记录。明确 rejected、验证码、未登录、题面错误**不重试**。5 次重试耗尽后 `submit-result`/`submit-fail` 状态为 `human_decision`，必须在会话输出选择卡由人决定：`1. 手工提交` 或 `2. 使用脚本强行提交`；禁止自动发起第 6 次重试。选 2 时 leader 只运行 `submit-decision --choice 2` 输出 `python3 scripts/nssctf_submit.py ... --yes` 命令，**必须由人本人在 shell 执行**，leader 不得执行 `nssctf_submit.py`、不得读取 token/凭据文件、不得把凭据写入日志或 solve。
- 自动提交（P2，默认关闭）：只有 `scripts/auto_submit.py` 的确定性代码可以调用平台提交接口；LLM 只能产出候选 flag fact 与证据链，**不得执行 `auto_submit.py submit` 或接触平台 token**。凭据仅通过外部调度器/人工 shell 的 `CTFD_URL` / `CTFD_TOKEN` 注入；`unattended` 需配置 `mode=unattended`、`AUTO_SUBMIT_UNATTENDED_AUTHORIZED=1` 与 `--authorized-by`。审计只落 `state/events.jsonl`、`state/auto_submit.json`、`submission_result` fact 和 `journal.md`。

## 版本差异提醒

- **1.x**：`permission` / `agent` / `provider`+`options` / `skills.paths`；未知顶层键会导致启动失败。
- **2.x**：`permissions` / `agents` / `providers` / `skills: []`；`model` 用 `provider/model#variant`。
- 同一台机器若同时存在两套 opencode，配置只能写 1.x 兼容语法，否则至少有一个起不来。
