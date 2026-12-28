#!/usr/bin/env python3
"""L0 输入契约：在写任何恢复算法前，先证明输入是对的。

用法：
  contract.py IMAGE [--expect WxH] [--binary] [--count N] [--per-pixel] [--json]

注意：--count 是“模块/位”层面的断言，用于原始打包图（如 36x12x3 = 1296）。
不要对已放大、带静区的渲染图使用；那种图请用 --expect，或先用 locate_sample 采样成网格。

退出码：0 全部通过；1 有断言失败。
"""
import argparse
import json
import sys

import numpy as np
from PIL import Image


def load(path):
    im = Image.open(path)
    return im


def analyze(path, expect=None, binary=False, count=None, per_pixel=False):
    im = load(path)
    info = {
        "path": path,
        "format": im.format,
        "size": list(im.size),
        "mode": im.mode,
        "bands": len(im.getbands()),
        "bands_name": list(im.getbands()),
        "info": {k: str(v) for k, v in (im.info or {}).items()},
        "assertions": [],
    }

    rgb = im.convert("RGB")
    a = np.asarray(rgb)
    info["dtype"] = str(a.dtype)
    info["shape"] = list(a.shape)
    uniq = np.unique(a)
    info["unique_count"] = int(uniq.size)
    info["unique_sample"] = [int(x) for x in uniq[:16]]
    info["min"] = int(a.min())
    info["max"] = int(a.max())

    # per-channel extrema
    info["channel_extrema"] = [list(map(int, rgb.getchannel(c).getextrema()))
                               for c in range(3)]

    def add(name, ok, detail):
        info["assertions"].append({"name": name, "ok": bool(ok), "detail": detail})
        return ok

    if expect:
        w, h = expect
        add("size", (im.size == (w, h)), f"got {im.size}, want {(w, h)}")

    if binary:
        ok = bool(set(int(x) for x in uniq) <= {0, 255})
        add("binary_0_255", ok, f"unique={info['unique_sample']}"
                                 + ("" if ok else " (期望只有 0/255)"))

    if count is not None:
        w, h = im.size
        bands = 1 if per_pixel else len(im.getbands())
        got = w * h * bands
        add("module_count", got == count,
            f"got {got} = {w}x{h}x{bands}, want {count}")

    info["ok"] = all(x["ok"] for x in info["assertions"])
    return info


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--expect", help="WxH，例如 36x12")
    ap.add_argument("--binary", action="store_true", help="断言像素只有 0/255")
    ap.add_argument("--count", type=int, help="断言总模块/位数")
    ap.add_argument("--per-pixel", action="store_true", help="count 按 W×H 而非 W×H×bands")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    expect = None
    if args.expect:
        w, h = args.expect.lower().split("x")
        expect = (int(w), int(h))

    info = analyze(args.image, expect, args.binary, args.count, args.per_pixel)

    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(f"file   : {info['path']}")
        print(f"format : {info['format']}  size={info['size']}  mode={info['mode']}  bands={info['bands']}")
        print(f"values : {info['unique_count']} unique, min={info['min']} max={info['max']}")
        print(f"sample : {info['unique_sample']}")
        for x in info["assertions"]:
            mark = "OK  " if x["ok"] else "FAIL"
            print(f"[{mark}] {x['name']}: {x['detail']}")
        print("RESULT :", "PASS" if info["ok"] else "FAIL")

    return 0 if info["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())