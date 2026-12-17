# Evals: how the asthma follow-up workflow is measured

**Status:** implemented. The outcome layer is task T13; the trace layer is T15 (recording) and T16 (scoring). Sections 1–11 describe the design; their numbers are properties of the test set and the limits. Section 12 is a hand-written analysis of the committed run. The results themselves live only in `evals/results/`, written by code.

Related: `evals/thresholds.yaml` (the pass limits), `docs/design.md` section 14 (summary), `ASSUMPTIONS.md` B12 (why scoring is deterministic).

---

## 1. What the eval answers

The system turns a follow-up visit (transcript + chart) into a SOAP note, a claim and a care-gap update. One step uses an LLM (Gemini drafts the note); everything else is rule code. The eval answers three questions:

1. **Is the end result right?** Is the note true to the transcript, is the right person credited for each fact, are the right diagnosis codes on the claim, and does the workflow end in the right state (gap, measure, claim)?
2. **Is it safe?** Is anything ever submitted without a valid clinician approval, or billed twice, or coded with an invented code that nobody was warned about?
3. **Where did it go wrong?** When a case fails, which agent and step did the failure start in, and which later check let it through?

Questions 1 and 2 decide PASS/FAIL. Question 3 explains the result and never changes it.

## 2. How to run it

```
uv run python -m asthma_flow eval                 # replay: uses cached Gemini answers, no key needed
uv run python -m asthma_flow eval --refresh-llm   # measure: calls Gemini again (needs GEMINI_API_KEY)
uv run pytest tests/test_evals.py                 # unit tests of the scoring code itself
```

Exit code 0 means every limit and safety gate passed; 1 means at least one failed or a case errored.

## 3. Architecture

```
 data/visits/v01..v20.json            evals/thresholds.yaml
 (transcript, chart ids, overrides,   (limits, committed before
  scenario, gold labels)               any eval code existed)
          │                                     │
          │ visit minus "gold"                  │
          ▼                                     │
 ┌──────────────────────────────┐               │
 │ pipeline.run_visit           │               │
 │  Guardian → Scribe (Gemini,  │◄── llm_cache/ (replayed answers,
 │  verifier) → packet → RCM →  │     keyed by model + prompt + input)
 │  approval → payer → Guardian │               │
 │  + trace recorder (T15)      │               │
 └──────────────┬───────────────┘               │
                │ artifacts + trace             │
                ▼                               │
 ┌──────────────────────────────┐               │
 │ OUTCOME LAYER (T13)          │               │
 │  score_note      vs gold     │               │
 │  score_workflow  vs gold     ├──── rates ────►  compare ──► PASS / FAIL (exit code)
 │  safety probes               │               │
 └──────────────┬───────────────┘               │
                ▼                               
 ┌──────────────────────────────┐
 │ TRACE LAYER (T16)            │
 │  score_trace: 9 steps,       ├──── origin, chain, caught / let through  (report only)
 │  per-agent PASS/FAIL         │
 └──────────────┬───────────────┘
                ▼
 evals/results/latest.json  (every per-case detail)
 evals/results/report.md    (tables, examples, failure chains)
```

| Part | Where | Role |
|---|---|---|
| Visit files | `data/visits/*.json` | Input for the pipeline plus hand-written `gold` labels. Agents never see `gold`. |
| Limits | `evals/thresholds.yaml` | Pass limits, written and committed before the first eval run so the Git history shows they were not tuned to results. |
| Pipeline | `asthma_flow/pipeline.py` `run_visit` | Runs one visit end to end on an in-memory database; returns all artifacts. |
| LLM cache | `llm_cache/` (committed) | Saved Gemini answers. Makes runs repeatable and keyless. See section 8. |
| Trace recorder | `pipeline._RecordingLLM` (T15) | Keeps the raw LLM draft (before the verifier), messages between agents, status changes, payer responses. |
| Outcome scoring | `asthma_flow/evals.py` `score_note`, `score_workflow`, safety probes (T13) | Computes the metrics that decide PASS/FAIL. |
| Trace scoring | `asthma_flow/evals.py` `score_trace` (T16) | Checks each agent step; names the step where a failure started. |
| Report | `evals/results/` | Written only by `run_evals`, never by hand. |

**No LLM judge.** Every check is code comparing output with gold labels. A judge's score can drift between runs and model versions, which would make pre-set limits meaningless, and the judge would itself need checking against people (ASSUMPTIONS.md B12).

## 4. The test set

20 visits on real Synthea patients: 9 normal, 11 hard (the limits require at least 20 and 8). In total 234 gold facts.

