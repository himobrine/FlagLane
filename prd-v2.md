# CTF 快速解题 Skill PRD（v2.1 · 通用版）

| 项目 | 内容 |
|---|---|
| 文档版本 | v2.1（通用可移植版，替代 v1.0） |
| 修订日期 | 2026-11-17 |
| 目标环境 | Linux（Kali / Debian 系），opencode 任意 1.x 或 2.x 版本 |
| 模型后端 | 任意 OpenAI 兼容 provider；DeepSeek 官方 API 或含 DeepSeek 模型的聚合网关 |
| 核心目标 | 比赛墙钟内最短时间出 flag，并以零补写成本产出可交付 WP |
| 非目标 | 零日挖掘；覆盖全部冷门分支；多 provider 自动路由；赛后长文复盘 |
| 设计原则 | **不写死版本号、模型名、工具路径**——一律先在目标机自检，再由矩阵推导配置 |

> 本版与 v1 的根本差别：v1 把具体参数写成事实，任何一条过期就整篇失效。v2.1 把参数拆成「**不变的原则**」+「**如何现场测出来**」，因此可以直接搬到任意一台 Kali 上使用。

---

## 0. 落地三步

> 本仓库已附带可运行骨架：`.opencode/agents/`、`.opencode/skills/`、`scripts/`。
> 进 Kali 后只需 `bash scripts/setup.sh` + `python3 scripts/pick_model.py`，再按 §2 补自检。

1. 跑 §2 自检，产出 `env-report.md`；
2. 用 §3 兼容矩阵判定该写哪套配置语法；
3. 用 §4 装工具链、§6 选模型档位，再按 §5–§9 部署 skill 与 agent。

---

## 1. 问题定义

散用通用 agent 解 CTF 有三个结构性缺陷：

- **时间黑洞**：模型在低信号方向反复尝试，缺乏强制放弃机制。
- **串行瓶颈**：分诊、验证、利用构造全在主会话串行，墙钟压不下去。
- **WP 事后补写**：过程不留痕，flag 出来后靠"回忆"，要么丢细节要么烧 token。

解法不是"换更快的模型"，而是：**用分层管住"谁做什么"，用时间盒管住"何时停"，用文件契约管住"WP 不长腿"**。

---

## 2. 前置自检（每次换机器或升级后必做）

把结果写入 `env-report.md`，后续所有配置以它为准。

| 检查项 | 命令 | 判定用途 |
|---|---|---|
| 运行时版本 | `opencode --version` | 决定配置语法（§3） |
| 是否多套安装 | `which -a opencode`；桌面版另查其内置 CLI 版本 | 会话实际跑的是哪一个 |
| 模型与档位 | `opencode models --verbose` | 读 `variants`，决定快/慢档（§6） |
| 凭据 | `opencode providers list` | 哪些 provider 真的能用 |
| Python | `which -a python python3`；`python3 -V` | 固定解释器，避免 PATH 漂移 |
| 包管理 | `python3 -m pip -V`；是否被 PEP 668 限制 | 决定 venv / pipx |
| 文件系统 | `df -h .`；`df -h /tmp` | 确认工作目录不落在网络盘/挂载盘 |
| 工具存在性 | 见 §4.1 检查清单 | 生成"缺什么、降级成什么" |
| 平台 | `uname -a`；`cat /proc/1/comm` | 裸机 / WSL / 容器 |

**判定规则**

- `opencode --version` 主版本 < 2 → 全篇按 **1.x 语法**；≥ 2 → 按 **2.x 语法**。两者不可混写（§3 铁律）。
- `providers list` 为空、或只有与目标模型无关的凭据 → 先解决接入，再谈 skill。
- `which -a python` 出现多个 → 后续脚本一律写绝对路径或用 venv，禁止裸 `python`。
- 工具缺失不阻塞部署，但必须写进 `env-report.md` 的"降级项"，验收时豁免对应场景。

**`env-report.md` 模板**

