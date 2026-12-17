# Task cards

Small, ordered tasks for the coding agent (Antigravity). Claude writes and reviews the cards; the user runs them and commits.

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
| T01 | CLI entry point and test setup | — | todo |
| T02 | Store: load the Synthea subset into SQLite | T01 | todo |
| T03 | Guardian: find care gaps (AAF-E) | T02 | todo |
| T04 | Scribe: chart facts and pre-visit checklist | T03 | todo |
| T05 | Gemini client with response cache | T01 | todo |
| T06 | Scribe: note draft and verifier | T04, T05 | todo |
| T07 | Claim packet and approval hash | T06 | todo |
| T08 | RCM: rule checks before approval | T07 | todo |
| T09 | Mock payer and submission (retry, duplicates, delay) | T08 | todo |
| T10 | Visit outcome and Guardian gap update | T09 | todo |
| C1 | Demo visit file `data/visits/v01_demo_37d59dbe.json` | — | written, awaiting user review |
| T12 | Visit loader, overrides, transcript loading | C1 | todo |
| T11 | Pipeline and `demo` command | T10, T12 | todo |
| C2 | Visits v02–v20 with gold labels (8+ hard) | C1 | written (11 hard), awaiting user review |
| T13 | Eval runner and generated report | T11, C2 | todo |
| T15 | Capture the trace of each visit | T11 | todo |
| T16 | Check each agent's trace and find where a failure started | T13, T15 | todo |
| T14 | README and the 15-minute fresh-clone check | T16 | todo |
| C3 | Research note, design doc review, eval report analysis | T16 | Claude + user |
| T17 | W02: warn at approval when the assessment mentions asthma but no asthma diagnosis | C3 | todo |
| T18 | Prompt note-v3 (resolved exacerbation → J45.909) and a fresh eval run | T17 | todo |

## Card template

```
Goal / Read first / Files to edit / Implement (numbered rules) /
Expected result (real values) / Check command / Out of scope / Done when
```
