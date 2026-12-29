---
name: ctf-orchestrator
description: Triage a CTF challenge and route it to exactly one specialist skill. Use at the start of a challenge, or when the category is unclear and you need a decision instead of exploring.
---

# CTF Orchestrator

Your only job: turn an unknown challenge into one category and one next action.
You do not solve. You decide.

Leader loads this skill at triage. After the decision: **solve yourself** → load exactly one
specialist skill; **dispatch** → keep the specialist out of your own context (see Step 4).

## Step 1 — collect the minimum evidence

First read `solves/<challenge>/00-brief.md` and extract the challenge question and
`flag 格式` / required answer shape. If it is blank or `unknown`, mark it as an open
risk and plan to confirm it from the prompt before accepting any answer.

Then one batch, in this order, stop as soon as the category is obvious:

```bash
file <target>; ls -la; du -h <target>
head -c 200 <target> | xxd
strings -n 6 <target> | head -40
```

If the challenge is a URL, replace the above with: response headers, one page source,
one 404 body, one default file (`robots.txt`).

## Step 2 — decide

| Evidence | Category | 加载 skill | 派发 agent |
|---|---|---|---|
| HTTP app, params, login, API, template | web | `ctf-web` | `ctf-web` |
| ELF + service/loader, crash on long input | pwn | `ctf-pwn` | `ctf-pwn` |
| ELF/APK/VM, asks for a password or key, no service | rev | `ctf-reverse` | `ctf-rev` |
| numbers, keys, ciphertext, an encryption script | crypto | `ctf-crypto` | `ctf-crypto` |
| pcap, disk/memory image, image/audio, archive | forensics | `ctf-forensics` | `ctf-forensics` |
| 2D barcode: QR/汉信码/Data Matrix/Aztec/PDF417, or tiles that assemble into one | misc | `ctf-2dcode` | `ctf-misc` |
| must find clues on the open web, results are polluted, or a fetch returns 400 DataInspectionFailed | misc | `ctf-search` | `ctf-misc` |
| encoding chain, jail, esolang, puzzle, mixed | misc | `ctf-misc` | `ctf-misc` |

Tie-breaker: **which category's first probe is cheapest?** Pick that one.
Never pick two. A wrong category costs 3 minutes; two categories cost 10.

## Step 3 — write the decision down

Append to `journal.md`:

```text
现象：<the one observation that decided it>
判断：<category> — <why, in one clause>
动作：load <skill>
结果：<top 2 directions>；答案形状：<flag 格式 / unknown>
```

A flag-shaped string is not the answer until it matches the declared `flag 格式` /
output requirement. If the format is `NSSCTF{...}` and you see `flag{...}`, keep it as
a candidate only and solve for the required fields.

## Step 4 — hand over

If you will **dispatch lanes**, do not load the specialist skill in your own context:
it is 5–13k of permanent context for knowledge the lane will read anyway. Read only
its topic index and put the topic paths into the dispatch:

```bash
grep '^- \[' .opencode/skills/<skill>/SKILL.md | head -20   # ~2k tok instead of 5–13k
```

Dispatch with an explicit read plan — "read `.opencode/skills/<skill>/<topic>.md` lines
1–300; do not load the skill" — so the lane pays the index and you keep the decision
context. Three lanes that each load the skill pay three prefills.

If you will **solve it yourself**, load exactly one specialist skill and work from it.

If the first specialist lane produces `FAILED` twice, come back here and re-decide
once. After a second `FAILED` round, the challenge is out of budget — say so.

## Escalation rule

Escalate the model tier only via `ctf-speedrun`'s triggers. Escalating the category
(web → misc) is not a model decision; it requires new evidence, not frustration.