```markdown
# 环境自检
- opencode：<版本>（来源：<路径>）
- 配置语法：V1 / V2
- 可用 provider：<列表>
- 主力模型：<provider/model>   快档=#<?>   慢档=#<?>
- Python：<路径> <版本>   虚拟环境：<路径或 none>
- 缺失工具：<列表> → 降级方案：<...>
- 平台：<裸机/WSL/容器>   工作目录：<...>
```

---

## 3. 版本兼容矩阵（本 PRD 的核心）

opencode 1.x 与 2.x 的配置语义**不兼容**：1.x 对未知顶层键是**硬失败**（拒绝启动），对未知 agent frontmatter 字段是**静默吞掉**（不报错但不生效）。后者更危险，必须显式避开。

| 维度 | OpenCode 1.x | OpenCode 2.x |
|---|---|---|
| 顶层配置键 | `provider` / `agent` / `permission` / `plugin` / `small_model` | `providers` / `agents` / `permissions` / `plugins` |
| provider 定义 | `npm` + `options` | `package: "aisdk:<pkg>"` + `settings` |
| 模型变体 | `model` 与 `variant` 两个字段 | `model: "provider/model#variant"` |
| agent 目录 | `.opencode/agent(s)/` | `.opencode/agents/`（旧目录仍兼容） |
| agent frontmatter | `permission`、`prompt`、`disable`、`maxSteps` | `permissions`、`system`、`disabled`、`steps` |
| 权限写法 | 按工具分组：`permission: { bash: {"git *": "allow"}, edit: "deny" }`，后匹配优先 | 有序数组：`permissions: [{action, resource, effect}]` |
| skill 附加路径 | `skills: { paths: [], urls: [] }` | `skills: ["./dir", "https://..."]` |
| skill frontmatter | `name` 必填且需与目录名一致；`description` 必填 | 二者皆非必需；`name` 仅显示名，**ID 由路径决定** |
| 子代理派发 | `task` 工具，默认同步 | `subagent` 工具；2.3.0 起默认后台，之前需显式 `background: true` |
| 嵌套深度 | 默认 1 层 | 默认 1 层（`experimental.subagent_depth`） |

**三条铁律**

1. **不混写**：一份配置或一个 agent 文件里只出现一种语法。
2. **跨版本不共用**：2.x 能就地规范化 1.x 字段，但 1.x 读 2.x 字段会拒绝启动。同一台机器若既有旧 CLI 又有新客户端，**只写 1.x 兼容语法**，否则至少有一个起不来。
3. **升级后重跑 §2**：矩阵只保证语义差异，不保证小版本行为。

---

## 4. 工具链（Kali / Debian 系）

### 4.1 检查清单

```bash
for t in file binwalk exiftool foremost fls icat tshark tesseract convert ffmpeg 7z qpdf \
         gdb strace ltrace patchelf gcc strings objdump readelf nc curl jq \
         checksec ROPgadget ropper zsteg steghide volatility3; do
  printf '%-12s %s\n' "$t" "$(command -v "$t" || echo MISSING)"
done
```

### 4.2 安装（按类目，缺一不阻塞）

| 类目 | 安装 |
|---|---|
| 基础取证 | `sudo apt install -y file binwalk exiftool foremost sleuthkit tshark tesseract-ocr imagemagick ffmpeg p7zip-full qpdf` |
| 二进制/调试 | `sudo apt install -y gdb strace ltrace patchelf gcc g++ make binutils` |
| Python 工具 | `python3 -m venv ~/.ctfvenv && ~/.ctfvenv/bin/pip install -U pip pwntools ropper ROPgadget capstone pyelftools z3-solver pycryptodome volatility3` |
| 隐写 | `sudo gem install zsteg`；`sudo apt install -y steghide` |
| binwalk v3（Rust 版，可选） | `cargo install binwalk`；未装则沿用 apt 的 v2 |

**注意事项**

- Kali/Debian 新版有 PEP 668 限制，`pip install` 到系统环境会被拒 → **一律用 venv 或 pipx**。
- apt 的 `binwalk` 是 v2（Python）；若装 v3（Rust），参数与行为有差异，`env-report.md` 里要记清版本。
- 缺失工具的降级路径：`exiftool` 缺 → `python3 -c` 直接读 EXIF；`tshark` 缺 → `scapy`；`fls/icat` 缺 → `testdisk`/`photorec`；`volatility3` 缺 → `strings + grep` 只做粗筛。
- 容器 / WSL 下注意 I/O：**工作目录放本机文件系统**，不要放 `/mnt/*` 或网络盘，否则 binwalk/strings 会慢一个数量级。