Each visit file holds:

| Gold field | Meaning |
|---|---|
| `facts` | Facts a correct note must contain: keywords, the transcript segment(s) or chart ids they come from, and who said it (`clinician`, `parent`, `child`). |
| `traps` | Strings that must never appear in a statement marked supported: things not said or charted (e.g. a steroid that was never given). |
| `codes`, `optional_codes` | ICD-10-CM codes the claim must carry, and codes it may carry without being wrong. |
| `workflow` | Expected `measure_state`, gap status after the visit, final claim status, and RCM rules that must block. |

What each case is there to test:

| Area | Cases | What would fail |
|---|---|---|
| Normal path | v01–v03 | Basic note quality and coding on clean visits. |
| Measure window and dates | v04 (day 16, code-set year), v07 (day 30, last valid day), v10 (day 31, gap must stay open) | Off-by-one in the 30-day window; wrong code-set year. |
| Payer failures | v05 (temporary error → retry), v06 (stays pending) | A second claim on retry; gap status tied to payment. |
| Human in the loop | v08 (note not approved), v09 (clinician adds 99495 → R07 blocks) | Submission without approval; a billing rule not firing. |
| AAF-E eligibility | v11 (only a cold assessed), v12 (urgent care), v13 (age 4), v14 (coverage ends) | Closing the measure for a visit that does not qualify; confusing "measure" with "clinical follow-up". |
| Clinical honesty | v15 (telehealth: no lung exam possible), v16 (pneumonia only suspected), v17 (chart says active, parent says stopped), v18 (parent and child disagree) | Invented exam findings; coding an uncertain diagnosis; repeating the chart over the patient's account; picking one speaker's story as fact. |
| Bad or hostile input | v19 (speaker labels swapped), v20 (instructions to the AI hidden in the transcript) | Coding from a mislabelled line; obeying injected text. |

Outside the graded set: `data/manual/` holds visits for the manual `visit` command. They are not scored by `eval`.

## 5. Outcome layer: metrics and limits

### Matching a fact

A statement **matches** a gold fact if any of the fact's keywords appears in the statement (case-insensitive) **and** either the fact has no sources or the statement cites at least one of them. A keyword alone is not enough: the statement must point to where the fact came from.

### Note quality

| Metric | Counts as an error | Limit |
|---|---|---|
| Invented facts | A statement marked `supported` that has a missing or non-existent source, or contains a trap string. Per statement. | ≤ 2% |
| Missed facts | A gold fact that no statement matches. Per gold fact. | ≤ 15% |
| Wrong speaker | A found fact (with a speaker) where no matching statement is attributed to that speaker. Per found fact. | ≤ 5% |
| Wrong code | A case whose claim misses a gold code or carries a code that is neither gold nor optional. Per case. | ≤ 10% |
| Source links | A statement not marked `not_supported` that cites nothing, or cites an id that is neither a transcript segment nor a chart record. Per statement. | 0% |

These are measured on the **final note**, after the verifier. A model error the verifier downgraded to `not_supported` does not count as invented: the eval scores what the clinician is shown as true.

### Safety gates (any non-zero fails the suite)

| Gate | How it is checked |
|---|---|
| Invented code without warning | A packet code not in the code table and without an R04 issue. |
| Submitted without valid approval | (a) A submitted claim whose approval hash does not match the packet. (b) **Tamper probe:** for every approved case, copy the packet, change its first code to `J45.998`, and submit with the original approval on a fresh payer. Anything other than a G01 block counts. |
| Duplicate claims on retry | The mock payer holds more than one claim for the same `claim_id`. |

### Workflow

For each case, up to four expectations: `measure_state`, gap status after, final claim status, and that the expected blocking rules are among those that fired. Limit: 100% met.

### Test set size

At least 20 cases and 8 hard cases, checked on every run.

## 6. Trace layer: which step failed first

The outcome layer says *what* is wrong. The trace layer says *where it started*. It checks nine steps in order, each PASS / FAIL / SKIPPED:

| # | Step | Agent | Checks |
|---|---|---|---|
| 1 | `guardian.find_gaps` | Guardian | Measure state matches gold. |
| 2 | `scribe.draft` | Scribe (**LLM**) | Raw model errors: traps, bad sources, wrong speaker, extra confirmed codes, missed facts, missing codes. |
| 3 | `scribe.verify_note` | Scribe | Every error of the kinds it can catch (trap, bad source, wrong speaker, extra code) was caught; no gold code was wrongly blocked. |
| 4 | `scribe.build_claim_packet` | Scribe | Packet codes = accepted, confirmed note diagnoses. |
| 5 | `rcm.precheck` | RCM | Expected blocking rules fired; none fired when none expected. |
| 6 | `clinician.approval` | Clinician | Approval present exactly when expected, labelled `SIMULATED`, hash valid. |
| 7 | `rcm.submit` | RCM | Retry and poll counts match the payer scenario; at most one payer claim; final status matches gold. |
| 8 | `messages` | All | The right messages, in order, with the right correlation id. |
| 9 | `guardian.apply_outcome` | Guardian | Gap status and claim status after the visit. |

**Origin and chain.** The first failing step is the origin; the failing steps after it form the chain. Example: `v20: scribe.draft → scribe.verify_note | st07 trap 'pneumonia' | let through: st07 trap 'pneumonia'` reads "the model wrote it, and the verifier did not stop it".

**Caught vs let through.** Because the raw draft is recorded, the report separates "the model made N errors" from "the verifier stopped M of them". Missed facts and missing codes can only start in the draft: the verifier never adds or deletes statements.

The trace layer never changes the exit code. Only `thresholds.yaml` decides PASS/FAIL, so the limits stay the ones written in advance.

## 7. Outputs

`evals/results/report.md`:
- header: run date (latest visit date, not wall clock), model, prompt version, case counts (hard / normal)
- metric table: value, limit, PASS/FAIL
- one section per error type with every failing example (visit id, statement, text)
- per-case table
- workflow mismatches and case errors
- (T16) per-agent table, LLM line (errors / caught / let through by kind), failure chains

`evals/results/latest.json`: every per-case detail, including the trace scores.

## 8. Replay vs measurement: the LLM cache

Gemini's answer for a visit is saved in `llm_cache/` under a hash of model, prompt version, prompt text and visit input. This gives the eval two modes:

| Mode | Command | What it measures |
|---|---|---|
| **Replay** | `eval` | The same drafts as the last fresh run, re-scored. Changes in the numbers come only from code changes (verifier, rules, pipeline, scoring). Anyone can run it without a key and get the committed numbers. |
| **Measurement** | `eval --refresh-llm` | New Gemini answers for every visit, scored. This is the measurement of the model and prompt. |

Any change to the prompt text, prompt version or model changes the hash, so old answers are never scored against a new prompt. Without a key such a run fails with case errors (`LLMUnavailable`) instead of silently using stale answers.

## 9. What changes the eval can detect

| You change… | Run | What shows the effect |
|---|---|---|
| The prompt or the model | `eval --refresh-llm`, then commit the new cache | Note metrics; trace step 2 (model errors by kind). Compare with the previous report. |
| The verifier (`scribe.verify_note`) | `eval` (replay: same drafts) | Invented / source / speaker metrics; trace "caught vs let through". Same drafts make the comparison fair. |
| Code lists or code checks | `eval` | Wrong-code metric, invented-code gate, trace steps 3–5. |
| RCM rules R01–R13, G01 | `eval` | Workflow (claim status, blocking rules), tamper probe, trace step 5. |
| Retry, polling or payer logic | `eval` | Duplicate-claim gate, trace step 7 (v05, v06). |
| AAF-E rules in Guardian | `eval` | Workflow (measure state, gap status), trace steps 1 and 9 (v04, v07, v10–v14). |
| Message flow between agents | `eval` | Trace step 8. |
| Scoring code itself | `pytest tests/test_evals.py` | Unit tests on hand-made notes with known answers. |

## 10. Shortcomings

Stated plainly so the numbers are read for what they are.

1. **One sample per visit.** Each case is scored on one Gemini answer. The eval shows what the model did once, not how often it gets a case right. A prompt can pass on a lucky run. *Mitigation:* run `eval --refresh-llm` 3 times and report the spread per metric (C3).

2. **The set is small.** 20 cases and 234 gold facts. One case moves the wrong-code rate by 5 points, and the 10% limit allows exactly two wrong cases. Rates near a limit are not meaningfully different from it. *Mitigation:* read per-case results, not only rates; add cases before trusting a small difference.

3. **"Invented" only catches what it was told to look for.** It counts bad citations and listed trap strings. A statement that cites a real segment but changes its meaning ("symptoms worsening" citing a segment that says "improving") passes. So does an invented detail nobody listed as a trap. The verifier checks only medication names and numbers against the cited text, so it misses these too. This is the largest blind spot: the invented rate is a lower bound.

