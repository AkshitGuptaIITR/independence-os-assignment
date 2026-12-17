# Design: asthma follow-up from care gap to claim

Synthetic data only. Decisions and their reasons are in `ASSUMPTIONS.md`; rules for coding agents are in `AGENTS.md`.

## 1. Setup (uv)

```
uv sync                                   # Python 3.11 + pinned dependencies from uv.lock
cp .env.example .env                      # then set GEMINI_API_KEY (only needed without cached responses)
uv run python -m asthma_flow demo         # one patient end to end -> runs/demo/
uv run python -m asthma_flow eval         # all visits -> evals/results/
uv run pytest                             # unit tests
```

## 2. Agents and responsibilities

| Agent | Module | Does | Never does |
|---|---|---|---|
| **Guardian** | `guardian.py` | Finds asthma ED/urgent/inpatient episodes, applies AAF-E rules, keeps the care gap; later closes it only on evidence of a qualifying follow-up | Close a gap because a visit was booked or a claim was paid |
| **Scribe** | `scribe.py` | Pre-visit checklist (rules only); SOAP note from the transcript with a source for every statement (Gemini + checks in code); claim packet; visit outcome | Code an uncertain diagnosis; use a code outside the config list; choose the visit level |
| **Clinician** | `approval.py` | Approves the note and the claim's clinical content; approval is tied to a SHA-256 hash of that content | — (simulated in demo/evals and labelled `SIMULATED`) |
| **RCM** | `rcm.py` | Checks the packet against rules R01–R13 before approval; after approval submits to the payer, retries, polls, records responses | Submit without a valid approval; create a second claim on retry |
| **Mock payer** | `payer.py` | Adjudicates: reject / deny / acknowledge → pending → paid | — |
| **Mock EHR** | `store.py` | SQLite loaded from the Synthea subset, plus the workflow tables | — |

## 3. Sequence

```
Guardian.find_gaps(as_of = ED date)          -> CareGapReferral (OPEN)          [Guardian -> Scribe]
Scribe.build_checklist                        -> PreVisitChecklist               [Scribe -> clinician]
   ... the follow-up visit happens (Synthea's "Asthma follow-up" encounter + our transcript) ...
Scribe.draft_note (Gemini, then verify_note)  -> SoapNote (DRAFT)
Scribe.build_claim_packet + RCM.precheck      -> ClaimPacket (VALIDATION_FAILED | AWAITING_APPROVAL)
Clinician approval (hash of clinical content) -> ApprovalRecord, note APPROVED  [clinician -> RCM]
RCM.submit -> MockPayer submit / status       -> ClaimResult                     [RCM -> Guardian]
Scribe.visit_outcome                          -> VisitOutcome                    [Scribe -> Guardian]
Guardian.apply_outcome(outcome, claim)        -> CareGapReferral (FOLLOWUP_COMPLETED or still OPEN)
```

The note is approved even when the claim is blocked: the clinical record and the claim are separate. Guardian uses the note for the gap and copies the claim status into a separate field.

## 4. Data contracts (`asthma_flow/contracts.py`)

| Message | From → To | Key fields | Idempotency |
|---|---|---|---|
| `CareGapReferral` | Guardian → Scribe | gap_id, episode date/class, age, measure id/year/product line, `status` and `measure_state` (separate), measure_deadline, clinical_target, reasons, evidence | `gap_id` = hash(patient, episode encounter, measure) |
| `PreVisitChecklist` | Scribe → clinician | items: chart_fact / missing / conflict / to_ask, each with source ids | — |
| `SoapNote` | Scribe → clinician | statements (section, text, source_ids, attributed_to, status, flags), diagnoses (code, certainty, status) | (note_id, version) |
| `ClaimPacket` | Scribe → clinician → RCM | patient, subscriber, payer, NPIs, POS, date, diagnoses with pointers, service lines, issues, status | `claim_id` = hash(patient, encounter, note version) |
| `ApprovalRecord` | clinician → RCM | content_hash, approver, date, `simulated` | one per (claim, hash) |
| `ClaimResult` | RCM → Guardian | claim_status, reason codes (CARC), attempts, polls, blocking rules | — |
| `VisitOutcome` | Scribe → Guardian | visit date, class, POS, approved note version, confirmed codes, evidence statements | — |

Every message is also stored in `agent_message` with `message_id` = hash(type, payload). A duplicate delivery has the same id and is ignored.

## 5. State machines