### 4.3 优先用上游的分组安装器

本仓库 vendor 了 `ljagiello/ctf-skills`（MIT），它自带的安装器比 §4.2 的手写清单更全，且支持分组与自检：

```bash
cd vendor/ctf-skills-main
bash scripts/install_ctf_tools.sh --verify   # 只报告缺什么
bash scripts/install_ctf_tools.sh python     # 按组安装：python / apt / pat / gems / go / manual
bash scripts/install_ctf_tools.sh all        # 全量（pat 会把 PayloadsAllTheThings 浅克隆到 ~/.ctf-tools/）
```

§4.2 的表格保留为**无网络时的降级方案**；有网时以 installer 的输出为准，并把 `--verify` 的缺失项写进 `env-report.md`。

---

## 5. 架构：行为层 / 执行层 / 记录层

| 层 | 职责 | 组件 | 硬约束 |
|---|---|---|---|
| 行为层 | 决定做什么、何时停 | primary agent（如 `ctf-leader`）+ `ctf-speedrun` + `ctf-orchestrator` skill | 时间盒；单一专业 skill 路由；证据驱动分类 |
| 执行层 | 决定每步多快、怎么并行 | `.opencode/agents/*.md`（subagent）+ `execute` / shell 后台进程 | lane ≤ 4；子代理一律快档；结果摘要化 |
| 记录层 | 决定 WP 何时、由谁、写到哪 | `ctf-solve-teach`（journal）+ `ctf-writeup`（submission） | 每步四字段；flag 后 2 轮内出稿；文件归属唯一 |

**单一写入者原则**：只有主 agent 可以写 `journal.md`、`flag.txt`、`submission.md`；子代理只写 `artifacts/` 与 `work/`。这条规则消除"子代理不写 WP"与"leader 负责写 WP"的冲突。

**方案取舍**（三选一，推荐 B）

| 方案 | 做法 | 工作量 | 适用 |
|---|---|---|---|
| A 最小改动 | 只改事实错误，不建 agent 层 | 0.5 天 | 想先跑起来 |
| **B 骨架复用** | 用成熟仓库的 agent 层做骨架，叠加行为层与记录层 | 1–1.5 天 | 推荐 |
| C 全自研 | 从零写 agent + skill | 3 天+ | 强定制需求 |

---

## 6. 模型策略：抽象成「快档 / 慢档」

**不要写死模型名。** 快慢两档由目标模型的 `variants` 决定：

1. `opencode models --verbose`，找到要用的模型，读 `variants`；
2. 取**最低档**作 `fast`，**最高档**作 `deep`；
3. 若最低档仍不是"关闭思考"（例如只有 `low`），按 §6.2 自定义一个关闭档；
4. 结论写进 `env-report.md` 与 `AGENTS.md`。

### 6.1 档位使用规则

| 角色 | 档位 | 理由 |
|---|---|---|
| 所有子代理 | `fast` | 并行收益来自延迟；改编排不改变思考时长 |
| 主 agent 默认 | `fast` | 分诊、工具调用、脚本生成不需要深度思考 |
| 主 agent 升级 | `deep` | 仅在触发器命中时 |
| 兜底 | 换更强模型 + `deep` | 同模型连续失败 2 次后 |

**升级触发器（满足其一，禁止"感觉难"就升级）**

- 同一假设在 `fast` 下**显式失败 2 次**（失败必须已写入 journal）；
- 证据明确指向多步链式推理：多步 ROP 链、自定义 VM、非线性加密协议。

**升级前置**：先把证据压成结构化摘要（现象 / 已验证 / 已排除 / 待定）。禁止把原始工具输出全文塞进 `deep` 请求。

### 6.2 自定义「关闭思考」档（两版写法）