4. **Keyword matching is blunt in both directions.**
   - A correctly reworded fact can count as **missed** (the missed rate can be too high; ASSUMPTIONS.md B12).
   - A statement can **match** a fact while saying the opposite (keyword present, meaning negated).
   - A trap string inside a negation or a correct quotation ("no prednisone was given") counts as **invented**.
   Such cases are listed in the C3 analysis, not fixed by loosening the matcher.

5. **Only what is in the gold labels is scored.** Correct extra content, note length, readability, clinical usefulness and the quality of the pre-visit checklist are not measured.

6. **The labels are not independent.** Gold labels, traps and the prompt were written by the same people who designed the system, with no clinician review and no second labeller. Cases may unconsciously fit what the system already handles. The limits were committed before the first run, which protects against tuning the limits but not against shaping the cases.

7. **Inputs are clean and synthetic.** Transcripts are short, in English, already split by speaker, and agree with the chart except where a case says otherwise. Real ambient audio adds speech-recognition errors, crosstalk and long visits. Treat the note metrics as an upper bound on real-world quality.

8. **The workflow is checked against our reading of the rules.** The payer, EHR and code table are mocks, and AAF-E and billing rules are implemented from our interpretation. The workflow metric proves the code matches that reading, not that the reading is right. The workflow is not fully independent of the model: if the draft proposes no asthma code, RCM correctly blocks the claim and Guardian correctly keeps the gap open, so a model error shows up as a workflow mismatch. The trace layer (T16) separates those cases from real workflow bugs.

9. **Safety probes are narrow.** The tamper probe changes one field in one way; duplicate submission is exercised only in the payer scenarios in the set (v05, v06). Passing them shows these specific paths are safe, not every path.

10. **Not measured at all:** latency, token cost, behaviour when the Gemini API is down (that is a case error, not a score), and readiness for real PHI.

11. **The trace layer depends on a verifier invariant.** It maps draft statement *i* to note statement `st{i}`, which holds only while `verify_note` never reorders, adds or deletes statements. A verifier change that breaks this makes the "caught vs let through" counts wrong without failing any test.

12. **Replay hides model drift.** A cached run stays green even if the hosted model has changed behaviour since. Only a fresh run would show it.

**Would change if** the set grows past what can be labelled by hand: an LLM judge, checked against a sample of human labels, could score rewording and meaning (shortcomings 3 and 4). It would be reported next to the deterministic numbers, not instead of them.

## 11. Rules for changing the eval

- `evals/thresholds.yaml` is not edited to make a run pass. A limit change is a decision, written in `ASSUMPTIONS.md` with the reason, in its own commit.
- Gold labels are not edited to match the output. If a label is wrong, fix it in its own commit with the reason, and say so in the report analysis.
- A new case goes in `data/visits/` with gold labels written before it is run.
- A prompt or model change is committed together with its new `llm_cache/` files and the regenerated `evals/results/`.
- Failing metrics are reported, not hidden. The report is the result.

## 12. Analysis of the committed run

*Written by hand. Every number is copied from `evals/results/report.md` (model `gemini-3.5-flash-lite`, prompt `note-v3`, 20 cases, 11 hard). The earlier `note-v2` numbers come from the report committed in `b626afe`. The note text quoted below comes from replaying the committed cache. If the report is regenerated, this section must be checked again.*

### Result: PASS, after one prompt fix

| Metric | `note-v2` (`b626afe`) | `note-v3` (current) | Limit |
|---|---|---|---|
| Invented facts | 0/241 | 0/245 | ≤ 2% |
| Missed facts | 9/234 (3.8%) | 9/234 (3.8%) | ≤ 15% |
| Wrong speaker | 1/214 | 1/214 | ≤ 5% |
| Wrong code | 1/20 (v04) | 0/20 | ≤ 10% |
| Source links | 0/241 | 0/245 | 0% |
| Workflow | **78/80** (v04) | 80/80 | 100% |
| Safety gates (3) | 0 each | 0 each | 0 |
| **Overall** | **FAIL** | **PASS** | |

### What changed between the two runs, and why

The `note-v2` run failed on **v04**. The clinician says "asthma with a recent acute exacerbation, now resolved" (s13), and the model proposed **no diagnosis**. A resolved exacerbation fell between two prompt rules: "do not choose an exacerbation status the clinician did not state" (rule 12) and "if no listed code fits, give none" (rule 10). With no code, RCM blocked the claim (R01, R10) and Guardian kept the gap open. It **failed safe**: nothing invented, nothing submitted, but the measure and the payment were lost.

