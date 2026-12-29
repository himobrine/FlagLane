---
name: ctf-solve-teach
description: Keep a live solve journal with four fields per step so the writeup is assembled from records instead of memory. Use while solving any challenge, before and during exploitation.
---

# Solve Journal

The writeup is not a separate task. It is a view over the journal you are already writing.

## Directory contract

Every challenge lives in its own directory. Nothing — no dump, no `out.png`, no `tmp.zip` —
may be created outside it.

```text
solves/<challenge>/
├── 00-brief.md      source, files, flag format, initial hypotheses, time budget
├── journal.md       append-only human log, four fields per step (writeup material)
├── facts/           typed fact graph: <type>-<seq>.json + index.json (leader-only)
├── state/           latest.md, checkpoint-*.md, scope.md, decisions.md, revision-*.md
├── flag.txt         confirmed flag, one line
├── submission.md    competition writeup
├── README.md        post-event review only (do not create during a contest)
├── artifacts/       raw outputs: lane logs, dumps, captures
├── work/            scratch space, safe to delete
└── scripts/         reproducible scripts
```

Create the skeleton first:

```bash
python3 scripts/new_solve.py "<challenge>" --src "<file or dir>" --category <cat>
```

## The four fields

One block per **substantive action**, appended as you go:

```text
现象：binwalk 显示 0x1A2F 之后有 zip 尾
判断：附加数据，先按 zip 处理
动作：dd 切出 0x1A2F 之后的数据并 unzip -l
结果：得到 3 个文件，其中一个文件名是 flag 提示
```

Rules:

- **现象** must be an observation, not a guess. It should be reproducible by a command.
- **判断** states the reasoning in one clause. This is what the writeup quotes.
- **动作** is the command, or a one-line description if it was a GUI action.
- **结果** is what changed in your model of the challenge. Negative results are mandatory too.

## Facts vs journal

The journal is a narrative for the writeup. The fact graph is machine state for the next
agent. Do not duplicate one into the other.

- A fact is one claim: `host / service / cred / vuln / loot / flag / note`, with
  `confidence` (high/medium/low + basis), `parent_ids`, `status`, and `tags`.
- The leader is the only writer. Subagents return `FACT` blocks; the leader runs
  `scripts/factgraph.py add`.
- When evidence contradicts a fact, run `factgraph.py invalidate`: descendants become
  `needs_recheck`, a `state/revision-*.md` order is written, and the next lane gets it
  verbatim.
- Search from `facts/index.json` (title + summary); open `doc` only on a hit.

## Flag candidate rule

Finding a flag-shaped string is **not** the answer. Before writing `flag.txt`, compare the
candidate with `00-brief.md`'s `flag 格式` and the challenge's required answer shape.

- If they match: write the fact/flag with the evidence command.
- If they do not match (for example the brief asks for `NSSCTF{db#table#column}` while
  the artifact contains `flag{...}`), record the string as a low/medium `flag` candidate
  fact and keep solving for the required fields. Never write a mismatched value to
  `flag.txt`.
- If the format is blank or `unknown`, do not claim solved until it is confirmed.

## What must be recorded

- the challenge's declared flag format / answer shape and why the final candidate matches it;
- the command that produced the flag, verbatim;
- the parse step that reads big numbers/offsets from `artifacts/` plus the invariant assertions
  used before running the attack (`c < n`, `n % p == 0`, `offset < size`, …);
- every dead end that cost more than one minute (so nobody repeats it);
- every kill decision and its reason;
- every tool that was missing and what you used instead.

## What must not be recorded

- raw `strings` dumps, full disassembly, whole HTTP bodies;
- speculation without a corresponding observation;
- anything that happened "probably" — if you are unsure, mark it `待验证`.

## Enforcement

Run `python3 scripts/check_solve.py solves/<challenge> --strict-graph` before declaring
the challenge done. It checks the directory contract, journal blocks, fact required fields,
dependency integrity, revision coverage, the 150-line STATE limit, and WARNs on
cwd-dependent repro scripts (`__file__` in `.sage`, relative `open("...")`).
Also run the documented Reproduce command once from the solve root and once from another
cwd (e.g. `/tmp`) with an absolute path — a script that only works from one directory is
not reproducible.
