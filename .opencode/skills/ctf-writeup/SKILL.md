---
name: ctf-writeup
description: Assemble a short submission-style CTF writeup from the journal and the solve script. Use immediately after a flag is confirmed, never later.
---

# Submission Writeup

Optimise for someone else validating your solve in two minutes, not for narrative.

Trigger: a flag is confirmed and submitted. The **`ctf-writeup` subagent** produces the
draft at `solves/<challenge>/work/submission.draft.md`; the leader verifies and copies it
to `solves/<challenge>/submission.md` in the **same round** — the journal is still warm.

Preflight: read `00-brief.md`'s `flag 格式`; verify `flag.txt` matches it and that
`submission.md` will quote the same value. If the format is known and mismatches, or is
blank/`unknown`, stop here and return to solving — do not package a wrong answer.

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
- **Answer-shape preflight.** The `Flag:` line must equal `flag.txt` and match the
  declared `flag 格式`; a `flag{...}` candidate when the brief expects `NSSCTF{...}` is a
  hard failure, not a writeup task.

## Done check

```bash
python3 scripts/check_solve.py solves/<challenge> --during-contest --strict-graph --strict-creds
```

Must pass before you report the challenge as solved.

Then run `/wrap` (same round): it compresses this challenge's pitfalls into
`solves/INDEX.md` and gzips the originals under `solves/_archive/`. Only pitfalls —
never the flag, target, or solve steps.
