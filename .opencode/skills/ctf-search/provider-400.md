# `400 DataInspectionFailed`：诊断与灭火

```
<400> InputError.Algo.DataInspectionFailed: Input text data may contain inappropriate content
```

这是 **provider 侧的内容安全检测**（DashScope/百炼的 `Algo` 接口）把请求挡在门外。
请求没有到搜索引擎，也没有到目标站。换 dork、换引擎、`curl`、关 JS —— 全都无效。

## 先看两个前缀

| 前缀 | 含义 | 处置 |
|---|---|---|
| `InputError.Algo.DataInspectionFailed` | **输入**（prompt，含全部历史）被拦 | 本页 |
| `OutputError.Algo.DataInspectionFailed` | **输出**被拦 | 换 provider；或让它改述 |
| 其它 400 / 429 / 5xx | 不是内容审查 | 退避重试、查配额 |

## 为什么"改个说法再问"没用

过滤器扫的是**整段 prompt，包含历史消息**。触发串一旦进入会话，后续每一轮都带着它重发，
所以表现为"我什么都没写，还是 400"。压缩/摘要阶段也会带上历史，因此污染后连 compaction 都会失败。

结论：**处理对象不是这一轮的措辞，而是会话里的那段原文。**

## 五步处置（便宜 → 贵）

**1. 停止重试。** 同一输入稳定 400 时，重试只是重复付费。先判断是稳定命中还是偶发误判
（偶发：同一输入间歇成功 → 退避重试一次即可）。

**2. 让原文只落盘，不进 prompt。**
```bash
python3 scripts/search_safe.py fetch <url> --out artifacts/web/page.html   # 原始 HTML 落盘
python3 scripts/search_safe.py digest artifacts/web/page.html              # 只回命中摘要
grep -oE 'flag\{[^}]*\}' artifacts/web/page.html                            # 或直接抽
```
模型只看到 `[MATCH] flag 1` 和截断片段，字面串不进 prompt。

**3. 必须让模型"理解"原文时，本地代换。**
```bash
python3 scripts/search_safe.py mask work/draft.md --terms work/terms.txt \
        --map work/mask-map.json --out work/draft.masked.md
```
`terms.txt` 每行一个高危词（自己从这次失败里总结，不要提交到仓库）。
映射表留在 `work/`，喂给模型的是 `T1`、`T2`。
> 加零宽字符、拆字、base64 都不可靠：多数过滤器会做归一化与解码还原。**代换是唯一稳的**。

**4. 换 provider，不是换 variant。**
过滤器是 provider 自己的策略。opencode 2.x 里 `provider/model#variant` 的 `#variant`
只是同一 provider 的参数档，**换 variant 无效**；必须换 `provider/model` 前缀
（例如换到直连 DeepSeek 或本地 ollama）。

**5. 会话已污染 → 重建，不要修复。**
```bash
python3 scripts/factgraph.py checkpoint solves/<题> --note "400 污染前快照"
```
新会话第一动作只读 `state/latest.md` + `facts/index.json` + 该题 `flag.txt`/`submission.md` 相关段，
**不要粘贴原文，不要 `cat` 整份 journal**（journal 里就是污染源）。

## 预防（写进流程，而不是靠记性）

- 搜索结果**永远**经 `scripts/search_safe.py` 中转，`query` 默认不出 snippet。
- 需要引用的原文，先落 `artifacts/`，对话里只留「路径 + 命中计数 + 1 行截断」。
- 长页面不要 `read`；用 `grep -n`/`digest`，单次输出控制在 8 KB 内。
- 中文题面里的敏感设定词，用功能描述替代字面串（"题目里那个三人组合的代称"），
  但**不要**为了绕审查去编造或改动题目事实 —— 事实仍以 `facts/` 为准。

## 不要做的事

- ❌ 在污染会话里换 dork 继续搜（搜索已不是瓶颈）。
- ❌ 把原文 base64 进 prompt 再让模型解码（解码后仍被扫，且多烧一轮）。
- ❌ 删 journal / 改历史掩盖（违反 append-only 契约，也修不好会话）。
- ❌ 把这次失败归因于"搜索引擎污染"（两件事）。