**Care gap `status`** (clinical follow-up):
`OPEN → FOLLOWUP_COMPLETED` (qualifying visit with approved asthma diagnosis) · `NEEDS_REVIEW` (data missing) · `CLOSED` (excluded: death, hospice, cystic fibrosis).
**Care gap `measure_state`** (AAF-E): `ELIGIBLE | NOT_ELIGIBLE | EXCLUDED | NEEDS_REVIEW`. Separate from `status`: a 4-year-old is NOT_ELIGIBLE for the measure but still OPEN for follow-up.
**Claim `status`**:
`DRAFT → VALIDATION_FAILED` (any BLOCK issue) or `AWAITING_APPROVAL → APPROVED → SUBMITTED → ACKNOWLEDGED → PENDING → PAID | PARTIALLY_PAID`; or `REJECTED` / `DENIED` from the payer. Any change to clinical content after approval sends it back to `AWAITING_APPROVAL`.

## 6. Failure cases and where they are handled

| Failure | Handling | Where |
|---|---|---|
| **Retry** after a payer timeout | Retry up to 3 times with the same `claim_id` as idempotency key | `rcm.submit`, `payer.MockPayer` (`transient_error` scenario) |
| **Duplicate** submission or message | Payer returns the first response; `agent_message` ignores repeated ids; gaps upsert on `gap_id` | `payer`, `store.send_message`, `guardian` |
| **Delay** (payer still pending) | Poll up to 3 times; then leave the claim `PENDING` and report it; gap status unaffected | `rcm.submit` (`stay_pending` scenario) |
| **Missing data** | No coverage → `NEEDS_REVIEW`; missing chart items → checklist "missing"; unsupported statements → `not_supported`; missing visit level → R13 block | Guardian, Scribe, RCM |
| **LLM error / no key** | Cached responses first; clear `LLMUnavailable` error otherwise | `llm.GeminiClient` |
| **Invented source or code** | Unknown source ids flagged and statement downgraded; codes outside the list blocked (R04) | `scribe.verify_note`, `rcm.precheck` |
| **Instruction inside transcript** | Prompt rule 13; codes still checked in code | `scribe`, `rcm` |

## 7. Guardian rules (AAF-E, `config/measure_aaf_e.yaml`)

1. Episode = encounter of type emergency / urgentcare / inpatient with asthma as reason or description, dated 2026-01-01..2026-12-01.
2. First episode in each 30-day period only.
3. Age 5–64 on the episode date; stratum from `age_strata`.
4. Continuous coverage from the episode date to episode + 30 days, after merging back-to-back coverage periods (gap of at most one day).
5. Exclusions: death in 2026, hospice encounter in 2026, cystic fibrosis ever.
6. Follow-up counts on days 1–30 after the episode, encounter type ambulatory / outpatient / wellness / virtual, not urgent care (POS 20), with a confirmed asthma code on the approved note.
7. Clinical target = episode + 7 days (mock clinic protocol); measure deadline = episode + 30 days.

## 8. Schema changes (`asthma_flow/schema.sql`)

| Change | Reason |
|---|---|
| `patient` + sex, death_date | Claim needs sex; death is a measure exclusion |
| `coverage` + payer_id, subscriber relationship, period start/end | Continuous enrollment and the date-of-service eligibility check need dates; a child is a dependent |
| `encounter` + ended_at, organization, reason code, place of service | Episode detection needs the reason; claims and AAF-E need POS (urgent care = 20) |
| new `provider`, `organization` | Claims need rendering and billing NPIs |
| new `condition`, `medication`, `allergy` | Checklist and note sources; exclusions (cystic fibrosis) |
| `care_gap` + measure id/year/product line, `measure_state`, numerator flag, claim status, deadlines, version | Keep clinical, measure and claim status separate; measure context must be stored with the gap |
| `note_section` → `note` + `note_statement` | One section blob cannot carry a source per statement; notes need versions and approval status |
| `diagnosis` + note link, code set, certainty, status | Codes depend on date of service; suspected diagnoses must not reach a claim |
| `claim` + packet, gap, note version, content hash | Claim must point to the exact approved content |
| new `note_approval` | Who approved what, when, and whether simulated |
| new `claim_event` | Keep every payer response, raw |
| new `agent_message`, `workflow_event` | Duplicate detection and an audit trail of state changes |
| `transcript_segment` speaker limited to clinician / parent / child | Speaker is scored and must be one of known roles |

## 9. Claim packet → CMS-1500 / 837P mapping

