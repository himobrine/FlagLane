#!/usr/bin/env python3
"""L1–L2：定位、估模块、网格采样、归一。

用法：
  locate_sample.py IMAGE [--modules N|RxC] [--invert] [--rotate 0|90|180|270]
                   [--flip none|h|v|both] [--transpose]
                   [--out grid.txt] [--png grid.png] [--scale 12] [--quiet 4]

约定：输出矩阵中 1 = 前景（黑），0 = 白。
"""
import argparse
import math
from functools import reduce

import numpy as np
from PIL import Image


def run_lengths(line):
    if len(line) == 0:
        return []
    out, cur, n = [], int(line[0]), 1
    for t in line[1:]:
        t = int(t)
        if t == cur:
            n += 1
        else:
            out.append(n)
            cur, n = t, 1
    out.append(n)
    return out


def estimate_module(binary):
    """多行/多列 run-length 的 GCD。失败返回 None。"""
    h, w = binary.shape
    runs = []
    for y in np.linspace(0, h - 1, min(h, 12)).astype(int):
        runs += run_lengths(binary[y])
    for x in np.linspace(0, w - 1, min(w, 12)).astype(int):
        runs += run_lengths(binary[:, x])
    runs = [r for r in runs if r >= 2]
    if not runs:
        return None
    m = reduce(math.gcd, runs)
    if m < 2:
        vals, cnt = np.unique(runs, return_counts=True)
        m = int(vals[np.argmax(cnt)])
    return m


def bbox(binary):
    ys, xs = np.where(binary)
    if len(xs) == 0:
        return 0, 0, binary.shape[1], binary.shape[0]
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def guess_modules(binary):
    x0, y0, x1, y1 = bbox(binary)
    w, h = x1 - x0, y1 - y0
    m = estimate_module(binary)
    if not m:
        return None, None, None, (x0, y0, x1, y1)
    return max(1, round(h / m)), max(1, round(w / m)), m, (x0, y0, x1, y1)


def parse_modules(spec):
    if "x" in spec.lower():
        r, c = spec.lower().split("x")
        return int(r), int(c)
    n = int(spec)
    return n, n


def sample(im, rows, cols, box, invert, threshold):
    x0, y0, x1, y1 = box
    crop = im.crop((x0, y0, x1, y1)).resize((cols, rows), Image.BOX)
    a = np.asarray(crop).astype(np.uint8)
    fg = a < threshold
    if invert:
        fg = ~fg
    return fg.astype(np.uint8)


def transform(grid, rotate, flip, transpose):
    g = grid
    if flip in ("h", "both"):
        g = np.fliplr(g)
    if flip in ("v", "both"):
        g = np.flipud(g)
    if rotate:
        g = np.rot90(g, (rotate // 90) % 4)
    if transpose:
        g = g.T
    return np.ascontiguousarray(g)


def save_grid(grid, path):
    with open(path, "w") as f:
        for row in grid:
            f.write("".join("1" if v else "0" for v in row) + "\n")


def save_png(grid, path, scale, quiet):
    rows, cols = grid.shape
    img = np.full(((rows + 2 * quiet) * scale, (cols + 2 * quiet) * scale),
                  255, dtype=np.uint8)
    for y in range(rows):
        for x in range(cols):
            if grid[y, x]:
                y0 = (y + quiet) * scale
                x0 = (x + quiet) * scale
                img[y0:y0 + scale, x0:x0 + scale] = 0
    Image.fromarray(img).save(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--modules", help="N 或 RxC")
    ap.add_argument("--invert", action="store_true")
    ap.add_argument("--rotate", type=int, default=0, choices=[0, 90, 180, 270])
    ap.add_argument("--flip", default="none", choices=["none", "h", "v", "both"])
    ap.add_argument("--transpose", action="store_true")
    ap.add_argument("--threshold", type=int, default=128)
    ap.add_argument("--out", default=None)
    ap.add_argument("--png", default=None)
    ap.add_argument("--scale", type=int, default=12)
    ap.add_argument("--quiet", type=int, default=4)
    args = ap.parse_args()

    im = Image.open(args.image).convert("L")
    a = np.asarray(im)
    fg = (a < args.threshold)
    if args.invert:
        fg = ~fg

    if args.modules:
        rows, cols = parse_modules(args.modules)
        m = None
        box = bbox(fg)
    else:
        rows, cols, m, box = guess_modules(fg)
        if rows is None:
            print("[FAIL] 无法估模块数，请用 --modules 指定")
            return 1

    grid = sample(im, rows, cols, box, args.invert, args.threshold)
    grid = transform(grid, args.rotate, args.flip, args.transpose)

    print(f"bbox   : {box}")
    print(f"module : {m if m else 'manual'}")
    print(f"modules: {rows}x{cols}")
    print(f"dark % : {grid.mean():.3f}")
    if args.out:
        save_grid(grid, args.out)
        print("grid   ->", args.out)
    if args.png:
        save_png(grid, args.png, args.scale, args.quiet)
        print("png    ->", args.png)
    if not args.out and not args.png:
        for row in grid:
            print("".join("1" if v else "0" for v in row))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())