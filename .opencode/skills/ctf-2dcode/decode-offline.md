# Decode Offline — 离线解码器矩阵

目标：**本机能解的绝不上在线工具**。在线工具只做交叉验证，且要留证据。

## 1. 能力矩阵

| 工具 | QR | Micro QR | rMQR | Data Matrix | Aztec | Han Xin | PDF417 | MaxiCode | DotCode |
|---|---|---|---|---|---|---|---|---|---|
| zxing-cpp (Python/C++) | ✅ | ✅ | ✅ | ✅ | ✅ | ❌ | ✅ | ✅ | ❌ |
| zbar / pyzbar | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| libdmtx / pylibdmtx | ❌ | ❌ | ❌ | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ |
| OpenCV `cv2.QRCodeDetector` | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| BoofCV | ✅ | ❌ | ❌ | ✅ | ✅ | ❌ | ✅ | ❌ | ❌ |
| ZXing Java | ✅ | ✅ | ❌ | ✅ | ✅ | ❌* | ✅ | ❌ | ❌ |
| ToolsBug（在线） | ✅ | — | — | ✅ | — | ✅ | ✅ | — | — |
| Aspose（在线） | ✅ | — | — | ✅ | ✅ | ✅ | ✅ | — | — |
| 中国编码 App | — | — | — | — | — | ✅ | — | — | — |

\* 不要凭“ZXing”三个字就认为支持 Han Xin；主流版本没有，Han Xin 通常要单独实现或走专用服务。

> 结论：**QR/DataMatrix/Aztec/PDF417/MaxiCode 用 zxing-cpp 离线解决；
> Han Xin 是唯一必须自实现或依赖专用服务的常见码制。**

## 2. 安装与调用

```bash
# 已装：zxing-cpp 3.2.0, opencv-python, PIL, numpy
python3 -c "import zxingcpp; print([x for x in dir(zxingcpp.BarcodeFormat) if 'QR' in x or 'Data' in x or 'Aztec' in x])"

pip install zxing-cpp            # 若缺
pip install pyzbar               # 需要系统 libzbar
apt install libdmtx-utils        # dmtxread / dmtxwrite
```

```python
import zxingcpp
from PIL import Image
res = zxingcpp.read_barcodes(Image.open("code.png"),
                             formats=zxingcpp.BarcodeFormat.All)
for r in res:
    print(r.format, r.text, r.bytes, r.position)
```

## 3. Han Xin 离线路线（按成本排序）

### A. 现成开源解码器（推荐，本地）

- `Streetblock/hanxin-decoder`（JavaScript，Node/browser）：按 GB/T 21049-2022 实现
  `decodeMatrix` / `readPayload`，可离线运行；仓库未标 license，**只本地用、不再分发**。
- 能力：理想栅格、直角旋转、双极性、平移；不做透视/畸变。
- 关键导出：`decodeFunctionInformationFromMatrix`（L3 的 oracle）、
  `applyDataMask`、`readPicketFenceCodewords`、`fromPicketFenceOrder`、`readPayload`。
- 用法：用它做 L3 判据 + L5 取码字；纠删用本 skill 的 `rs_erasure.py`。

### B. 先用现成专用服务（最快，但要留证）

- ToolsBug：`toolsbug.github.io/barcode-reader`，网页把图 POST 到后端 `/api/decoder/hx`。
- Aspose：`products.aspose.app/barcode/recognize/hanxin`。
- 注意：把图上传到第三方前，确认题目允许；不要把题目附件以外的数据发出去。

### C. 自实现最小解码器（可控、可复跑）

按 L1–L5 实现，工作量集中在 RS 与码字排布：

1. **定位**：找 4 个 7×7 finder；用四角求单应。
2. **版本**：模块数 `= 23 + 2×(v−1)`，反推 v；再用格式信息校验。
3. **采样**：31×31（或对应版本）网格，中心 3×3 均值。
4. **格式信息**：读 BCH，确定掩码与纠错级。
5. **去掩码**：4 种，格式信息唯一确定。
6. **码字排布**：跳过 finder/辅助定位/格式区，按标准顺序取位。
7. **RS**：`scripts/rs_erasure.py` 的 GF 层 + 纠删/纠错。
8. **字符集**：GB2312 / UTF-8 / 数字 / 字节，按模式字节解码。

### D. 移植

- 先确认目标库是否真有 HanXin reader（读源码，不看 README）。
- 若移植 ZXing Java，注意其 `HanXinReader` 是否存在、是否覆盖你的版本/掩码。

## 4. 解码失败的排查顺序

1. 换 `--invert`、`--flip`、`--rotate` 再试。
2. 补静区（≥4 模块）后重试。
3. 放大到每模块 ≥8 px 再试。
4. 用 `template_diff.py` 确认功能图形 0 差异。
5. 确认版本/尺寸合法。
6. 换第二个解码器。
7. 仍失败 → 回到 L4 找 erasure/换块，而不是继续换解码器。

## 5. 验收

- `decode.py` 输出 payload，且与 `state`/`journal` 记录一致。
- 若可重新编码：编回去与采样矩阵逐模块 diff，差异只能出现在掩码/功能图形的已知位置。
- 记录：`format/version/ecc/mask/erasures/payload`。
- 二次解码器交叉验证一次即可，不要刷。

## 6. 平台/在线资源的现实问题

- 识别网站会停服（本次遇到的 `efittech.com/hxdec.html` 已停）。
- 网页可能是 SPA，直接 `curl` 拿不到内容；找它的 API（浏览器 DevTools → Network）。
- 上传接口可能有 DNS/网络限制；不要在失败后立刻断定“图不对”，先确认通路。
- 动态 flag：解出来的 payload 可能是每人不同的；以自己附件为准。