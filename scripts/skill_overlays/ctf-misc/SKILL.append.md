<!-- ctf-local:misc-archives -->
## Local additions (not from upstream)

- [archives.md](archives.md) — Archive / WinRAR-visible metadata first (`7z l -slt`, `zipinfo -v`, `unrar l`): check unencrypted hint files, entry `Size` + `CRC` + encryption flag before any brute force. Distinguish ZipCrypto password scan from CRC32 plaintext reverse lookup (tiny encrypted entry + charset/length hint), use positive controls, and follow cost-balanced tool-vs-script choice. Double-check the 12-byte ZipCrypto header (`Packed Size - 12`) as a second constraint.
