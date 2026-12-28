---
name: ctf-writeup
description: Assemble a short submission-style CTF writeup from the journal and the solve script. Use immediately after a flag is confirmed, never later.
---

# Submission Writeup

Optimise for someone else validating your solve in two minutes, not for narrative.

Trigger: a flag is confirmed. Produce `solves/<challenge>/submission.md` in the **same
round** — the journal is still warm, and no extra reasoning pass is needed.

## Structure

```markdown
# <Challenge name>

- Event / category / points: <...>
- Flag: `<flag>`
- Inputs: <files or URL>
- Environment: <distro, python, key tools actually used>

## 1. What the artifact is

Two or three sentences, backed by the triage observation.

## 2. The bug / the trick

One paragraph naming the exact weakness. Include the decisive evidence line.

## 3. Solve

Numbered steps, each with the command that was actually run:

1. `...`
2. `...`

Final step shows the command that prints the flag.

## Reproduce

    python3 solve.py <target>

`solve.py` lives in `scripts/` and takes the challenge input, not your intermediate files.

## Dead ends (optional)

Only if they cost more than five minutes and would trap the next person.
```

## Rules

- **1–3 steps.** If the exploit needs ten steps, the exploit is unclear — say so in one line
  and point at the script instead of writing a tutorial.
- **Every command must be one you ran.** No reconstructed commands.
- **One script.** `scripts/solve.py` must run end-to-end from the original input to the flag.
  If it needs manual values, list them at the top of the script as constants.
- **No screenshots as the only evidence.** Text beats images for validation.
- **No `README.md` during a contest.** Post-event review is a separate, longer document.

## Done check

```bash
python3 scripts/check_solve.py solves/<challenge>
```

Must pass before you report the challenge as solved.

Then run `/wrap` (same round): it compresses this challenge's pitfalls into
`solves/INDEX.md` and gzips the originals under `solves/_archive/`. Only pitfalls —
never the flag, target, or solve steps.
