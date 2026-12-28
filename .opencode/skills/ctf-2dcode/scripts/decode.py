#!/usr/bin/env python3
"""L6：离线解码，带 8 方向 + 反色变体。

用法：
  decode.py IMAGE [--engine all|zxing|pyzbar|cv2] [--variants]
             [--save-variants DIR]

说明：zxing-cpp 覆盖 QR/MicroQR/rMQR/DataMatrix/Aztec/PDF417/MaxiCode；
      不含 Han Xin。Han Xin 走 Online 或自实现（见 decode-offline.md）。
"""
import argparse
import itertools
import os
import sys

import numpy as np
from PIL import Image, ImageOps


def try_zxing(img):
    try:
        import zxingcpp
    except Exception as e:
        return [("__skip__", f"zxing unavailable: {e}", b"")]
    out = []
    try:
        res = zxingcpp.read_barcodes(img)
    except Exception as e:
        return [("__skip__", f"zxing error: {e}", b"")]
    for r in res:
        out.append((str(r.format), r.text, getattr(r, "bytes", b"")))
    return out


def try_pyzbar(img):
    try:
        from pyzbar.pyzbar import decode as zbdecode
    except Exception as e:
        return [("__skip__", f"pyzbar unavailable: {e}", b"")]
    try:
        res = zbdecode(img)
    except Exception as e:
        return [("__skip__", f"pyzbar error: {e}", b"")]
    return [(r.type, r.data.decode("utf-8", "replace"), r.data) for r in res]


def try_cv2(img):
    try:
        import cv2
    except Exception as e:
        return [("__skip__", f"cv2 unavailable: {e}", b"")]
    try:
        det = cv2.QRCodeDetector()
        data, pts, _ = det.detectAndDecode(np.asarray(img.convert("L").convert("RGB")))
    except Exception as e:
        return [("__skip__", f"cv2 error: {e}", b"")]
    if data:
        return [("QRCode", data, data.encode())]
    return []


ENGINES = {"zxing": try_zxing, "pyzbar": try_pyzbar, "cv2": try_cv2}


def variants(img):
    """8 方向 × 反色。"""
    for inv in (False, True):
        base = ImageOps.invert(img.convert("RGB")) if inv else img.convert("RGB")
        for rot in (0, 90, 180, 270):
            for flip in (False, True):
                v = base.rotate(rot, expand=True)
                if flip:
                    v = ImageOps.mirror(v)
                name = f"rot{rot}" + ("_mirror" if flip else "") + ("_inv" if inv else "")
                yield name, v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--engine", default="all", choices=["all", "zxing", "pyzbar", "cv2"])
    ap.add_argument("--variants", action="store_true", help="8 方向 + 反色都试")
    ap.add_argument("--save-variants", default=None)
    args = ap.parse_args()

    img = Image.open(args.image)
    engines = list(ENGINES.values()) if args.engine == "all" else [ENGINES[args.engine]]

    found = []
    if args.variants:
        for name, v in variants(img):
            for engine in engines:
                for fmt, text, raw in engine(v):
                    if fmt == "__skip__":
                        print(f"[skip] {engine.__name__}: {text}")
                        continue
                    if text:
                        found.append((name, fmt, text, raw, v))
            if found and args.engine == "all":
                # 只保留该变体的第一个成功结果
                break
    else:
        for engine in engines:
            for fmt, text, raw in engine(img):
                if fmt == "__skip__":
                    print(f"[skip] {engine.__name__}: {text}")
                    continue
                found.append(("orig", fmt, text, raw, img))

    if not found:
        print("[FAIL] no barcode decoded")
        print("下一步：")
        print("  1) decode.py IMG --variants        # 8 方向 + 反色")
        print("  2) locate_sample.py IMG --modules N  # 重新采样")
        print("  3) template_diff.py grid.txt --erasure # 找被抹的块")
        print("  4) rs_erasure.py ...                 # RS 纠删")
        return 1

    seen = set()
    for name, fmt, text, raw, v in found:
        key = (fmt, text)
        if key in seen:
            continue
        seen.add(key)
        print(f"[OK] variant={name} format={fmt}")
        print(f"     text={text!r}")
        if isinstance(raw, (bytes, bytearray)) and raw and raw != text.encode():
            print(f"     bytes={bytes(raw)!r}")
        if args.save_variants:
            os.makedirs(args.save_variants, exist_ok=True)
            v.save(os.path.join(args.save_variants, f"decoded_{name}.png"))
    return 0


if __name__ == "__main__":
    sys.exit(main())