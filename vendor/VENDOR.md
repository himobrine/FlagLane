# 上游来源与改动记录

本目录是第三方知识库的**原样快照**，只作来源与升级基准，不参与运行。
真正被 opencode 加载的是 `.opencode/skills/ctf-{web,pwn,reverse,crypto,forensics,misc}/`。

## 来源

| 项 | 值 |
|---|---|
| 仓库 | https://github.com/ljagiello/ctf-skills |
| 许可 | MIT（见 `ctf-skills-main/LICENSE`） |
| commit | `20d182d9377f0467830f314bb0f843cae4dbf55e` |
| commit 时间 | 2026-11-15T03:04:19Z |
| 获取方式 | `https://gh-proxy.com/https://github.com/ljagiello/ctf-skills/archive/refs/heads/main.tar.gz`（本机直连 github.com:443 超时，故走镜像） |
| 本地产物 | `ctf-skills-main/`（解压结果）、`ctf-skills-main.tar.gz`（原始压缩包）、`head.json`（commit 元数据） |

> **镜像现状（2026-11-22 复测）**：`gh-proxy.com` 对 git 协议返回 `403 Access to proxy
> rules is forbidden on this hostname`，已不可用。当前可用镜像：`ghfast.top`（200，推荐）、
> `ghproxy.net`（200，较慢）。直连 `github.com:443` 仍超时。升级时把下面的 `gh-proxy.com`
> 换成 `ghfast.top` 即可。

## 收录范围

| 目录 | 状态 | 理由 |
|---|---|---|
| `ctf-web` | ✅ 收录 | 对应 subagent `ctf-web` |
| `ctf-pwn` | ✅ 收录 | 对应 `ctf-pwn` |
| `ctf-reverse` | ✅ 收录 | 对应 `ctf-rev`（ID 不同，知识一致） |
| `ctf-crypto` | ✅ 收录 | 对应 `ctf-crypto` |
| `ctf-forensics` | ✅ 收录 | 对应 `ctf-forensics` |
| `ctf-misc` | ✅ 收录 | 对应 `ctf-misc` |
| `ctf-ai-ml` | ❌ 排除 | 无对应 agent |
| `ctf-malware` | ❌ 排除 | 无对应 agent（恶意样本分析归入 forensics 流程） |
| `ctf-osint` | ❌ 排除 | 无对应 agent |
| `ctf-similar-search` | ❌ 排除 | 依赖 Tavily API key |
| `solve-challenge` | ❌ 排除 | 与自写 `ctf-leader` 抢路由 |
| `ctf-writeup` | ❌ 排除 | 与自写 `ctf-writeup` 的 skill ID 冲突 |

## 落地时的改动（仅此四处，由 `scripts/vendor_sync.py stage` 自动完成）

1. **frontmatter 收窄**：只保留 `name` + `description`，删除上游的
   `license` / `compatibility` / `allowed-tools` / `metadata`。
   原因：opencode 1.x 对 skill frontmatter 只保证识别前两者，其余字段可能被忽略或引发解析差异。
2. **插入契约头**：正文前加 `<!-- ctf-vendor:contract -->` 标记块（时间盒、返回格式、写入边界、读取闸门）。
   原因：把上游的「知识」压回我们的「行为约束」，避免模型陷进 400 KB 文档不出手。
3. **剔除 `payloads/`**：上游把 PayloadsAllTheThings 以软链方式挂在 skill 下，体积大且需联网，本工作区不带。
4. **本地补丁**：`scripts/skill_overlays/<skill>/` 下的 `*.append.md` 追加到同名目标
   （`SKILL.append.md` → `SKILL.md`），其余 `*.md` 直接拷成新 topic；首行
   `<!-- ctf-local:... -->` 标记用于幂等与 `verify` 校验。补丁不属于上游快照，
   重新 `stage --force` 会保留。