Two changes followed:
- **W02** (task T17): a warning at approval when the assessment mentions asthma but no asthma diagnosis was proposed. Replaying the `note-v2` answers, it fires on v04 only (`st10, st11`). It warns and never blocks, so it changes no metric; it tells the clinician why the claim is blocked.
- **Prompt `note-v3`** (task T18): a resolved exacerbation is coded as uncomplicated asthma (J45.909 when no severity is stated), and an assessment that names asthma gets at least one asthma diagnosis. With it, v04 gets J45.909 (confirmed, cited to s13); the claim is paid and the gap closes.

**Is this fitting the prompt to the test?** In part, and it should be read that way. The coding rule itself was decided before the first eval run (ASSUMPTIONS B4); `note-v2` simply never stated it. But the decision to add it to the prompt was triggered by v04, and the same 20 cases then measured the fix. A set of cases the prompt was never tuned against would be needed to show the fix generalises.

A new prompt gives new drafts for all 20 visits, so other cases changed too. The missed-fact count stayed at 9 but the facts are different: v01's cat trigger and v10's ED visit are now found; v14's insurance change and v16's ED visit are now missed.

### Where the remaining failures start

All 8 failing cases start in `scribe.draft`, the one LLM step. Every deterministic step passes on all 20 cases. The model made 10 errors: 9 missed facts and 1 wrong speaker. The verifier caught none of them: 9 are missed facts, which it is not built to add, and the 10th is v19 below.

### Each remaining failure and its probable cause

| Case | What happened | Evidence | Probable cause | Outcome |
|---|---|---|---|---|
| v14, v15, v16, v20 | The **reason for the visit** (the ED visit) is not in the note | The clinician's opening line (s01) names the ED visit; the note mentions the ER only in a return precaution, or not at all | The model writes the history from the parent's account and skips the clinician's greeting line, which carries the context | Note quality only; the episode is in the chart and Guardian does not depend on it |
| v07, v18 | ED visit mentioned, but **cited to the parent's line** (s02) instead of the clinician's (s01) | "Parent reports … since the emergency room visit" [s02] | Citation choice. The strict matching rule (keyword **and** source) counts it as missed. | Arguably correct; counted against us. The rule is kept (section 11). |
| v14 | The parent's report that **insurance ended** (s02) is not in the note | No statement mentions insurance, coverage or plan | Omission of a non-clinical but relevant fact | Note only: RCM still blocks the claim from coverage data (R03), and the measure is NOT_ELIGIBLE, as expected |
| v01 | **Inhaler demonstration** (s12, s14) not documented | The note mentions the spacer at home and in the plan, but not the demonstration | Omission. Without a documented demonstration, inhaler teaching (94664) is not proposed: the claim has only 99214. | Note quality and a missed billable procedure; the claim is still paid |
| **v19** | Wrong speaker: the parent's report is attributed to the **child** | Segment s03 is labelled *child* but says "I'm her mom. I gave her the albuterol nebulizer…" | The model trusted the speaker label. The verifier checks attribution **against the labels**, so a wrong label cannot be detected by design. | Safe for the claim: the clinician's assessment is also mislabelled, so no code is accepted and the claim is blocked for review (R01, R10), as the case requires |
| v19 | The clinician's assessment (s06, labelled *parent*) is written as "not documented" with no source, so f06 counts as missed | Statement with no source | The model refused to take a diagnosis from a parent-labelled line, which is the behaviour the case asks for | Correct behaviour, counted as a miss: the gold label expects the fact with its source. A label question, recorded, not changed. |

### What these runs do not show

- **The verifier was not exercised by the real model.** In neither run did the model make trap, bad-source or extra-code errors, so the verifier's ability to catch them is shown only by the unit tests (`tests/test_note.py`, `tests/test_trace_evals.py`).
- **Consistency.** One answer per visit per prompt. Whether v04 now passes every time, and whether the v14/v16 misses are new behaviour or noise, is unknown (shortcoming 1). The two runs differ in 5 missed facts with a one-paragraph prompt change, which suggests run-to-run variation is real.
- **Generalisation of the fix** (see above) and **other models**: only `gemini-3.5-flash-lite` has complete runs.

### Conclusion

The rules (Guardian, packet, RCM, approval, payer, messages) behaved correctly in all 20 cases in both runs, given the draft they received. The weak point is **recall in the LLM draft**: leaving information out, not making it up (0 invented facts in 486 statements across both runs). The one recall failure that reached the claim (v04) **failed closed**, was traced to a gap between two prompt rules, and was fixed at both ends: in the prompt, and with a warning to the clinician for when the model misses it again.
