<!-- ctf-local:archives -->
# Archive / WinRAR-Visible Metadata & ZipCrypto

Applies to zip / rar / 7z CTF tasks (e.g. BUUCTF "MISC is Tr0b13-2"). Check what the archive
UI (WinRAR) shows **before** brute-forcing anything.

## 0. Cost-balanced tool vs script

There is no "always use a tool" rule. Pick the lowest total cost:

- **Use a tool** when one command shows the result: `7z l -slt`, `zipinfo -v`, `unrar l`,
  `file`, `strings`, `binwalk -e`. Do this first — metadata is free.
- **Use a script** when a 5–10 line Python loop is faster than configuring a tool. Example:
  6-digit CRC32 lookup is 1e6 `zlib.crc32` calls (~0.1 s), cheaper than preparing a
  `hashcat -m 11500` hash file. That is a valid choice; record why in the writeup.
- Never rewrite what a tool already does well, and never burn time forcing a tool when a
  short script wins. Record the path taken and any failed attempt in the journal.

## 1. Read visible metadata first

```bash
7z l -slt archive.zip        # Size, Packed Size, CRC, Method, Encrypted, Offset
zipinfo -v archive.zip       # per-entry flags, compression, CRC, extra fields
unrar l archive.rar          # RAR listing (also shows encrypted flag)
```

In WinRAR the file list shows size + CRC immediately; unencrypted entries can be opened
without a password. Record:

- which entries are **unencrypted** and their content (often `提示.txt`, `readme.txt`);
- the **Size** and **CRC** of encrypted entries;
- the encryption method (`ZipCrypto` vs `AES`; `flag_bits & 1` = encrypted, bit 3 = data
  descriptor, so `flag_bits=9` is normal deflate ZipCrypto, not a special case);
- the hint wording: "forgot the password / only 6 digits" may refer to the **plaintext**
  length of a tiny encrypted entry, not to the archive password.

## 2. Decide: password crack vs plaintext/CRC recovery

| Signal | Direction |
|---|---|
| Hint says password is short digits/wordlist | ZipCrypto password scan (bounded) |
| Tiny encrypted entry (Size 1–8) + hint gives plaintext charset/length | CRC32 / deflate-length reverse lookup of the plaintext |
| Unencrypted file leaks key material | Derive password, test directly (`7z t -p...`) |
| Archive has both plain and encrypted copies of same file | Known-plaintext attack (pkcrack/bkcrack) |
| Local header flag 0 vs central directory flag 1 | Pseudo-encryption (fix flag byte / use 7z/binwalk) |

Do not treat a negative password scan as "hint is wrong". It means the hint targets
something else (usually plaintext/CRC). Keep the negative result as evidence, then pivot.

## 3. ZipCrypto password tools (bounded probe)

```bash
7z t -p123456 archive.zip                       # single password test
fcrackzip -u -c 1 -l 6-6 archive.zip            # digits only, length 6
zip2john archive.zip > zip.hash
john --format=pkzip --mask='?d?d?d?d?d?d' zip.hash
```

- One bounded probe per direction. If 0 hits, stop that lane; do not re-dispatch the same
  hypothesis to another lane with a freshly written scanner.
- A negative scan is only trustworthy with a **positive control** (hand-built zip with the
  same layout that the scanner does find).

## 4. CRC32 plaintext reverse lookup

ZipCrypto stores the entry's CRC32 in the header in plaintext, and `Size`/`Packed Size`
are known. For a small plaintext space (6 digits = 1e6):

```python
import zlib
need = 0xb469034E
for i in range(1_000_000):
    s = f"{i:06d}".encode()
    if zlib.crc32(s) & 0xffffffff == need:
        print(s)
```

Cross-check the compressed length: raw deflate of the plaintext should equal
`Packed Size - 12` (12-byte ZipCrypto encryption header).

Alternative tool: `hashcat -m 11500` (CRC32, input format shown by
`hashcat --example-hashes`). Use it when massive keyspaces / GPU matter; for 1e6 candidates
a Python loop is faster to get right.

## 5. After recovery

- Concatenate/reconstruct the password per hint (e.g. `first_key + 6_digit_plaintext`), test
  with `7z t -p...`, then extract nested archives (`finally.zip` may reuse the same password).
- Write the mainline in the writeup as: metadata → hint interpretation → CRC recovery →
  password assembly → flag. Keep the password-scan negative evidence in the pitfalls section,
  not as the main path.
