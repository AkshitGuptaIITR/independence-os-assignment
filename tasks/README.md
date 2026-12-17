# Task cards

Small, ordered tasks for the coding agent (Antigravity; some tasks were run with OpenCode). Claude writes and reviews the cards; the user runs them and commits.

## How to run a task in Antigravity

Start a fresh conversation per task and paste:

> Read AGENTS.md, then tasks/T0X.md. Do exactly that task. Edit only the files it lists. Run its check command until it passes, then give me a 3-line summary. Do not commit.

## Review loop

1. Antigravity finishes and reports the check result.
2. Tell Claude "T0X done". Claude reviews the diff against the card (checklist in CLAUDE.md) and runs the check.
3. If it is right, commit: `git add <files> && git commit -m "T0X: <title>"`. If not, give Antigravity Claude's fix note.

## Order and status

Do them in this order. `C` tasks are Claude's (decisions and gold labels), not Antigravity's.

| # | Task | Depends on | Status |
|---|---|---|---|
| T01 | CLI entry point and test setup | — | done |
| T02 | Store: load the Synthea subset into SQLite | T01 | done |
| T03 | Guardian: find care gaps (AAF-E) | T02 | done |
| T04 | Scribe: chart facts and pre-visit checklist | T03 | done |
| T05 | Gemini client with response cache | T01 | done |
| T06 | Scribe: note draft and verifier | T04, T05 | done |
| T07 | Claim packet and approval hash | T06 | done |
| T08 | RCM: rule checks before approval | T07 | done |
| T09 | Mock payer and submission (retry, duplicates, delay) | T08 | done |
| T10 | Visit outcome and Guardian gap update | T09 | done |
| C1 | Demo visit file `data/visits/v01_demo_37d59dbe.json` | — | done |
| T12 | Visit loader, overrides, transcript loading | C1 | done |
| T11 | Pipeline and `demo` command | T10, T12 | done |
| C2 | Visits v02–v20 with gold labels (8+ hard) | C1 | done (11 hard) |
| T13 | Eval runner and generated report | T11, C2 | done |
| T15 | Capture the trace of each visit | T11 | done |
| T16 | Check each agent's trace and find where a failure started | T13, T15 | done |
| T14 | README and the 15-minute fresh-clone check | T16 | done (fresh clone: 20 s, no key) |
| C3 | Research note, design doc review, eval report analysis | T16 | done |
| T17 | W02: warn at approval when the assessment mentions asthma but no asthma diagnosis | C3 | done |
| T18 | Prompt note-v3 (resolved exacerbation → J45.909) and a fresh eval run | T17 | done |

## Card template

```
Goal / Read first / Files to edit / Implement (numbered rules) /
Expected result (real values) / Check command / Out of scope / Done when
```
