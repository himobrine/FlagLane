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
- Directions form a **tree** rooted at the challenge: each step's results are merged
  by the leader, who decides the next step's child/sibling directions or prunes a
  branch. One node = one lane; children are registered with
  `lane_board.py register --parent <lane|root> --direction <label>` and shown with
  `lane_board.py tree`, bounded by `scheduler.max_direction_depth`.
- Only the leader decides pruning. Lane `SUGGEST_PRUNE` / `FAILED` and drift/gate
  signals are evidence inputs, never automatic branch removals.

### Spawn only when

- triage yields two or more independent directions (parallel lanes immediately,
  one direction per lane, within the lane limits), or
- the attack surface is genuinely ambiguous (two or more plausible categories), or
- one direction needs a long-running probe that must not block the others.

Do **not** spawn when the next step is a single command — run it yourself.
Do **not** serialise independent directions: start all of them in the same turn
rather than waiting for lane 1 to fail first.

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

## Reporting cadence (speed observability)

- Subagent: every 2–3 tool calls or >60s since the last report, call
  `lane_report.py summary` + `lane_report.py event`; report as soon as a verdict lands.
  An end-of-run dump is too late for the leader to act.
- Do not re-read the same `state/latest.md` or `facts/index.json` more than twice in one
  lane unless the file changed. `check-drift` flags `missing_report`, `silent_lane`,
  `reread_state`.
- Leader: after a `background-result`, run `lane_board.py merge` + `check-drift` before the
  next decision; do not idle waiting for a single agent.
- Time accounting: `wall` / `blocked` / `effective` are separate (`scripts/time_axis.py`);
  gate waits and cooldowns are not effective execution time.

## Anti-patterns this skill exists to stop

- Re-reading the same `strings` output with different `grep` patterns.
- "Let me just try a few more payloads" after two clean negatives.
- Writing the writeup while the solve is still open.
- Spawning 5 agents "to be safe".
- Leaving a lane silent for minutes and reporting only at the end.
- Skipping free metadata: for archives/files, open the visible listing first (WinRAR /
  `7z l -slt` / `zipinfo -v` / `unrar l` / `file` / `strings`) before any brute force.
  A hint can describe a tiny entry's **plaintext length + CRC**, not the archive password.
- Re-dispatching the same hypothesis to another lane after a bounded probe gets 0 hits
  (e.g. 5 lanes hand-writing the same 6-digit zip scanner for 40 minutes). One bounded
  probe per direction, then pivot on new evidence.
- Recognising two or more independent directions at triage yet running them serially
  (waiting for lane 1 before opening lane 2), or stuffing several independent
  directions into one lane instead of parallel lanes.
- Staying at one tree layer after a lane returned clear evidence for child directions,
  or recursing without bound past `max_direction_depth`.
- Letting a lane prune its own branch or letting drift/gate timeout auto-prune a
  direction; only the leader may decide pruning after reading the evidence.
- Retrying or refreshing a CAPTCHA/anti-bot page, auto-OCR/third-party captcha solving,
  switching accounts/IPs, clearing cookies or re-login, or dispatching another lane to
  bypass human verification. Every human verification stops the lane immediately
  (`HUMAN_VERIFY_REQUIRED`, `STATUS: BLOCKED_HUMAN_VERIFY`) until a human completes it
  and the leader resumes after read-only confirmation.
- Burning time on endless keyword/engine switches for information that is not findable
  automatically instead of notifying the human promptly with `INFO_NEEDED` +
  `STATUS: BLOCKED_MISSING_INFO` and a concrete URL.
- Asking the human for missing information without a concrete URL, without saying
  exactly what info is needed, or restricting the human to agent-approved tools/sites
  ("人处理不需要任何限制" — the human may use any browser/account/network/tool).
- Treating "use the tool" as absolute: if a short script is faster (1e6 CRC32 lookups in
  ~0.1 s) write the script; if one command wins (`7z l -slt`) run the tool. Lowest total
  cost wins, and the choice is recorded in the journal/writeup.
