---
name: ctf-2dcode
description: Recover and decode any matrix/2D barcode in CTF — QR, Micro QR, rMQR, Data Matrix, Aztec, Han Xin (汉信码), MaxiCode, PDF417, DotCode, Grid Matrix, color codes. Use when a challenge hides, scrambles, relabels, damages, or partially erases a 2D barcode; when a scanner says "not found"; or when a writeup claims "brute-force / 2^N luck". Covers module extraction, grid rectification, finder-pattern repair, Reed-Solomon erasure decoding, and offline decoders.
---

# 2D Barcode Recovery (matrix codes)

CTF 里的二维码题只有两类失败：**没把模块矩阵取对**，和**取对了但被改坏/抹掉没修**。
本 skill 把两者拆成 L0–L6 六层，每层都有可证伪的判据。

> **不是编排器。** 本 skill 由 leader 派发的 lane 读取；单次最多打开 2 个 topic 文件。
> 只写 `solves/<题目>/artifacts/` 与 `work/`，不派 subagent，不碰范围外主机。

## 边界（先看清能力，别过度承诺）

- `scripts/rs_erasure.py` 在**码字层**工作。模块 → 码字的排布/去掩码是码制相关的，
  本 skill 没有内置所有码制的完整映射；它给的是可复用的 RS 纠删核心。
- 离线解码覆盖 QR / Micro QR / rMQR / Data Matrix / Aztec / PDF417 / MaxiCode（zxing-cpp）。
  **Han Xin 不在 zxing-cpp 里**：可用开源 `Streetblock/hanxin-decoder`（本地、不再分发）
  做 L3 功能信息 oracle 与 L5 取码字，纠删用本 skill 的 `rs_erasure.py`。
- 模板比对要你先提供同版本模板；本 skill 不内置所有版本的完整功能图形表。
- 自检：`python3 scripts/selftest.py`（RS / 输入契约 / 采样 / erasure / QR 解码）。

## 硬规则（来自一次真实失败复盘）

1. **成功判据只有一个：payload 解码成功。** 图好看、像二维码、与 WP 截图一致，都不算。
2. **先验输入，再谈算法。** `scripts/contract.py` 的断言不过就停，别带着错输入往下跑。
3. **模板优先。** 先用标准生成器建参考模板，再判断“这块白是损坏还是设计”。
4. **离线优先。** 本机能解的绝不上在线工具；在线工具只作交叉验证。
5. **见到“2^N 看运气”先找 RS erasure。** 矩阵码都有纠错码，抹除是确定性问题。
6. **WP 只作交叉验证。** 不把别人的截图/flag 当唯一答案来源。
7. **动态 flag。** 换自己的附件重解；补丁坐标、擦除位置不可跨实例复用。

## 六层模型

| 层 | 目标 | 工具 | 失败表现 |
|---|---|---|---|
| L0 输入契约 | 确认文件/尺寸/位深/极性/总模块数 | `scripts/contract.py` | 拿错输入继续跑 |
| L1 定位 | 找 finder / bullseye / L 形 / start-stop | `scripts/locate_sample.py` | “找不到码” |
| L2 采样归一 | 单应/网格/旋转/镜像/反色/转置 | 同上 | “找到但网格歪” |
| L3 结构校验 | 功能信息/功能图形与模板比对（汉信码必须双副本一致） | `scripts/template_diff.py` | “定位点方向/版本不对” |
| L4 损伤分类 | erasure / error / 换块 / 缺角 | 同上 | “有白块/花屏” |
| L5 纠错解码 | RS 纠删 + 格式/掩码/模式（汉信码 `gf256:0x163`, b=1） | `scripts/rs_erasure.py` | “差一点解不出” |
| L6 验收 | payload + 重新编码 diff | `scripts/decode.py` | “图好看但没解出” |

## 总诊断树