正文、代码块、其余 topic 文件内容**未改动**。当前本地补丁：

- `ctf-crypto/rsa-partial-prime-bits.md`：已知 p 高位 + q 低位 → 推 p 低位 → 爆破 g 位 + 小维数
  Coppersmith（NSSCTF 鹤城杯 2021 BabyRSA）；同时在 `ctf-crypto/SKILL.md` 末尾追加索引。

## 升级流程

```bash
# 1. 重新抓取（github 直连不通时用镜像）
curl -sSL -o vendor/ctf-skills-main.tar.gz \
  https://gh-proxy.com/https://github.com/ljagiello/ctf-skills/archive/refs/heads/main.tar.gz
tar -xzf vendor/ctf-skills-main.tar.gz -C vendor

# 2. 重新落地（覆盖，只动 6 个目录）
python3 scripts/vendor_sync.py stage --force
python3 scripts/vendor_sync.py verify

# 3. 复验
opencode agent list
```

升级后若 `verify` 报错，通常是上游改了 frontmatter 结构——改 `scripts/vendor_sync.py` 的
`parse_frontmatter` / `KEEP_FIELDS`，不要手改 `.opencode/skills/` 下的文件，否则下次
`stage --force` 会覆盖。

## 工具链

上游自带安装脚本，比 PRD §4.2 的手写清单更全（支持 `--dry-run` / `--verify` / 分组安装）：

```bash
cd vendor/ctf-skills-main
bash scripts/install_ctf_tools.sh --verify     # 先看缺什么
bash scripts/install_ctf_tools.sh python       # 只装 Python 组
bash scripts/install_ctf_tools.sh all          # 全装（含 pat：PayloadsAllTheThings，约上百 MB）
```

`pat` 组会浅克隆 PayloadsAllTheThings 到 `~/.ctf-tools/`，比赛前有网时再装。

## 本机已装状态（2026-11-22）

- 上游 `--verify`：**78 found / 1 missing**，唯一缺项是可选 `coppersmith`（用 `crypto-attacks` 替代）。
- `~/.ctf-tools/venv`：CPython 3.14 venv，49 个 Python 包（pwntools / angr / qiling / frida / volatility3 / fpylll / z3 …）。
  用 `source scripts/ctf_env.sh` 激活。
- `~/.ctf-tools/crypto-attacks`：`ghfast.top` 镜像 clone；补了 `requirements.txt`（上游只有 README 说明）。
- `~/.ctf-tools/PayloadsAllTheThings`：同上；并在 `ctf-web/payloads/` 建了软链供上游脚本识别。
- pip 镜像写在 `~/.ctf-tools/venv/pip.conf`（清华，直连 pypi 约 40 kB/s）。
- 需要 cmake / libjpeg-dev 等编译依赖：unicorn 与 pillow 在 py3.14 下没有预编译轮子。
- `ropper` 的依赖 `filebytes` 用了 `ast.Str`（py3.12+ 已删除），本机装的是打过补丁的 sdist。
- `~/.ctf-tools/coppersmith`：`kionactf/coppersmith` 脚本集（424 KB）。
- `angr-management 10.0.7`（含 PySide6）：装在 venv，`angr-management` 命令可用；无显示器时只能当库用。
- `SageMath 10.10`（apt）：`coppersmith` 与 `crypto-attacks` 的 Sage 路径都已实测可 import。
  注意 Kali 打包的 `sage` **没有** `-python` 参数，跑脚本用 `sage -c "..."` 或 `sage <file>`。
- `~/.zshrc` 末尾有 `# >>> ctf-tools >>>` 哨兵块，自动 source `scripts/ctf_env.sh`。
- `py:coppersmith` 仍是 verify 的唯一缺项：上游检查 `import coppersmith`，但没有任何 PyPI 包叫这个名字，
  实际能力由 `~/.ctf-tools/coppersmith` + `crypto-attacks` 提供，属于已知误报。
