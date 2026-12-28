# Symbologies — 参数速查

只列恢复/修复会用到的参数：尺寸、定位、纠错、掩码、字符集。
标注“以标准为准”的条目，落地前先查对应 ISO/GB 原文，不要凭记忆写死。

## QR Code（ISO/IEC 18004）

| 项 | 值 |
|---|---|
| 版本 | 1–40 |
| 尺寸 | `21 + 4×(v−1)`，v1=21，v40=177 |
| 定位 | 3 个 7×7 finder：TL / TR / BL；1 模块白色 separator |
| 功能图形 | timing（第 6 行/列）、alignment（版本表）、format info、v≥7 的 version info |
| 纠错 | RS GF(256)，本原多项式 `0x11D`，α=2，b=0；分块交织 |
| 纠错级 | L / M / Q / H（format 位映射：L=01, M=00, Q=11, H=10） |
| 掩码 | 8 种，按 `(i+j) mod 2` 等公式；format info 里 3 bit 选择 |
| 格式信息 | 15 bit BCH(15,5)，异或 `0x5412` |
| 版本信息 | 18 bit BCH(18,6)，仅 v≥7 |
| 模式 | Numeric / Alphanumeric / Byte / Kanji / ECI / FNC1 / Structured Append |
| 常见 CTF 破坏 | 缺一个 finder、整体镜像、反色、version 误判、alignment 被涂 |

## Micro QR

| 项 | 值 |
|---|---|
| 版本 | M1–M4 |
| 尺寸 | 11 / 13 / 15 / 17 |
| 定位 | 仅 TL 一个 7×7 finder |
| 纠错 | M1 仅检错；M2 L；M3 L/M；M4 L/M/Q |
| 掩码 | 4 种 |
| 注意 | M1/M3 无 alignment；M2/M4 右下 1 个 alignment |

## rMQR（ISO/IEC 23941）

| 项 | 值 |
|---|---|
| 形状 | 矩形，高 7–17，宽 27–139 |
| 定位 | 2 个 finder + subfinder（位置以标准为准） |
| 掩码 | 32 种 |
| 纠错 | RS GF(256) |
| 常见 CTF | 被当成普通 QR 采样，导致网格数错 |

## Data Matrix（ISO/IEC 16022, ECC200）

| 项 | 值 |
|---|---|
| 尺寸 | 10×10 … 144×144（见下表常用值） |
| 定位 | 左边实线 + 下边实线（L 形）；上/右为交替时钟线 |
| 纠错 | ECC200，RS GF(256)，本原多项式 `0x12D`，α=2，b=1；大尺寸分块交织 |
| 掩码 | 无 |
| 模式 | ASCII / C40 / Text / X12 / EDIFACT / Base256 |
| 常见 CTF | L 形被裁、时钟线被当数据、块交织顺序错 |

常用尺寸：
`10,12,14,16,18,20,22,24,26,32,36,40,44,48,52,64,72,80,88,96,104,120,132,144`

## Aztec（ISO/IEC 24778）

| 项 | 值 |
|---|---|
| 类型 | Compact 1–4 层（15/19/23/27）；Full 1–32 层（19…151） |
| 定位 | 中心 bullseye（compact 9×9，full 13×13，以标准为准） |
| 纠错 | RS，GF(2^w)，w ∈ {6,8,10,12} 随层数变 |
| 掩码 | 无；用 reference grid |
| 模式 | Upper / Lower / Mixed / Punct / Digit / Byte / ECI |
| 常见 CTF | bullseye 被涂、层数判错、mode message 没读 |

## Han Xin 汉信码（GB/T 21049-2007，2022 修订 / ISO/IEC 20830:2021）

| 项 | 值 |
|---|---|
| 版本 | 1–84 |
| 尺寸 | `21 + 2×v`，v1=23，v5=31，v84=189（全为奇数） |
| 定位 | **4 个** 7×7 finder，四角各一 |
| 四角方向 | `TL=P`、`TR=flipH(P)`、`BL=flipH(P)`、`BR=rot180(P)` |
| 辅助定位 | 每条边中部有 3 模块的辅助定位图形（以标准为准） |
| 功能信息 | 7 个 GF(16) 码字（3 数据 + 4 校验）= 28 bit，加 6 bit 填充 = **34 bit/副本**，共两份 |
| 功能信息位置 | `near=8`、`far=dim−9` 的两圈“L”形（v5：8/22） |
| 纠错 | RS **GF(256)**，本原多项式 `0b101100011 = 0x163`，generator base **b=1** |
| 掩码 | 4 种（0–3） |
| 字符集 | GB 18030 / Unicode / 数字 / 文本 / 字节 / ECI / GS1 / URI |
| 常见 CTF | 四角方向被转、某块被抹白、36×36 画布被误当符号、通道/行列交错 |

**RS 块结构示例（v5 / ECC L2，可直接用于纠删）**：

```text
version=5  dimension=31  blocks=1
total=69  data=49  correction=20
=> 最多纠 10 个未知错误，或 20 个已知位置的 erasure
```

> 31×31 即 v5。实测一题：7×9 白块 = 52 个数据模块 = **13 个码字**，
> 13 ≤ 20，所以可以确定性恢复，不需要 2^63 搜索。
>
> 码字顺序约定：规范把 `c0` 当最高次项；用低次在前的 RS 实现时，先把码字数组反转。

## Grid Matrix（网格矩阵码）

- 标准：GB/T 27766-2011（不要和汉信码 GB/T 21049 混用）。
- 结构与 QR/汉信码相近，按定位图形 + RS 处理。

## MaxiCode（ISO/IEC 16023）

| 项 | 值 |
|---|---|
| 尺寸 | 固定 30×33 模块，六边形点阵 |
| 定位 | 中心 bullseye |
| 纠错 | RS GF(64)，本原多项式 `x^6+x+1`（0x43） |
| 码字 | 6-bit |
| 模式 | 2–6（模式 2/3 含 structured carrier message） |
| 常见 CTF | 按方形网格采样导致全错；需六边形坐标 |

## PDF417（ISO/IEC 15438）

| 项 | 值 |
|---|---|
| 行/列 | 3–90 行，1–30 数据列 |
| 码字 | 每码字 17 模块（4 bar + 4 space） |
| 定位 | 每行 start/stop 图案 |
| 纠错 | RS GF(929)，根从 1 开始（以标准为准） |
| cluster | 0 / 3 / 6，行号 mod 3 选择 |
| 模式 | Text / Byte / Numeric |
| 常见 CTF | 行错位、cluster 用错、stop 图案损坏 |

## DotCode

| 项 | 值 |
|---|---|
| 结构 | 点阵，非连续模块 |
| 纠错 | RS GF(256) |
| 掩码 | 4 种（以标准为准） |
| 常见 CTF | 点中心偏移、按方格采样失败 |

## Color 2D

- **JAB Code / ColorCode / HCCB**：多颜色通道。先把颜色聚类到 `2^k` 个符号，
  再按单色矩阵码流程处理；关键是颜色校准与白平衡，不是纠错。

## 尺寸/模块数反推

已知图像边长 `S`、静区 `q`、模块像素 `m` 时：

```
modules = S/m − 2q
```

也可以对行/列做 run-length，取长度的 GCD 作为 `m`。采样前先确认 `modules` 落在
目标码制的合法集合里（例如 QR 必须 ≡ 1 mod 4 且 ≥21）。