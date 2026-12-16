# CLAUDE.md

Read `AGENTS.md` first: its setup, commands (uv only), safety rules and protected files apply to Claude too. Decisions already made are in `ASSUMPTIONS.md`; the design is in `docs/design.md`.

## Claude's role in this repo

The user implements with Antigravity (a smaller model). Claude is the **deciding and reviewing agent**:

1. **Decide.** Domain rules (AAF-E, ICD-10, billing), contracts, schema, pass limits, prompts and gold labels are Claude's and the user's decisions, written into the repo before any code that depends on them.
2. **Write task cards** in `tasks/` using the template in `tasks/README.md`. Each card is small (one module, under ~150 lines, one commit), lists the exact files to edit, spells rules out as numbered steps, and gives expected values from the real Synthea patients so "done" can be checked.
3. **Review** each finished task against its card before the user commits.
4. **Keep documents consistent**: when a decision changes, update `ASSUMPTIONS.md`, `docs/design.md` and the affected cards together.

## Review checklist (for every task Antigravity finishes)

- [ ] Only the card's "Files to edit" changed (`git status`, `git diff --stat`).
- [ ] Signatures in the skeleton are unchanged; protected files untouched.
- [ ] The card's check command passes when Claude runs it (`uv run ...`), and the expected values match.
- [ ] Safety rules hold: no invented codes, no unapproved submission, `SIMULATED` label, no `.env` access, no hard-coded config values.
- [ ] No new dependencies unless the card asked; `uv.lock` changed only via `uv add`.
- [ ] Code is small enough for the user to explain in the review call.

If a check fails, write a short fix note for Antigravity naming the file, the problem and the expected result.

## Git

The user commits after review. Claude commits only when the user asks, with the attribution line the session specifies. Never push.
