---
name: ctf-search
description: Force literal web search when results are polluted by SEO, AI summaries or semantic matching, and keep raw search/fetch output out of the model prompt so provider input filters (400 InputError.Algo.DataInspectionFailed) stop killing the session. Use when a challenge says "go search for it", when dork queries return noise or nothing, when a page hides data behind JavaScript, or when a fetch step returns DataInspectionFailed.
---

# Search under pollution (and without tripping the provider filter)

CTF 的"搜索阶段"其实有三种互不相干的失败，混为一谈就会白跑：

| 症状 | 真实原因 | 走哪条 |
|---|---|---|
| 结果全是短剧 / 模组 / AI 摘要 / 广告 | 语义检索 + SEO 污染 | `literal.md`、`engines.md` |
| 目标页"明明有结果却看不到" | 前端渲染 / 接口返回 / 法律删除 | `raw.md` |
| 贴了搜索结果后模型报 `400 InputError.Algo.DataInspectionFailed` | **provider 的输入内容审查**，与搜索无关 | `provider-400.md` + `scripts/search_safe.py` |

**先分流再动手。** 第三种最贵：一次错误的关键词粘贴，会让该会话后续每一轮请求都被 400 拒掉，
因为过滤器扫的是整段 prompt（含历史），不是这一轮新写的那句话。

> 不是编排器。本 skill 供 lane 读取；单次最多开 2 个 topic 文件。
> 只写 `solves/<题>/artifacts/`、`work/`；不碰题目范围外的主机；不做大规模爬取/枚举。

## 硬规则

1. **原始响应只落盘，不进 prompt。** 一律走 `scripts/search_safe.py`：它只打印标题、URL、命中计数，
   正文留在 `artifacts/`。这是防止 400 的唯一稳定做法。
2. **不要搜 `flag{...}`。** Google/Bing 会把 `{ } _` 当标点丢弃，你实际搜的是 `flag`。
   要搜 flag 内部的独特串（随机 hex、题目名+作者、源码里的独特函数名）。
3. **"结果被移除"≠"藏在源码里"。** `Some results have been removed` 是法律删除通告（DMCA/法院令），
   curl 拿不回来；去 Wayback / Lumen 找，见 `engines.md`。
4. **`noai.duckduckgo.com` 不存在。** 无 JS 端点是 `html.duckduckgo.com/html/` 和
   `lite.duckduckgo.com/lite/`；DDG 的 AI 叫 Duck.ai，在设置里关，不是换域名。
5. **顺序是：verbatim → 换引擎 → 换端点 → 才动第三方工具。** 反过来做就是花时间在抓取上。
6. **一次只改一个变量。** 引擎、dork、端点三者不要同时改，否则结果无法归因。
7. **关 JS 弱于看 Network。** DevTools 里 Disable JavaScript 对 SPA 只会得到白屏；
   真正对应"绕过前端渲染"的是 Network → XHR/Fetch 的原始响应。
8. **禁用高德地图。** 不要用 MCP 浏览器、`search_safe.py fetch`、webfetch/curl 或 API 访问
   高德地图（`amap.com`、`gaode.com` 及 `ditu/lbs/m/restapi` 子域、分享/跳转页）：MCP 浏览器
   访问会一直过不了其人机验证。地图/坐标/地点查询改用 OpenStreetMap（`openstreetmap.org`）、
   Nominatim/Overpass（遵守限速）或题目给定/本地数据；替代源若弹验证，按 AGENTS 的人机验证
   暂停规则停下来交人，不得绕过。

## 索引

- `literal.md` — 操作符与强制字面：verbatim、`udm=14`、`filter=0`、标点坑、可复用 dork 模板
- `engines.md` — 无 AI / 无 JS / 独立索引端点、RSS 与 JSON、Wayback、Lumen、grep.app
- `raw.md` — curl 正确姿势、Network 面板、sourcemap、`__NEXT_DATA__`、robots/sitemap
- `provider-400.md` — `DataInspectionFailed` 诊断表、五步处置、污染会话的恢复流程

## 工具

```bash
python3 scripts/search_safe.py query "unique-string" --engine bing   # RSS；只出标题+URL
python3 scripts/search_safe.py fetch <url> --out artifacts/web/x.html
python3 scripts/search_safe.py digest artifacts/web/x.html           # 只出命中摘要，不出正文
python3 scripts/search_safe.py mask work/draft.md --terms work/terms.txt
python3 scripts/search_safe.py selftest
```

`digest` 默认只报 `flag{ / key / secret / token / passw / admin / TODO / <!--` 的**命中数与截断片段**；
`query` 默认不出摘要（snippet 才是过滤器的重灾区），需要时加 `--snippets`。

## 失败判据

- 15 分钟没有新的**独特征兆串** → 换信息源（writeup / 源码 / 附件本身），不要继续换 dork。
- 同一 URL 两次抓取一致且无命中 → 数据不在该页，去 Network / 接口 / 归档。
- 一旦出现 400 → 立即停手，按 `provider-400.md` 处置；不要在已污染的会话里重试。
- 有界搜索仍找不到必需信息（登录墙/删页/缺提示/连续 2 次负结果）→ 立即停止搜索，按 AGENTS
  「找不到的信息」上报 `INFO_NEEDED: <需要什么> | URL: <具体网址>` 并返回
  `STATUS: BLOCKED_MISSING_INFO`，由 leader 在会话中通知人处理并给出网址；人处理不受任何限制。