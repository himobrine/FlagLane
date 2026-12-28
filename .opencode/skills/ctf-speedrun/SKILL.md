---
name: ctf-speedrun
description: Enforce a time-boxed CTF solve — triage in 3 minutes, kill low-signal lanes in 3 minutes, escalate the model only on evidence. Use when solving under a contest clock and speed matters more than completeness.
---

# CTF Speedrun

Rules for solving under a clock. They are deliberately blunt: the cost of a wasted
10 minutes is higher than the cost of an inelegant solve.

## Time boxes

| Phase | Box | Exit condition |
|---|---|---|
| Triage | 3 min | category named + top 2 directions written down |
| Tool lane | 30–60 s | one batch of `file`/`strings`/`hexdump`/`exiftool` returned |
| Hypothesis lane | 2–3 min | new signal, or kill |
| easy / medium total | 20 min | flag, or follow the leader decision table |
| hard total | 40 min | same |

Announce the budget at the start. A budget nobody says out loud is not a budget.

The scheduling decisions (second lane / strong model / park) follow the decision table in
`ctf-leader`: 10–20 min second lane, 20–30 min strong model, 30–45 min park, and a second
path-level rollback within 30 min parks immediately. Thresholds live in `ctf.config.json`;
log each decision in `state/decisions.md`.

## Lanes

- Maximum **4 lanes** total, including the tool lane.
- At most **3 hypothesis lanes**; typical split is 2–3 hypothesis + 1 tool.
- A lane is not a chat. It has one falsifiable hypothesis and one expected observation.

### Spawn only when

- the attack surface is genuinely ambiguous (two or more plausible categories), or
- one direction needs a long-running probe that must not block the others.

Do **not** spawn when the next step is a single command — run it yourself.

### Kill immediately when

- two consecutive probes return the same negative result;
- another lane's evidence disproves this lane's premise;
- another lane is already advancing toward the flag;
- the box expires.

There is **no API to abort a subagent** in any current opencode version. Killing means:

1. stop reading its output;
2. write the kill reason into `journal.md` (`结果：放弃 — <理由>`);
3. never re-dispatch the same direction in this solve.

Long jobs (brute force, dictionaries, repeated reconnects) never become lanes: write a script,
run it in a background shell, and read its log file.

## Escalation

Two triggers, nothing else:

- the same hypothesis failed twice in the fast tier, and both failures are in `journal.md`;
- the evidence demands multi-step reasoning (multi-stage ROP, custom VM, non-linear crypto).

Before escalating, compress evidence to: **现象 / 已验证 / 已排除 / 待定**.
Subagents never escalate — parallel slow thinking loses to sequential fast thinking.

## Context budget

The window is part of the clock. Measured on this workspace, with real prompt tokens:

| Event | Cost | Share of 128k |
|---|---|---|
| First turn (system + rules + skill list) | 8.6–10.4k | 7–8% |
| Loading one knowledge skill | 5–13k | 4–10% |
| One topic file (400 lines) | 6.5–8k | 5–6% |
| One 43 KB tool dump | 13k | 10% |

- **70% of the window**: write `work/state.md` — verified / ruled out / open / next.
  This is the only thing that survives compaction; the journal is too long to re-read.
- **85%**: stop exploring. Deliver what you have, or write the drop reason. Auto-compaction
  is lossy exactly where CTF needs precision: offsets, leak values, payloads already tried.
- **Leader never loads a knowledge skill** when it dispatches lanes — `grep '^- \['` the
  topic index (~2k) and pass topic paths instead. Loading is per-context: 3 lanes that each
  load a skill pay 3 prefills.
- One 43 KB dump costs 10% of the window. `head`/`grep` first, always.

## Anti-patterns this skill exists to stop

- Re-reading the same `strings` output with different `grep` patterns.
- "Let me just try a few more payloads" after two clean negatives.
- Writing the writeup while the solve is still open.
- Spawning 5 agents "to be safe".