```jsonc
// OpenCode 2.x
{
  "providers": {
    "<provider>": {
      "models": {
        "<model>": {
          "variants": [
            { "id": "off", "body": { "thinking": { "type": "disabled" } } }
          ]
        }
      }
    }
  },
  "agents": { "ctf-leader": { "model": "<provider>/<model>#off" } }
}
```

```jsonc
// OpenCode 1.x
{
  "provider": {
    "<provider>": {
      "models": {
        "<model>": {
          "variants": { "off": { "thinking": { "type": "disabled" } } }
        }
      }
    }
  },
  "agent": { "ctf-leader": { "model": "<provider>/<model>", "variant": "off" } }
}
```

若 provider 包不认 `thinking` 字段，退化为"只用最低 `reasoningEffort` 档"，不要为此引入第二个 provider。

### 6.3 直连 DeepSeek 官方 API 时的注意点

- 模型 ID 现为 `deepseek-flash` / `deepseek-v4-pro`；历史名 `deepseek-chat` / `deepseek-reasoner` 已停止服务。
- **思考是请求参数**（开关 + `reasoning_effort`），不是独立模型。
- 限流是**账号级并发数**（按模型区分），不是 RPM/TPM；多个 API Key 不叠加额度。因此"压并发"的理由是**成本与注意力**，不是避免 429。
- 网关 / 聚合 provider 的模型名与档位不同，一律以 §2 的 `--verbose` 输出为准。

---

## 7. 并行与「停」的可执行机制

### 7.1 lane 定义（沿用 v1 数值，规则本身成立）

- 工具 lane：`file` / `strings` / `binwalk` / `exiftool` / `checksec` 等批量跑，时间盒 30–60 秒。
- 假设 lane：2–3 条，单 lane 2–3 分钟无新信号即放弃。
- 总 lane ≤ 4（含工具 lane），假设 lane ≤ 3。

### 7.2 并行能力按版本适配

| 运行时 | 并行方式 |
|---|---|
| 1.x（`task` 同步） | 用 `execute` 并发调用，或 shell 后台进程 + 日志文件 |
| 2.0–2.2（`subagent`） | 派发时显式 `background: true`，父会话继续分诊 |
| 2.3+ | 默认后台，父会话收到空闲回报即消费 |

### 7.3 「杀」的三条替代（任何版本都没有中止子代理的 API）

1. **自终止契约**：写进每个 subagent 的 system prompt —— 连续 2 次同向探测无新信息、或自身耗时超 150 秒，立即收尾并返回 `STATUS: PARTIAL|FAILED` + 证据 + 下一步建议。
2. **长任务下沉**：爆破、字典枚举、反复试连一律写成 `scripts/` 下脚本，用 shell 后台跑并落 `artifacts/lane-<n>-<topic>.log`，主会话读日志判断，不占 lane 配额。
3. **合并优先于等待**：任一 lane 出现 flag 片段 / 可利用原语 / 可复现 PoC，立即收敛；其余子代理结果丢弃并记入 journal 的"放弃"条目。

---

## 8. 目录契约（唯一版本）

```text
solves/<题目名>/
├── 00-brief.md      题目情报卡（来源/附件/flag 格式/初始假设/环境自检摘要）
├── journal.md       解题日志，append-only，四字段
├── flag.txt         确认后的 flag，单行，去反引号
├── submission.md    比赛期 WP（固定文件名，1–3 步 + 可复跑脚本）
├── README.md        赛后复盘长文（仅赛后生成，比赛期禁止创建）
├── artifacts/       原始产物：lane 日志、dump、抓包、中间文件
├── work/            临时工作区（可清理）
└── scripts/         可复跑脚本（solve.py / exploit.py / verify.sh）
```

**冲突裁决**：journal 类 skill 若自带 `README.md` 产出，比赛中**禁用**该行为，只保留目录骨架与 journal 模板；submission 类 skill 输出固定为 `submission.md`。验收只认 `submission.md`。

**journal 四字段**（每个有实质动作的步骤）：

```text
现象：
判断：
动作：
结果：
```

---

## 9. 交付物清单

