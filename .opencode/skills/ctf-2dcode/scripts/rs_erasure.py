#!/usr/bin/env python3
"""L5：Reed-Solomon 纠删（erasure）——矩阵码通用的确定性修复。

原理：设校验矩阵 H[i][j] = alpha^((b+i)*j)，接收字 r，擦除位置 E。
      H r = H e（e 只在 E 上非零），解 H_E e_E = H r，得 c = r - e。
      只要 |E| <= n-k 且 H_E 列满秩，解唯一。

用法：
  # 纠删
  rs_erasure.py --field gf256:0x11d --n 26 --k 19 --b 0 \
      --word 32,91,... --erase 2,7,15

  # 编码（自测/造数据）
  rs_erasure.py --field gf929 --n 20 --k 10 --b 1 --encode 1,2,3,4,5,6,7,8,9,10

  # 只校验
  rs_erasure.py --field gf256:0x11d --n 26 --k 19 --b 0 --word 1,2,... --check

  # 自测
  rs_erasure.py --selftest
"""
import argparse
import random
import sys


# ---------------------------------------------------------------- fields
class GF2m:
    def __init__(self, m, poly, alpha=2):
        self.m = m
        self.poly = poly
        self.q = 1 << m
        self.alpha = alpha
        q = self.q
        self.exp = [0] * (2 * q)
        self.log = [0] * q
        x = 1
        for i in range(q - 1):
            self.exp[i] = x
            self.log[x] = i
            x <<= 1
            if x & q:
                x ^= poly
        for i in range(q - 1, 2 * q - 1):
            self.exp[i] = self.exp[i - (q - 1)]

    def add(self, a, b): return a ^ b
    def sub(self, a, b): return a ^ b
    def neg(self, a): return a
    def mul(self, a, b):
        if a == 0 or b == 0:
            return 0
        return self.exp[self.log[a] + self.log[b]]
    def inv(self, a):
        if a == 0:
            raise ZeroDivisionError
        return self.exp[(self.q - 1 - self.log[a]) % (self.q - 1)]
    def pow(self, a, e):
        if e == 0:
            return 1
        if a == 0:
            return 0
        return self.exp[(self.log[a] * e) % (self.q - 1)]


class GFp:
    def __init__(self, p, alpha):
        self.p = p
        self.q = p
        self.alpha = alpha

    def add(self, a, b): return (a + b) % self.p
    def sub(self, a, b): return (a - b) % self.p
    def neg(self, a): return (-a) % self.p
    def mul(self, a, b): return (a * b) % self.p
    def inv(self, a): return pow(a, self.p - 2, self.p)
    def pow(self, a, e): return pow(a, e, self.p)


def make_field(spec, alpha=None):
    s = spec.lower()
    if s == "gf929":
        return GFp(929, 3 if alpha is None else alpha)
    if s.startswith("gf2m:"):
        _, m, poly = s.split(":")
        return GF2m(int(m), int(poly, 0), 2 if alpha is None else alpha)
    if s.startswith("gf256"):
        poly = 0x11D
        if ":" in s:
            poly = int(s.split(":", 1)[1], 0)
        return GF2m(8, poly, 2 if alpha is None else alpha)
    if s.startswith("gf64"):
        poly = 0x43
        if ":" in s:
            poly = int(s.split(":", 1)[1], 0)
        return GF2m(6, poly, 2 if alpha is None else alpha)
    if s.startswith("gf"):
        return GF2m(int(s[2:]), 0x11D, 2 if alpha is None else alpha)
    raise SystemExit(f"unknown field: {spec}")


# ---------------------------------------------------------------- polys
def poly_mul(a, b, F):
    out = [0] * (len(a) + len(b) - 1)
    for i, ai in enumerate(a):
        if ai == 0:
            continue
        for j, bj in enumerate(b):
            if bj:
                out[i + j] = F.add(out[i + j], F.mul(ai, bj))
    return out


def poly_mod(a, g, F):
    a = a[:]
    while len(a) >= len(g):
        if a[-1] == 0:
            a.pop()
            continue
        coef = F.mul(a[-1], F.inv(g[-1]))
        shift = len(a) - len(g)
        for i in range(len(g)):
            a[shift + i] = F.sub(a[shift + i], F.mul(coef, g[i]))
        while a and a[-1] == 0:
            a.pop()
    return a


def gen_poly(nsym, F, b):
    g = [1]
    for i in range(nsym):
        root = F.pow(F.alpha, b + i)
        g = poly_mul(g, [F.neg(root), 1], F)
    return g


def rs_encode(msg, n, k, F, b):
    nsym = n - k
    g = gen_poly(nsym, F, b)
    shifted = [0] * nsym + list(msg)
    rem = poly_mod(shifted, g, F)
    c = shifted[:]
    for i in range(nsym):
        c[i] = F.sub(c[i], rem[i] if i < len(rem) else 0)
    return c


