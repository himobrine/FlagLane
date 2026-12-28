# 干净端点与替代索引

主线：**Google verbatim/`udm=14` → DDG html/lite → Mojeek → 独立/小众索引 → 归档**。
每一级都比上一级更"字面"，也更可能没有你要的东西，所以按顺序降级。

## 机器可读端点（脚本可直接吃）

| 引擎 | 端点 | 返回 | 备注 |
|---|---|---|---|
| Bing | `https://www.bing.com/search?q=<q>&format=rss` | RSS/XML | 最稳的免 JS 结果，`search_safe.py query --engine bing` 默认走它 |
| DuckDuckGo | `https://html.duckduckgo.com/html/?q=<q>` | HTML | 纯链接，无 AI 卡 |
| DuckDuckGo | `https://lite.duckduckgo.com/lite/?q=<q>` | HTML | 更轻；结果链接可能是 `//duckduckgo.com/l/?uddg=` 跳转，需解码 `uddg` 参数 |
| Mojeek | `https://www.mojeek.com/search?q=<q>` | HTML | 独立爬虫、自有索引、lexical，不做语义扩展 |
| SearXNG | `<base>/search?q=<q>&format=json` | JSON | 需实例开启 json；公共实例常关，先试一次 |
| Marginalia | `https://search.marginalia.nu/search?query=<q>` | HTML | 小众/旧网页/个人站，字面强 |

## 独立索引与专用搜索

- **Mojeek** — 唯一一家自建索引的主流级独立引擎，字面匹配优先。搜独特字符串首选。
- **Marginalia** — 刻意压低 SEO 农场权重，适合找老 writeup、个人博客。
- **grep.app** — 按字面搜 GitHub 公开代码，免登录、直出代码行。**搜代码比 Google 强一档**。
- **Sourcegraph** — `sourcegraph.com/search?q=` 可搜跨仓库符号；需要精确函数名时用。
- **GitHub code search** — `github.com/search?type=code`，需登录；支持 `path:`、`language:` 限定。
- **Yandex** — 对精确串与俄语/东欧题源命中好，但验证码重，只作补充。

## 被删除 / 下线的内容

| 场景 | 去哪 |
|---|---|
| Google 说 "some results have been removed" | 这是**法律删除通告**（DMCA / 法院令）。页面本身没有隐藏内容，curl 也拿不回来 |
| 查删除记录 | **Lumen Database**：`lumendatabase.org`，按域名/URL 搜 |
| 找已下线页面 | **Wayback Machine**：`web.archive.org/web/2024*/<url>`，或 `web.archive.org/web/*/<url>` |
| 快照 | Google 网页快照 2024 年已下线，不要再指望 `cache:` |
| 整站历史 | `web.archive.org/web/*/example.com/*`；`timetravel.mementoweb.org` 跨归档 |

## 别的入口（常被忽略）

- `site:ctftime.org "<题目名>"` — 同题历史赛事的 writeup 索引。
- `site:github.com "<题目名>" ctf` — 复现仓库。
- 题目附件里的字符串（`strings`、注释、作者名、内部域名）才是最佳搜索词，不是题面描述。
- 中文题源：加 `-短剧 -小说 -模组 -抖音 -游戏` 后仍无结果，就换 Bing/Yandex，不要死磕 Google。

## 反模式

- ❌ 用自然语言长句提问 → 触发语义检索与 AI 摘要。
- ❌ 同时换引擎 + 换 dork + 换端点 → 无法归因，白跑一轮。
- ❌ 把结果页整段复制进对话 → 触发 provider 输入审查（见 `provider-400.md`）。
- ❌ 依赖 `noai.duckduckgo.com` → 该域名不存在。