| 交付物 | 说明 | 验收 |
|---|---|---|
| `env-report.md` | §2 自检结果 | 字段齐全 |
| `.opencode/agents/ctf-leader.md` | primary；快档；`steps` 上限（建议 40） | 设为默认 agent 后生效 |
| `.opencode/agents/ctf-{web,pwn,rev,crypto,forensics,misc}.md` | subagent；一律快档 | 能被派发 |
| `.opencode/skills/ctf-speedrun/` | 时间盒与止步条件 | 含时间盒表 |
| `.opencode/skills/ctf-orchestrator/` | 分诊路由，一次只加载一个专业 skill | 写明单一加载 |
| `.opencode/skills/ctf-solve-teach/` | journal 模板 + 建目录脚本（去掉框架硬编码路径） | 脚本可生成 §8 结构 |
| `.opencode/skills/ctf-writeup/` | submission WP 生成 | 输出 `submission.md` |
| `.opencode/skills/ctf-{web,pwn,reverse,crypto,forensics,misc}/` | vendor 知识库（上游 MIT，见 `vendor/VENDOR.md`） | 能被 lane 加载，且不带 `allowed-tools` 等 1.x 不认字段 |
| `scripts/vendor_sync.py` | 落地 + 校验 vendor 知识库 | `stage` 可复跑，`verify` 通过 |
| `opencode.json` | 默认 agent + 变体 + 权限（按 §3 选语法） | 启动无报错 |
| `AGENTS.md` | 档位规则、目录契约、平台注意事项 | 新会话首轮可读 |
| `scripts/check_solve.py` | 校验目录契约、journal 完整性、flag 格式 | 随时可跑 |

**权限片段（按版本二选一）**

```jsonc
// OpenCode 2.x —— 后匹配者胜出，所以宽规则在前、窄规则在后
{
  "permissions": [
    { "action": "skill",    "resource": "*",     "effect": "ask"   },
    { "action": "skill",    "resource": "ctf-*", "effect": "allow" },
    { "action": "subagent", "resource": "ctf-*", "effect": "allow" }
  ]
}
```

```jsonc
// OpenCode 1.x —— 同样后匹配者胜出
{
  "permission": {
    "skill": { "*": "ask", "ctf-*": "allow" },
    "task":  { "ctf-*": "allow" }
  }
}
```

> 说明：skill 默认就会被列给模型，"权限"管的只是 allow/ask/deny 加载，不存在"自动加载开关"。

---

## 10. 指标与验收

| 指标 | 目标 | 测量 |
|---|---|---|
| easy/medium 墙钟 | ≤ 20 分钟（目标 15） | 题目加载 → `flag.txt` 落盘 |
| hard 墙钟 | ≤ 40 分钟（目标 30） | 同上 |
| triage 完成 | ≤ 3 分钟 | 工具 lane 返回证据 + top 2 方向 |
| 假设 lane 存活 | ≤ 3 分钟 | 派发 → 子代理自报 `PARTIAL/FAILED` |
| 慢档占比 | ≤ 20% 的模型请求 | `deep` 请求 ÷ 总请求 |
| WP 产出 | flag 确认后 ≤ 2 轮 | `submission.md` 存在且含可复跑脚本 |
| 并发 | ≤ 4 lane | 主会话实际派发数 |
| journal 完整性 | 100% 实质步骤四字段 | `check_solve.py` 通过 |

**验收场景**

1. 多文件 misc/forensics：工具 lane 60 秒内完成 `file/strings/binwalk/exiftool`，主会话 3 分钟内给出分类 + top 2 方向。
2. medium web：20 分钟内完成，慢档触发 ≤ 1 次。
3. flag 确认后 2 轮内，`solves/<题目名>/` 同时有 `journal.md` 与 `submission.md`，`check_solve.py` 通过。
4. 任一 lane 超 3 分钟未返回时，journal 中必须已有放弃理由（验证"杀"真的生效）。

---

