#!/usr/bin/env python3
"""skill 自检：不依赖题目，验证 contract / locate / diff / RS / decode 五条主路径。

用法： python3 selftest.py
退出码：0 全部通过。
"""
import os
import sys
import tempfile

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import contract          # noqa: E402
import locate_sample     # noqa: E402
import template_diff     # noqa: E402
import rs_erasure        # noqa: E402

results = []


def check(name, fn):
    try:
        fn()
        results.append((name, True, ""))
        print(f"[OK  ] {name}")
    except Exception as e:
        results.append((name, False, str(e)))
        print(f"[FAIL] {name}: {e}")


def test_rs():
    rc = rs_erasure.run_selftest()
    if rc != 0:
        raise AssertionError("rs_erasure selftest returned non-zero")


def test_contract():
    a = np.zeros((12, 36, 3), dtype=np.uint8)
    a[::2, ::2] = 255
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "packed.png")
        Image.fromarray(a).save(p)
        info = contract.analyze(p, expect=(36, 12), binary=True, count=1296)
        if not info["ok"]:
            raise AssertionError(info["assertions"])


def test_locate():
    rng = np.random.default_rng(7)
    n = 31
    g = rng.integers(0, 2, (n, n), dtype=np.uint8)
    g[0, :] = g[-1, :] = g[:, 0] = g[:, -1] = 1   # 黑色边框，保证 bbox
    scale, quiet = 10, 4
    img = np.full(((n + 2 * quiet) * scale, (n + 2 * quiet) * scale), 255, np.uint8)
    for y in range(n):
        for x in range(n):
            if g[y, x]:
                y0, x0 = (y + quiet) * scale, (x + quiet) * scale
                img[y0:y0 + scale, x0:x0 + scale] = 0
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "code.png")
        Image.fromarray(img).save(p)
        im = Image.open(p).convert("L")
        fg = np.asarray(im) < 128
        rows, cols, m, box = locate_sample.guess_modules(fg)
        if (rows, cols) != (n, n):
            raise AssertionError(f"auto modules {(rows, cols)} != {(n, n)}")
        s = locate_sample.sample(im, rows, cols, box, False, 128)
        if int((s != g).sum()) != 0:
            raise AssertionError(f"sample diff {int((s != g).sum())}")


def test_erasure():
    rng = np.random.default_rng(11)
    g = rng.integers(0, 2, (31, 31), dtype=np.uint8)
    g[8:17, 24:31] = 0                        # 7x9 白块
    rects = template_diff.max_uniform_rects(g, 0, 6, 8)
    ok = any(y0 <= 8 and y1 >= 16 and x0 <= 24 and x1 >= 30
             for _, y0, y1, x0, x1 in rects)
    if not ok:
        raise AssertionError(f"erasure rect not found: {rects[:3]}")


def test_decode():
    try:
        import segno
        import zxingcpp
    except Exception as e:
        print(f"       (skip decode: {e})")
        return
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "qr.png")
        segno.make("flag{selftest_2dcode}", error="m").save(p, scale=10, border=4)
        res = zxingcpp.read_barcodes(Image.open(p))
        texts = [r.text for r in res]
        if "flag{selftest_2dcode}" not in texts:
            raise AssertionError(f"decoded {texts}")


def main():
    print("== ctf-2dcode selftest ==")
    check("rs_erasure", test_rs)
    check("contract", test_contract)
    check("locate_sample", test_locate)
    check("template_diff.erasure", test_erasure)
    check("decode.zxing", test_decode)

    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} passed")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())