# ---------------------------------------------------------------- linear algebra
def solve_linear(A, y, F):
    """解 A x = y；A 是 m×n，m>=n。返回 x 或 None。"""
    m = len(A)
    if m == 0:
        return []
    n = len(A[0])
    M = [list(A[i]) + [y[i]] for i in range(m)]
    piv = []
    r = 0
    for c in range(n):
        p = None
        for i in range(r, m):
            if M[i][c] != 0:
                p = i
                break
        if p is None:
            continue
        M[r], M[p] = M[p], M[r]
        inv = F.inv(M[r][c])
        M[r] = [F.mul(v, inv) for v in M[r]]
        for i in range(m):
            if i != r and M[i][c] != 0:
                f = M[i][c]
                M[i] = [F.sub(M[i][j], F.mul(f, M[r][j])) for j in range(n + 1)]
        piv.append(c)
        r += 1
        if r == m:
            break
    for i in range(r, m):
        if all(M[i][j] == 0 for j in range(n)) and M[i][n] != 0:
            return None
    if len(piv) < n:
        return None
    x = [0] * n
    for i, c in enumerate(piv):
        x[c] = M[i][n]
    return x


# ---------------------------------------------------------------- RS
def syndrome(word, n, k, F, b):
    nsym = n - k
    out = []
    for i in range(nsym):
        s = 0
        for j in range(n):
            if word[j]:
                s = F.add(s, F.mul(word[j], F.pow(F.alpha, (b + i) * j)))
        out.append(s)
    return out


def rs_erasure(word, n, k, F, b, erase):
    nsym = n - k
    if len(word) != n:
        raise ValueError(f"word length {len(word)} != n {n}")
    if len(erase) > nsym:
        return None, f"too many erasures: {len(erase)} > n-k={nsym}"
    if len(set(erase)) != len(erase) or any(e < 0 or e >= n for e in erase):
        raise ValueError("bad erasure positions")
    S = syndrome(word, n, k, F, b)
    if len(erase) == 0:
        if any(S):
            return None, "syndromes nonzero; pass --erase to locate erasures"
        return list(word), "ok (already a codeword)"
    A = [[F.pow(F.alpha, (b + i) * e) for e in erase] for i in range(nsym)]
    e_vals = solve_linear(A, S, F)
    if e_vals is None:
        return None, "H_E not invertible / inconsistent"
    c = list(word)
    for pos, val in zip(erase, e_vals):
        c[pos] = F.sub(c[pos], val)
    if any(syndrome(c, n, k, F, b)):
        return None, "post-check failed (syndromes not zero)"
    return c, "ok"


# ---------------------------------------------------------------- CLI
def parse_ints(s):
    if s is None:
        return []
    s = s.replace("[", "").replace("]", "")
    parts = [p for p in s.replace(";", ",").replace(" ", ",").split(",") if p != ""]
    return [int(p, 0) for p in parts]


def run_selftest():
    cases = [
        ("gf256:0x11d", 26, 19, 0),
        ("gf256:0x12d", 16, 10, 1),
        ("gf64:0x43", 20, 12, 1),
        ("gf929", 20, 10, 1),
    ]
    rng = random.Random(2020)
    ok = True
    for spec, n, k, b in cases:
        F = make_field(spec)
        msg = [rng.randrange(F.q) for _ in range(k)]
        code = rs_encode(msg, n, k, F, b)
        if any(syndrome(code, n, k, F, b)):
            print(f"[FAIL] {spec}: encode syndromes != 0")
            ok = False
            continue
        for ne in {1, (n - k) // 2, n - k}:
            if ne <= 0:
                continue
            pos = rng.sample(range(n), ne)
            bad = list(code)
            for p in pos:
                bad[p] = F.add(bad[p], rng.randrange(1, F.q))
            fixed, note = rs_erasure(bad, n, k, F, b, pos)
            good = fixed == code
            print(f"[{'OK  ' if good else 'FAIL'}] {spec} n={n} k={k} b={b} erase={ne} ({note})")
            ok = ok and good
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--field", default="gf256:0x11d")
    ap.add_argument("--alpha", type=int, default=None)
    ap.add_argument("--n", type=int)
    ap.add_argument("--k", type=int)
    ap.add_argument("--b", type=int, default=0)
    ap.add_argument("--word")
    ap.add_argument("--erase", default="")
    ap.add_argument("--encode")
    ap.add_argument("--check", action="store_true", help="只算校验子，不纠删")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return run_selftest()

    if not (args.n and args.k):
        raise SystemExit("--n and --k are required")
    F = make_field(args.field, args.alpha)

    if args.encode is not None:
        msg = parse_ints(args.encode)
        if len(msg) != args.k:
            raise SystemExit(f"--encode needs exactly k={args.k} values")
        code = rs_encode(msg, args.n, args.k, F, args.b)
        print(",".join(str(x) for x in code))
        return 0

    if args.word is None:
        raise SystemExit("--word or --encode required")
    word = parse_ints(args.word)
    if args.check:
        S = syndrome(word, args.n, args.k, F, args.b)
        print("syndromes:", S)
        return 0 if not any(S) else 1
    erase = parse_ints(args.erase)
    fixed, note = rs_erasure(word, args.n, args.k, F, args.b, erase)
    if fixed is None:
        print(f"[FAIL] {note}")
        return 1
    print("corrected:", ",".join(str(x) for x in fixed))
    print("syndromes:", syndrome(fixed, args.n, args.k, F, args.b))
    return 0


if __name__ == "__main__":
    sys.exit(main())