## 11. 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| 版本语义漂移（1.x vs 2.x） | 配置不生效或直接起不来 | §3 矩阵 + 升级后重跑 §2 |
| 同机多套 opencode | 改了配置但会话用的是另一套 | `which -a` + 查内置 CLI 版本 |
| 慢档延迟不可控 | 主会话卡在单次等待 | 双触发器 + 升级前压缩证据 + 子代理不升级 |
| 无中止子代理 API | "无信号即杀"落不了地 | §7.3 三条替代 |
| 子代理嵌套仅 1 层 | lane 内无法再派发 | lane 内只用 `execute`/shell 并行 |
| 工具链缺失 | 取证/pwn 能力打折 | §4 清单 + 降级方案写进 `env-report.md` |
| Python 环境漂移 | 脚本行为随机变化 | 固定解释器 + venv，禁止裸 `python` |
| skill ID 冲突（同名多来源） | 加载结果不可预期 | 同 ID 只保留一个来源，装机后核对 skill 列表 |
| 比赛期误生成 `README.md` | 与 `submission.md` 打架 | 目录契约禁止 + `check_solve.py` 校验 |
| 成本失控 | 长思考 + 多 lane 并发 | `steps` 上限 + 单题预算写入 `00-brief.md` |
| 越界请求 | 环境给了任意 shell/webfetch | 主 agent prompt 写明：目标仅限赛题给定域名/靶机 |

---

## 12. 附录

### A. 来源与许可（按「能否整目录复制」区分）

| 组件 | 来源 | 许可 | 决策 |
|---|---|---|---|
| agent 骨架（leader + 专业 subagent） | `ljagiello/ctf-skills`（opencode 原生，MIT） | 可复制 | **复用并裁剪**（已锁 commit `20d182d`，见 `vendor/VENDOR.md`） |
| 专业方向内容（web/pwn/rev/crypto/forensics/misc） | 同上 | 可复制 | 复用，经 `references` 挂载 |
| submission WP | 同上 `ctf-writeup` | 可复制 | 复用，输出固定 `submission.md` |
| journal 契约与目录骨架 | `Wangxiaolu0716/ctf-solve-teach`（MIT） | 可复制 | 裁剪复用：去框架硬编码路径，禁其产出 `README.md` |
| 时间盒与 lane 规则 | `Clotilde030603/ctf-agent-opencode` | **仓库无 LICENSE 文件**，仅 SKILL.md 自述 MIT | 只借鉴规则、自写文本，不整目录复制 |
| 编排哲学参考 | `Cristallin2006/DSH-CTF-Mode`（MIT） | 参考 | 只借鉴，不安装 |

**安装后必做**：核对每个 skill ID 只解析到一个路径；同名 `ctf-writeup` 只保留一个来源。

### B. 已核实事实（核查日期 2026-11-17）

| 结论 | 来源 |
|---|---|
| `deepseek-chat`/`deepseek-reasoner` 已停用；现为 `deepseek-flash`/`deepseek-v4-pro`；思考为请求参数 | https://api-docs.deepseek.com/updates/ |
| DeepSeek 限流为账号级并发（按模型），无公开 RPM/TPM 表，多 Key 不叠加 | https://api-docs.deepseek.com/quick_start/rate_limit |
| 2.x 子代理默认后台、嵌套 1 层、无 `task`/`task-parallel`；2.3.0 起改为默认后台 | https://opencode.ai/docs/tools/ ，GitHub Releases |
| agent frontmatter：`description`/`mode`/`model: provider/model#variant`/`permissions`/`steps` | https://opencode.ai/docs/agents/ |
| 变体通过 `variants[]` 的 `settings`/`body` 定义 | https://opencode.ai/docs/models/ |
| 2.x skill ID 由路径决定、`name` 仅显示名、权限用 `permissions` 数组 | https://opencode.ai/docs/skills/ |
| 1.x 未知顶层键导致 ConfigInvalidError；未知 agent 字段被静默归入 options | 1.x 内置 `customize-opencode` skill |
| 2.x 兼容 1.x 配置字段并就地规范化 | https://opencode.ai/docs/migrate-v1/ |

### C. 必须在目标机确认的项（无法在文档层面断言）

- 目标 provider 是否接受 `thinking` / `reasoningEffort` 的自定义变体；
- 快档与慢档的真实延迟差（用同一道题的两次尝试对比）；
- 缺失工具的实际降级效果；
- 目标机上 opencode 的实际版本与配置语法（以 §2 输出为准）。
