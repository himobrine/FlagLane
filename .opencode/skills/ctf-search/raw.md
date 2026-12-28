# 原始数据：绕过前端渲染

"页面上看不见"有四种原因，对应四种取法，别一律 `curl` 了事。

| 现象 | 原因 | 取法 |
|---|---|---|
| HTML 源码里就有，只是被 CSS 藏了 | `display:none` / `visibility:hidden` / `hidden` 类 | Ctrl+U 或 `curl -s`，直接 grep |
| 源码是空壳，数据后到 | JS 渲染 / XHR 接口 | DevTools → **Network → XHR/Fetch**，看响应 |
| 数据在页面内嵌 JSON 里 | SSR 水合数据 | grep `__NEXT_DATA__` / `__INITIAL_STATE__` / `__APOLLO_STATE__` |
| 结果被删了 | 法律删除 | Wayback / Lumen，见 `engines.md` |

## curl 的正确姿势

```bash
# 先看头：状态、类型、长度、自定义字段（flag 常藏在 X-* 头里）
curl -sSIL -A "Mozilla/5.0 (X11; Linux x86_64) Chrome/124.0" <url>

# 取正文到文件，再本地提取（绝不整段进 prompt）
curl -sSL -A "Mozilla/5.0 ..." --compressed <url> -o artifacts/web/page.html

# 过同意页 / 语言墙
curl -sSL -H 'Cookie: CONSENT=YES+; hl=en' <url>

# 只关心命中行
curl -sSL <url> | grep -inE 'flag\{|key|secret|token|passw|api[_-]?key'
```

要点：
- 不带 UA 常被返回 consent 页、空壳 SPA 或验证码；UA 是必需项。
- `?gbv=1`（Google 基础 HTML 版）已基本失效，别浪费时间。
- 对 Google/Bing/DDG 直接用通用 dork 端点抓，成功率高得多，见 `engines.md`。

## Network 面板（比关 JS 高一个量级）

1. F12 → Network → Fetch/XHR → 刷新页面。
2. 按大小排序，找返回 JSON 的那条。
3. 右键 **Copy as cURL**，粘到终端跑，拿到原始响应。
4. 需要时改参数（`page`、`limit`、`id`）直接遍历 —— 这通常就是"被隐藏"的数据本体。

关 JS（Settings → Debugger → Disable JavaScript）只在**静态站**有用；SPA 关掉后是白屏，
且拿不到"已请求但未渲染"的数据。

## 源码里的高价值位置

```bash
# 1) HTML 注释与隐藏元素
grep -nE '<!--|display:\s*none|visibility:\s*hidden|class="[^"]*hidden' page.html

# 2) 内嵌 JSON 状态
grep -oE '__NEXT_DATA__[^<]*' page.html | head -c 2000
grep -oE '__INITIAL_STATE__[^<]*' page.html | head -c 2000

# 3) JS 与 sourcemap：map 里是原始源码
curl -sSL <base>/static/app.js -o artifacts/web/app.js
curl -sSL <base>/static/app.js.map -o artifacts/web/app.js.map   # 200 就赢了
python3 - <<'PY'
import json,sys
m=json.load(open('artifacts/web/app.js.map'))
print('\n'.join(m.get('sources',[])))           # 原始文件清单
PY

# 4) 站点地图与爬虫协议
curl -sSL <base>/robots.txt
curl -sSL <base>/sitemap.xml
curl -sSL <base>/.well-known/security.txt
```

## 判断"有没有内容"的三个廉价信号

1. **状态码 vs 长度**：404 页面长度固定，200 + 长度异常短 = 空壳。
2. **`ETag` / `Last-Modified`**：有值说明是静态文件而非动态模板。
3. **同一路径换个 `Accept`**：`Accept: application/json` 有时直接返回结构化数据。

## 反模式

- ❌ 把 100 KB 的 HTML 整段读进上下文 → 爆窗 + 触发内容审查。
- ❌ 关掉 JS 就以为看到了"原始结构" → 对 SPA 等于自废。
- ❌ 把 `Some results have been removed` 当成"源码里还有" → 那是法律通告，去 Wayback。