```text
扫不到
├─ 整个图都找不到 → 极性反了？→ 反色；镜像？→ 翻转；静区不够？→ 补 ≥4 模块
├─ 找得到但定位不稳 → 定位图形损坏 → 模板重绘（repair.md）
├─ 定位了但采样错 → 版本/模块数猜错 → 用尺寸表枚举 + 功能图形校验
├─ 结构校验失败 → 四角方向/功能图形 → template_diff 定位到具体 7×7
├─ 有空白/花块 → 找 erasure 矩形 → RS 纠删（不是爆破）
├─ 解出乱码 → 方向/掩码/字符集/ECI → 按码制规范逐项排除
└─ 以上都对仍失败 → 换解码器；再不行模板重绘 + 逐模块 diff
```

## 码制速查

| 码制 | 定位特征 | 尺寸 | ECC | 关键参数 |
|---|---|---|---|---|
| QR | 3 个 7×7 finder + timing | 21+4(v−1)，v=1..40 | RS GF(256), 分块 | 8 掩码 + format info |
| Micro QR | 1 个 finder | 11–17 | RS | M1–M4，4 掩码 |
| rMQR | 2 finder + subfinder | 矩形 | RS | 32 掩码 |
| Data Matrix | 实线 L + 时钟线 | 10–144 | ECC200 RS | 无掩码，块交织 |
| Aztec | 中心 bullseye | compact/full | RS GF(2^w) | mode message |
| Han Xin 汉信码 | **4 个** 7×7 finder | 23–189 | RS | 4 掩码，GB2312 |
| MaxiCode | bullseye + 六边形网格 | 30×33 | RS GF(64) | 6-bit 码字 |
| PDF417 | start/stop 图案 | 多行 | RS GF(929) | 3 个 cluster |
| DotCode | 点阵 | 可变 | RS GF(256) | 点放置规则 |

## Topic 索引（最多同时开 2 个）

- [pipeline.md](pipeline.md) — L0–L6 逐步命令、断言、判据、常见误判
- [symbologies.md](symbologies.md) — 各码制尺寸表、定位图形、ECC/掩码/字符集
- [repair.md](repair.md) — 损伤分类与修复：模板重绘、换块复原、RS 纠删、多假设
- [decode-offline.md](decode-offline.md) — 离线解码器矩阵、移植/自实现路线
- [ctf-notes.md](ctf-notes.md) — CTF 坑：动态 flag、WP 截图、在线工具、平台 API

## 脚本

```bash
# L0：输入契约
python3 scripts/contract.py file.png --expect 36x12 --binary --count 1296

# L1–L2：定位/采样/归一
python3 scripts/locate_sample.py file.png --modules 31 --out work/grid.txt --png work/grid.png

# L3：两个矩阵比对
python3 scripts/template_diff.py work/recovered.txt work/template.txt --report

# L4：找 erasure 矩形（全白/全黑）
python3 scripts/template_diff.py work/grid.txt --erasure --value 0 --min-area 20

# L5：RS 纠删（QR/DM/Aztec/HanXin 通用，参数化）
python3 scripts/rs_erasure.py --field gf256:0x11d --n 26 --k 19 --b 0 \
  --word 0,1,2,... --erase 3,7,11

# L6：离线解码
python3 scripts/decode.py work/fixed.png
```

## 何时转其他 skill

- 只是编码链/隐写入口，没有二维条码 → `ctf-misc/encodings.md`
- 图像取证、位平面、容器格式 → `ctf-forensics`
- 需要记录与验收 → `ctf-solve-teach`、`scripts/check_solve.py`

## 反模式

- 把“拼出图”当解题完成。
- 用 WP 里的缩略图/JPEG 截图当输入（缩放 + 有损会毁掉模块）。
- 硬编码裁边坐标/补丁位，然后声称方案通用。
- 面对 2^N 盲搜，而不去读规范里的纠错码。
- 只用一个在线识别器，失败就放弃。