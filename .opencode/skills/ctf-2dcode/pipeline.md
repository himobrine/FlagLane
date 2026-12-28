# Pipeline — L0 到 L6

每一步都写成“输入 → 命令 → 断言 → 判据”。任何一步断言失败，回到上一步，不要跳。

## L0 输入契约

目的：确认拿到的是“可用于矩阵恢复”的图，而不是缩略图、JPEG 截图、带壳容器。

```bash
file target
python3 -c "from PIL import Image; im=Image.open('target'); print(im.format, im.size, im.mode, im.getextrema())"
python3 .opencode/skills/ctf-2dcode/scripts/contract.py target --binary
```

必须记录并断言：

| 项 | 期望 | 不满足时 |
|---|---|---|
| 容器格式 | 原始 PNG/BMP/TIFF；不是 JPEG/WebP | JPEG 有损，重新拿原图或先做去块 |
| 尺寸 | 与题目线索一致（如 36×12） | 缩放过的图不能用 LSB/精确模块 |
| 位深/调色板 | 每通道只有 2 个值，或纯黑白 | 先二值化，再核对模块数 |
| 极性 | 黑=1 还是白=1 明确 | 两种都试，结构校验决定 |
| 总位数 | 宽×高×通道数 = 模块数 | 不等就说明有留白/缩放/裁切 |

> 反例：WP 页面里的“通道图”是 27×9 JPEG，原图 36×12。`R0[i]` 直接
> `ValueError: could not broadcast input array from shape (27,) into shape (36,)`。
> 这不是算法错，是 L0 没做。

## L1 定位

按码制找定位图形：

| 码制 | 定位图形 | 快速判据 |
|---|---|---|
| QR | 3 个 7×7 回字 + timing | 左上/右上/左下 |
| Micro QR | 1 个 7×7 | 左上 |
| rMQR | 2 个 7×7 + subfinder | 左上/右上 |
| Data Matrix | 左实线 + 下时钟线 | L 形 |
| Aztec | 中心 bullseye | 同心环 |
| Han Xin | 4 个 7×7 | **四角都有** |
| MaxiCode | 中心 bullseye | 六边形点阵 |
| PDF417 | start/stop 竖条 | 多行 |

找不到时按顺序排除：反色 → 水平/垂直翻转 → 转置 → 补静区 → 定位图形局部损坏。

## L2 采样归一

1. 估模块尺寸：对行/列做 run-length，取众数/GCD；或已知版本直接 `size/modules`。
2. 单应校正：至少 4 个定位点（或图像四角）→ `cv2.getPerspectiveTransform`。
3. 采样：每模块取中心 3×3 均值，阈值二值化；低质量图用局部 Otsu。
4. 归一参数：`rotate ∈ {0,90,180,270}`、`flip ∈ {none,h,v,both}`、`invert ∈ {0,1}`、
   `transpose ∈ {0,1}`。
5. 用**功能图形**打分选择归一组合，而不是肉眼。

```bash
python3 scripts/locate_sample.py target.png --modules 31 \
  --rotate 0 --invert 0 --out work/grid.txt --png work/grid.png
```

## L3 结构校验

把采样矩阵与标准模板的功能图形比对：

- QR：3 个 finder、timing、alignment、format info。
- Data Matrix：L 实线 + 时钟线。
- Aztec：bullseye + mode message。
- Han Xin：4 个 finder 的方向（TL=P、TR=flipH(P)、BL=flipH(P)、BR=rot180(P)）。
- PDF417：每行 start/stop。

```bash
python3 scripts/template_diff.py work/grid.txt work/template.txt --report
```

判据：功能图形区必须 **0 差异**。有差异 → 先修功能图形，再谈数据。

### 汉信码：四角匹配不够，必须用功能信息

汉信码的四个 finder 在“BL 被翻转”这类损坏下存在**镜像歧义**：角点仍可能高分，
但数据排布是镜像的。唯一可靠判据是**功能信息**：

- 每份 34 bit（7 个 GF(16) 码字：3 数据 + 4 校验），共两份。
- 两份都要能 RS 解码、参数一致，且 `version` 与边长一致（`dimension = 21 + 2*version`）。
- 定位/采样时，对“通道顺序 × 正反 × 转置 × 裁剪 × 8 方向”枚举，
  以“双副本功能信息可解”为筛选条件，而不是角点分数。

```text
v5 / 31×31 的实测：角点法最高 174/196（选了镜像解）；
功能信息双副本法唯一命中 BGR/rev/crop(1,3) → v5, ECC L2, mask 3。
```

> 这条同样适用于 QR：format info 的 BCH 通过，比“三个 finder 看起来对”可靠。

## L4 损伤分类

| 类型 | 检测 | 处理 |
|---|---|---|
| erasure（全白/全黑块） | 找符号内同色最大矩形 | 记坐标 → L5 RS 纠删 |
| error（随机翻转） | 与多假设模板 diff | RS 纠错；超过容量则结合格式信息 |
| 换块（行/列/块重排） | 自相关、块间相似度 | 按码制交织规则重排 |
| 缺角（finder 坏） | 四角模板不匹配 | 模板重绘 |
| 极性/镜像 | 全图反转后结构变好 | L2 归一 |

```bash
python3 scripts/template_diff.py work/grid.txt --erasure --min-area 6
```

## L5 纠错解码

顺序：

1. 读**格式信息**确定版本/纠错级/掩码（QR/Aztec/HanXin）。
2. 去掩码。
3. 按码制把模块映射到码字（跳过功能图形）。
4. RS：先纠删（已知位置），再纠错（未知位置）。
5. 字符集/ECI 解码。

RS 纠删是确定性的：设校验矩阵 `H`，接收字 `r`，擦除位置集合 `E`，
解 `H_E · e_E = H·r`，则 `c = r − e_E`。只要 `|E| ≤ n−k` 且 `H_E` 可逆。

```bash
python3 scripts/rs_erasure.py --field gf256:0x11d --n 26 --k 19 --b 0 \
  --word <n 个十进制/十六进制值> --erase 3,7,11
```

## L6 验收

1. `decode.py` 输出 payload。
2. 若可重新编码，编回去与输入逐模块 diff（允许功能图形/掩码差异）。
3. 二次解码器交叉验证（zxing-cpp / pyzbar / libdmtx / 在线工具）。
4. 记录：码制、版本、ECC 级、掩码、擦除数、payload。

```bash
python3 scripts/decode.py work/fixed.png
python3 scripts/decode.py work/fixed.png --all
```

## 一次完整的参考路径（Han Xin 31×31）

1. L0：`file` 是 PNG，36×12，像素 ∈ {0,255}，36×12×3 = 1296 = 36²。
2. L1：无 finder（因为还没拼）；按题意做通道重排。
3. L2：`out[35-3i]=R[i]`、`[34-3i]=G[i]`、`[33-3i]=B[i]`，得 36×36。
4. L3：裁全白边 → 31×31；四角 finder 中 **BL 方向错**（flipV，标准应为 flipH）。
5. L4：`rows 8..16, cols 24..30` 全白，7×9 = 63 个 erasure。
6. L5：模板重绘 BL；63 个 erasure → RS 纠删（或已知可解补丁）。
7. L6：31×31 放大 + 静区 → 识别 → payload。

> 这条路径里没有任何“2^63 看运气”。盲搜是没做 L4/L5 的症状。