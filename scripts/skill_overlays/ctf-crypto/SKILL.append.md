<!-- ctf-local:crypto-partial-prime-bits -->
## Local additions (not from upstream)

- [rsa-partial-prime-bits.md](rsa-partial-prime-bits.md) — Partial key exposure with **MSBs of p + LSBs of q**: derive `p mod 2^b` from `n ≡ p*q (mod 2^b)`, brute-force `g` high bits of the unknown block (`2^g` guesses), then a tiny `small_roots(X=..., beta=0.4)` lattice. Do not grow `epsilon` / lattice dimension to cover the whole unknown block. (NSSCTF 鹤城杯 2021 BabyRSA)