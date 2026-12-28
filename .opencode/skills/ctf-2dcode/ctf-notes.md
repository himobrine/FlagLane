# CTF Notes — 二维码题的实战坑

## 1. 先定义“解出”

二维码题最常见的自欺：**拼出图 = 以为解出**。
正确判据只有一个：**payload 解码成功**，且能复跑。

在 `journal.md` 的第一条就写：

```
现象：附件是 <...>
判断：矩阵码题，成功判据 = decode(payload)
动作：先做 L0 输入契约，再定位/采样
结果：<尺寸/位深/极性/预计模块数>
```

## 2. WP / 题解不可全信

- WP 里的图常被平台压缩成 JPEG、缩到 0.75 倍；**不能当输入**。
- WP 里“2^N 看运气”通常意味着作者没做 RS 纠删；不要照抄这个结论。
- WP 的最终 flag 可能只对作者那次有效（动态 flag）。
- WP 给出的脚本可能写死尺寸/坐标；先看它假设了什么。
- 正确用法：**WP 只做交叉验证**，主路径从附件 + 规范走。

## 3. 平台访问（NSSCTF / BUUCTF）

NSSCTF 是 SPA，直接抓页面是空壳：

```bash
# 题解文章：/note/set/<id>  ->  GET /api/notebook/article/<id>/
curl -s 'https://www.nssctf.cn/api/notebook/article/17872/' | jq '.data.title,.data.content'

# 题目附件：通常需要登录；未登录返回 {"code":402}
curl -s 'https://www.nssctf.cn/api/problem/1235/annex/download/'
```

- `/note/set/<id>` 的 `<id>` 来自正文里的 `(@notebook:<id>)`。
- 前端 JS 里的 API base 是 `https://www.nssctf.cn/api`。
- 找不到附件时，可以先用公开题解里的完整数据重建（记录来源），但要在
  `state/scope.md` 里注明“非官方原件”。

## 4. 动态 flag

- `flag{uuid}` 很可能是按用户/按实例生成。
- 若提交失败，先怀疑动态 flag，而不是修复错。
- 换自己的附件重解；补丁坐标、擦除位置、掩码都可能不同。
- 不要把 WP 的 flag 写进 `flag.txt` 当最终答案，除非已验证可提交。

## 5. 在线识别器

| 资源 | 现状 | 备注 |
|---|---|---|
| `efittech.com/hxdec.html` | 已停 | 老 WP 常引用 |
| ToolsBug `toolsbug.github.io/barcode-reader` | 可用 | HanXin 走后端 `/api/decoder/hx` |
| Aspose `products.aspose.app/barcode/recognize/hanxin` | 可用 | 支持 HanXin |
| 中国编码 App | 可用 | 手机端，适合现场 |

- 网页是 SPA 时，先找 API，不要对着 HTML 干瞪眼。
- 上传前确认范围与隐私；只传题目图。
- 在线失败不等于图错，可能是网络/DNS/接口变更。

## 6. 时间盒

| 阶段 | 预算 | 退出条件 |
|---|---|---|
| L0 输入契约 | 2 min | 尺寸/位深/极性/模块数确认 |
| L1–L2 定位采样 | 5 min | 功能图形可辨认 |
| L3 结构校验 | 3 min | 0 差异，或定位到具体损坏区 |
| L4–L5 修复/纠错 | 10 min | payload 或明确“超出纠错容量” |
| L6 验收 | 3 min | 二次解码 + 记录 |

超过预算仍无 payload：写 `state/latest.md`，说明卡在 L?，不要无限换解码器。

## 7. 记录与验收

- 每个实质步骤写四字段（现象/判断/动作/结果）。
- 关键数值进 `facts/`：尺寸、版本、ECC、掩码、擦除坐标、payload。
- 收尾跑：

```bash
python3 scripts/check_solve.py solves/<题目> --during-contest --strict-graph
```

- 不要创建 `README.md`（赛后复盘才写）。

## 8. 常见错题模式

| 模式 | 真正考点 |
|---|---|
| RGB 三通道各一张 1-bit 图 | 通道/行交错 + 功能图形判方向 |
| 图被旋转/镜像/反色 | 功能图形打分选归一 |
| 某块被抹白 | RS 纠删，不是爆破 |
| 四角之一方向不对 | 模板重绘 |
| “缺一块扫不出” | 格式信息 + RS；先算容量 |
| 颜色二维码 | 颜色聚类 + 白平衡 |
| 六边形点阵 | 六边形采样，不是方格 |