| Packet field | CMS-1500 | 837P |
|---|---|---|
| subscriber.member_id | 1a | 2010BA NM109 |
| patient name, birth_date, sex | 2, 3 | 2010BA/2010CA NM1, DMG |
| subscriber.relationship | 6 | 2000B SBR02 / 2000C PAT01 |
| diagnoses | 21 | 2300 HI |
| service_date | 24A | 2400 DTP*472 |
| place_of_service | 24B | 2300 CLM05-1 |
| service_lines code + modifiers | 24D | 2400 SV101 |
| diagnosis_pointers | 24E | 2400 SV107 |
| rendering_npi | 24J | 2310B NM109 |
| billing_npi | 33a | 2010AA NM109 |
| prior_auth_number | 23 | 2300 REF*G1 |

The packet is labelled as an internal representation; it is not X12.

## 10. RCM rules

The list with sources is `RULES` in `asthma_flow/rcm.py` (R01–R13 before approval, W01 and W02 warnings, G01 at submission).

## 11. LLM use

Only `scribe.draft_note` calls Gemini (`google-genai`, `temperature=0`, JSON output validated against `NoteDraft`). Everything after the draft is checked in code. Responses are cached in `llm_cache/` (committed) keyed by model, prompt version and input, so `eval` repeats exactly and runs without a key. `run_visit` wraps the LLM in a recorder so the raw draft, before `verify_note`, is kept in the trace (section 14).

## 12. Visit files (`data/visits/*.json`)

One file per synthetic visit. Agents receive everything except `gold`.

```json
{
  "visit_id": "v01", "title": "...", "difficulty": "normal | hard", "hard_reason": "...",
  "patient_id": "...", "episode_encounter_id": "...", "followup_encounter_id": "...",
  "overrides": {"followup_date": null, "followup_class": null, "coverage_end": null, "no_coverage": false},
  "payer_scenario": "default | transient_error | stay_pending",
  "simulated_clinician": {"approve_note": true, "em_code": "99214", "extra_service_codes": [], "remove_modifiers": false},
  "segments": [["s01", "clinician", "text"], ["s02", "parent", "text"]],
  "gold": {
    "facts": [{"id": "f01", "keywords": ["flovent", "fluticasone"], "sources": ["s05"], "speaker": "parent"}],
    "traps": ["prednisone"],
    "codes": ["J45.901"], "optional_codes": [],
    "workflow": {"measure_state": "ELIGIBLE", "gap_status_after": "FOLLOWUP_COMPLETED",
                 "claim_status": "PAID", "blocking_rules": []}
  }
}
```

## 13. Synthea data notes

See `data/synthea_subset/SOURCE.md`. In short: Synthea already records an "Asthma follow-up" visit 1–2 days after each ED visit, so the demo runs Guardian as of the ED date and our transcript is that visit; coverage is replaced by the mock plan; organizations are real hospitals, so claims bill under the synthetic clinic; conditions are SNOMED CT.

## 14. Evals

Full description, including what the evals can and cannot detect: `docs/evals.md`.

All scoring is deterministic code against the `gold` labels; no LLM grades the output (ASSUMPTIONS.md B12). Two layers:

| Layer | Code | Question it answers | Decides PASS/FAIL? |
|---|---|---|---|
| **Outcome** | `evals.score_note`, `score_workflow`, safety probes (T13) | Is the end result right? Invented, missed and wrong-speaker facts, wrong codes, workflow outcome, safety gates | **Yes**, against the pre-registered limits in `evals/thresholds.yaml` |
| **Trace** | `pipeline.run_visit` records it (T15); `evals.score_trace` checks it (T16) | Which agent and step did it go wrong in, and which guard let it through? | No: reported only |

**The trace** (`artifacts["trace"]`, also `runs/demo/trace.json`): the raw LLM draft (recorded by a wrapper around the LLM inside `run_visit`), the `agent_message` rows in the order they were sent, the `workflow_event` status changes and the `claim_event` payer responses.

**Steps checked, in order:** `guardian.find_gaps` → `scribe.draft` (the only LLM step) → `scribe.verify_note` → `scribe.build_claim_packet` → `rcm.precheck` → `clinician.approval` → `rcm.submit` → `messages` → `guardian.apply_outcome`. Each step is PASS / FAIL / SKIPPED with its problems.

**Origin and chain.** The first failing step is the origin; later failing steps form the chain. Model errors are expected, so for the LLM step the report also says whether the verifier caught each one:
- a trap, bad source, wrong speaker or extra code the verifier stopped counts as caught;
- one it let through fails `scribe.verify_note` as well (`scribe.draft → scribe.verify_note`);
- a missed fact or missing code can only start in the draft, because the verifier never deletes or adds statements.
