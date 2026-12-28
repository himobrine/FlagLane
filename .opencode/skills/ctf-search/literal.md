# 强制字面：操作符与 dork

目标只有一个：**让引擎按字面匹配，不做语义联想**。所有手段都服务于这一点。

## 真正有效的"字面"开关

| 手段 | 用法 | 说明 |
|---|---|---|
| Google verbatim | 结果页 Tools → Verbatim；或 URL 加 `&tbs=li:1` | 关掉同义/近义扩展，最接近"只看字面" |
| Google Web-only | URL 加 `&udm=14` | 去掉 AI Overview 与大部分卡片，只留蓝色链接 |
| Google 不省略相似结果 | URL 加 `&filter=0` | 取消 "some entries very similar … omitted"，否则你看到的不是全集 |
| Google 每页条数 | `&num=100` | 减少翻页，一次看完 |
| DDG 无 JS | `html.duckduckgo.com/html/?q=` | 纯链接、无 AI、可直接 curl |
| DDG lite | `lite.duckduckgo.com/lite/?q=` | 更轻，适合脚本 |
| 精确短语 | `"..."` | 仍是最有效的单招；对中文长句尤其明显 |
| 时间切片 | `before:2024-01-01` / `after:2025-06-01` | 找旧 writeup、避开新污染页 |

## 操作符（都可用，但示例要改）

| 操作符 | 作用 | 正确示例 |
|---|---|---|
| `-word` | 排除词 | `"关键词" -短剧 -抖音 -模组 -小说` |
| `"..."` | 精确短语 | `"少女嗨翻系统"` → 更适合搜 `"嗨翻系统"` 这种独特片段 |
| `site:` | 限定域名 | `site:github.com "题目名"`、`site:ctftime.org "题目名"` |
| `inurl:` | URL 含词 | `inurl:writeup "题目名"` |
| `intitle:` | 标题含词 | `intitle:"index of" "parent directory" 关键词` |
| `filetype:` / `ext:` | 文件类型 | `filetype:pdf "题目名"`；`ext:txt`（Bing 语法） |
| `OR` / `|` | 或 | `"题目名" (writeup OR solution)` |

## 两个必须记住的坑

1. **标点被丢弃。** `flag{abc_def}` 里的 `{ } _` 不参与匹配。搜 `abc` 或 `abcdef`，
   或搜题目给的独特源码片段。不要指望 `"flag{"` 命中任何东西。
2. **排除词别排掉答案。** CTF 里 `-ctftime -writeup` 是自伤：同题的历史 writeup 往往是唯一解法来源。

## 可复用模板

```text
# 找同题解法
"<题目名>" ("flag{" OR writeup OR solution) -site:pinterest.*

# 找源码泄漏
"<独特函数名>" site:github.com
"<独特函数名>" site:grep.app          # 或用 grep.app 网页搜

# 找开放目录
intitle:"index of" "parent directory" "<关键词>"

# 找被删/下线页面
"<独特串>" site:web.archive.org
"<独特串>" after:2026-01-01

# 找中文噪音严重的关键词：先加引号，再逐个减词
"<关键词>" -短剧 -小说 -抖音 -模组 -游戏
```

## 判断"搜不到"是不是搜索的问题

先做一次**对照实验**：拿一个你确知在网上的串（例如站点自己的标题）用同一套 dork 搜。
- 对照也搜不到 → 是引擎/端点问题，去 `engines.md`。
- 对照搜得到、目标搜不到 → 是索引问题（页面没被收录 / 被删 / 需登录），去 `raw.md` 与 `engines.md` 的归档部分。