#!/usr/bin/env python3
"""L3–L4：矩阵比对、erasure 检测、区域拷贝/填充。

用法：
  template_diff.py A B [--report] [--diff-map diff.txt]

  # 找符号内最大的同色矩形（erasure 候选）
  template_diff.py A --erasure [--value 0|1] [--min-area 6] [--topk 5]

  # 从模板拷贝一个矩形区域（修 finder 等）
  template_diff.py A --copy TEMPLATE --region 24:31,0:7 --out fixed.txt

  # 用指定值填充检测到的矩形
  template_diff.py A --fill 0 --min-area 6 --out out.txt

网格文件：每行 0/1（也接受 . 和 #），要求等宽。
"""
import argparse
import sys

import numpy as np


def load_grid(path):
    rows = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rows.append([1 if ch in "1#" else 0 for ch in line])
    a = np.array(rows, dtype=np.uint8)
    if a.ndim != 2:
        raise SystemExit(f"{path}: not a 2D grid")
    return a


def diff_report(a, b):
    if a.shape != b.shape:
        raise SystemExit(f"shape mismatch: {a.shape} vs {b.shape}")
    d = (a != b)
    n = int(d.sum())
    print(f"shape : {a.shape}")
    print(f"diff  : {n} / {d.size} ({100.0 * n / d.size:.2f}%)")
    if n:
        ys, xs = np.where(d)
        print(f"bbox  : rows {ys.min()}..{ys.max()}  cols {xs.min()}..{xs.max()}")
        for y in range(a.shape[0]):
            row = [x for x in range(a.shape[1]) if d[y, x]]
            if row:
                print(f"  row {y:3d}: {row}")
    return d


def max_uniform_rects(grid, value, min_area=6, topk=8):
    """枚举最大同色矩形（直方图栈法）。返回 (area,y0,y1,x0,x1)。"""
    m = (grid == value)
    h, w = m.shape
    heights = [0] * w
    found = []
    for y in range(h):
        for x in range(w):
            heights[x] = heights[x] + 1 if m[y, x] else 0
        stack = []  # (start_x, height)
        for x in range(w + 1):
            cur = heights[x] if x < w else 0
            start = x
            while stack and stack[-1][1] > cur:
                sx, sh = stack.pop()
                area = (x - sx) * sh
                if area >= min_area:
                    found.append((area, y - sh + 1, y, sx, x - 1))
                start = sx
            if not stack or stack[-1][1] < cur:
                stack.append((start, cur))
    # 去重、按面积排序
    uniq = {}
    for area, y0, y1, x0, x1 in found:
        uniq[(y0, y1, x0, x1)] = area
    out = sorted(((a, y0, y1, x0, x1) for (y0, y1, x0, x1), a in uniq.items()),
                 reverse=True)
    return out[:topk]


def solid_rectangles(grid, min_area=6, value=None):
    """兼容旧行为：连通域 == bbox 的实心矩形。"""
    from collections import deque
    h, w = grid.shape
    seen = np.zeros_like(grid, dtype=bool)
    out = []
    for y in range(h):
        for x in range(w):
            if seen[y, x]:
                continue
            v = int(grid[y, x])
            q = deque([(y, x)])
            seen[y, x] = True
            comp = []
            while q:
                cy, cx = q.popleft()
                comp.append((cy, cx))
                for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    ny, nx = cy + dy, cx + dx
                    if 0 <= ny < h and 0 <= nx < w and not seen[ny, nx] and int(grid[ny, nx]) == v:
                        seen[ny, nx] = True
                        q.append((ny, nx))
            ys = [p[0] for p in comp]
            xs = [p[1] for p in comp]
            y0, y1, x0, x1 = min(ys), max(ys), min(xs), max(xs)
            area = (y1 - y0 + 1) * (x1 - x0 + 1)
            if area == len(comp) and area >= min_area:
                if value is None or v == value:
                    out.append((area, v, y0, y1, x0, x1))
    return sorted(out, reverse=True)


def save_grid(grid, path):
    with open(path, "w") as f:
        for row in grid:
            f.write("".join(str(int(v)) for v in row) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("a")
    ap.add_argument("b", nargs="?")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--diff-map")
    ap.add_argument("--erasure", action="store_true")
    ap.add_argument("--solid", action="store_true", help="只看连通域==bbox 的矩形")
    ap.add_argument("--min-area", type=int, default=6)
    ap.add_argument("--topk", type=int, default=8)
    ap.add_argument("--value", type=int, choices=[0, 1])
    ap.add_argument("--fill", type=int, choices=[0, 1])
    ap.add_argument("--copy", help="从该模板文件拷贝 --region")
    ap.add_argument("--region", help="Y0:Y1,X0:X1（Python 切片右开）")
    ap.add_argument("--out")
    args = ap.parse_args()

    a = load_grid(args.a)

    if args.b:
        b = load_grid(args.b)
        d = (a != b).astype(np.uint8)
        if args.report or not (args.diff_map or args.erasure):
            diff_report(a, b)
        if args.diff_map:
            with open(args.diff_map, "w") as f:
                for row in d:
                    f.write("".join("X" if v else "." for v in row) + "\n")
            print("diff map ->", args.diff_map)
        return 0

    if args.copy:
        if not args.region:
            raise SystemExit("--copy requires --region Y0:Y1,X0:X1")
        t = load_grid(args.copy)
        if t.shape != a.shape:
            raise SystemExit(f"shape mismatch: {a.shape} vs {t.shape}")
        ys, xs = args.region.split(",")
        y0, y1 = [int(v) for v in ys.split(":")]
        x0, x1 = [int(v) for v in xs.split(":")]
        out = a.copy()
        out[y0:y1, x0:x1] = t[y0:y1, x0:x1]
        if not args.out:
            raise SystemExit("--copy requires --out")
        save_grid(out, args.out)
        print(f"copied rows {y0}..{y1-1} cols {x0}..{x1-1} -> {args.out}")
        return 0

    if args.erasure:
        if args.solid:
            rects = [(ar, v, y0, y1, x0, x1) for ar, v, y0, y1, x0, x1
                     in solid_rectangles(a, args.min_area, args.value)]
            for area, v, y0, y1, x0, x1 in rects:
                print(f"solid value={v} rows {y0}..{y1} cols {x0}..{x1} "
                      f"size={y1 - y0 + 1}x{x1 - x0 + 1} area={area}")
        else:
            values = [args.value] if args.value is not None else [0, 1]
            for v in values:
                for area, y0, y1, x0, x1 in max_uniform_rects(a, v, args.min_area, args.topk):
                    print(f"rect value={v} rows {y0}..{y1} cols {x0}..{x1} "
                          f"size={y1 - y0 + 1}x{x1 - x0 + 1} area={area}")
        return 0

    if args.fill is not None:
        if not args.out:
            raise SystemExit("--fill requires --out")
        out = a.copy()
        values = [args.value] if args.value is not None else [0, 1]
        for v in values:
            for area, y0, y1, x0, x1 in max_uniform_rects(a, v, args.min_area, 1):
                out[y0:y1 + 1, x0:x1 + 1] = args.fill
        save_grid(out, args.out)
        print("filled ->", args.out)
        return 0

    # 默认打印
    for row in a:
        print("".join(str(int(v)) for v in row))
    print(f"shape={a.shape} dark={int(a.sum())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())