<!-- ctf-local:rsa-partial-prime-bits -->
# Partial Key Exposure: Known MSBs of p + Known LSBs of q

**Pattern (NSSCTF 鹤城杯 2021 BabyRSA):** `n = p*q`, both primes 1024-bit, `e = 65537`, and the
leak gives **high bits of one prime** plus **low bits of the other**:

```python
hint1 = p >> 724        # 300 MSBs of p
hint2 = q % (2 ** 265)  # 265 LSBs of q
```

The unknown middle of `p` is `1024 - 300 - 265 = 459` bits. Do **not** grow the lattice
(`epsilon` down / dimension up) until it covers all 459 bits: convert `q`'s LSBs into `p`'s
LSBs, brute-force the top few bits of the remaining block, and keep the Coppersmith lattice tiny.

## Step 1 — q's LSBs become p's LSBs

`n = p*q` and `q ≡ hint2 (mod 2^b)`, so `n ≡ p*hint2 (mod 2^b)`. Both primes are odd, so

```python
b = 265
mod = 1 << b
p_low = int(n * inverse_mod(ZZ(hint2), mod) % mod)   # p mod 2^b
pbar  = (hint1 << 724) + p_low                       # p = pbar + 2^b * u
```

## Step 2 — split the unknown block, brute-force `g` high bits

Write `p = pbar + i*2^b + x*2^(b+g)` with `i < 2^g` guessed and `x < 2^(1024-a-b-g)`.
With `a=724, b=265, g=6`: `x < 2^453`. For each `i` run a **small** lattice
(`small_roots(X=2^453, beta=0.4)` → Sage picks `m=4, t=6`, dim 10, ~0.03 s per try).
The correct `i` is hit early (`i = 19` in the reference instance).

```python
# SageMath — NSSCTF 鹤城杯 2021 BabyRSA
h1, h2, n, c = 0, 0, 0, 0   # p>>724, q%(2^265), n, c
e = 65537
a, b, g = 724, 265, 6
mod = 1 << b
p_low = int(n * inverse_mod(ZZ(h2), mod) % mod)
pbar  = (h1 << a) + p_low

R.<x> = PolynomialRing(Zmod(n))
p = None
for i in range(1 << g):                          # 64 tries
    f = R(pbar + (i << b) + x * mod * (1 << g)).monic()
    roots = f.small_roots(X=2^453, beta=0.4)     # 1024-a-b-g = 453
    if roots:
        cand = int(pbar + (int(roots[0]) << (b + g)) + (i << b))
        if n % cand == 0 and (cand >> a) == h1:  # reject spurious roots
            p = cand
            break
assert p is not None
q = n // p
assert q % mod == h2
d = inverse_mod(e, (p - 1) * (q - 1))
m = power_mod(c, d, n)
print(int(m).to_bytes((int(m).bit_length() + 7) // 8, "big"))
```

## Pitfalls

- **Offsets must line up:** `b + g = 271`, unknown `1024 - a - b - g = 453`. A single off-by-one
  silently returns no root.
- **Do not sweep `epsilon`:** `small_roots` defaults to `epsilon = beta/8`; lowering it makes
  `m = ceil(beta^2/epsilon)` explode (dim grows linearly) and is far slower than `2^g` guesses.
- **Explicit `X` is not validated** against the heuristic `N^(beta^2 - epsilon)`. `beta=0.4` with
  `X=2^453` can still return a root here, but also yields spurious roots; always check
  `n % p == 0` (and `p >> a == h1`) before accepting and `break`.
- If the first hit fails the divisibility check, keep iterating `i`; do not assume the first
  `small_roots` result is the factor.

## Generalization / triage

For a `2k`-bit `n` with `alpha` known MSBs and `beta` known LSBs of the same prime, the unknown
block is `k - alpha - beta` bits. Peel `g` high bits of that block with `2^g` guesses, then run a
univariate Coppersmith on the remaining `k - alpha - beta - g` bits. Pick `g` so the residual fits
a lattice you can reduce in well under a second (here `g=6`).

Any RSA hint of the form `p >> k` / `p & ((1<<k)-1)` on **different** primes is worth this step:
first combine the two leaks through `n ≡ p*q (mod 2^b)`; only then decide what lattice is needed.
