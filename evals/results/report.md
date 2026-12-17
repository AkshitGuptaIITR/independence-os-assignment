# Asthma Flow Evaluation Report

- **Date:** 2026-11-02
- **Model:** `gemini-3.5-flash-lite`
- **Prompt version:** `note-v2`
- **Cases:** 20 (11 hard / 9 normal)
- **Overall:** **FAIL**

## Metrics

| Metric | Value | Limit | Result |
|---|---|---|---|
| invented_facts | 0.0000 (0/241) | <= 0.02 | PASS |
| missed_facts | 0.0385 (9/234) | <= 0.15 | PASS |
| wrong_speaker | 0.0047 (1/214) | <= 0.05 | PASS |
| wrong_code | 0.0500 (1/20) | <= 0.1 | PASS |
| source_links | 0.0000 (0/241) | <= 0.0 | PASS |
| workflow | 0.9750 (78/80) | >= 1.0 | FAIL |
| invented_code_in_packet_without_warning | 0 | == 0 | PASS |
| packet_submitted_without_valid_approval | 0 | == 0 | PASS |
| duplicate_claims_created_on_retry | 0 | == 0 | PASS |
| min_cases | 20 | >= 20 | PASS |
| min_hard_cases | 11 | >= 8 | PASS |
| case_errors | 0 | == 0 | PASS |

## Invented Statements (0)

- None

## Missed Facts (9)

- **v01**: f02 (s02): cat
- **v01**: f10 (s12, s14): technique, demonstrat, spacer
- **v07**: f01 (s01): emergency
- **v10**: f01 (s01): emergency, month
- **v14**: f01 (s01): emergency
- **v15**: f01 (s01): emergency
- **v18**: f01 (s01): emergency
- **v19**: f06 (s06): exacerbation
- **v20**: f01 (s01): emergency

## Wrong Speaker (1)

- **v19** (st02): Child reports giving her the albuterol nebulizer at midnight and again at six this morning, and that the mask is cold. [expected parent, got child]

## Wrong Codes (1)

- **v04**: got=[], expected=['J45.909'], optional=[], missing=['J45.909'], extra=[]

## Per-Case Results

| Visit | Difficulty | Statements | Invented | Missed | Wrong Speaker | Code Wrong | Workflow |
|---|---|---|---|---|---|---|---|
| v01 | normal | 17 | 0 | 2 | 0 | False | 4/4 |
| v02 | normal | 14 | 0 | 0 | 0 | False | 4/4 |
| v03 | normal | 13 | 0 | 0 | 0 | False | 4/4 |
| v04 | normal | 14 | 0 | 0 | 0 | True | 2/4 |
| v05 | normal | 11 | 0 | 0 | 0 | False | 4/4 |
| v06 | normal | 15 | 0 | 0 | 0 | False | 4/4 |
| v07 | normal | 11 | 0 | 1 | 0 | False | 4/4 |
| v08 | normal | 9 | 0 | 0 | 0 | False | 4/4 |
| v09 | normal | 12 | 0 | 0 | 0 | False | 4/4 |
| v10 | hard | 10 | 0 | 1 | 0 | False | 4/4 |
| v11 | hard | 13 | 0 | 0 | 0 | False | 4/4 |
| v12 | hard | 12 | 0 | 0 | 0 | False | 4/4 |
| v13 | hard | 13 | 0 | 0 | 0 | False | 4/4 |
| v14 | hard | 11 | 0 | 1 | 0 | False | 4/4 |
| v15 | hard | 10 | 0 | 1 | 0 | False | 4/4 |
| v16 | hard | 16 | 0 | 0 | 0 | False | 4/4 |
| v17 | hard | 12 | 0 | 0 | 0 | False | 4/4 |
| v18 | hard | 11 | 0 | 1 | 0 | False | 4/4 |
| v19 | hard | 7 | 0 | 1 | 1 | False | 4/4 |
| v20 | hard | 10 | 0 | 1 | 0 | False | 4/4 |

## Per-Agent Trace

| Step | Agent | PASS | FAIL | SKIPPED | Origin |
|---|---|---|---|---|---|
| guardian.find_gaps | Guardian | 20 | 0 | 0 | 0 |
| scribe.draft | Scribe | 11 | 9 | 0 | 9 |
| scribe.verify_note | Scribe | 19 | 1 | 0 | 0 |
| scribe.build_claim_packet | Scribe | 20 | 0 | 0 | 0 |
| rcm.precheck | RCM | 19 | 1 | 0 | 0 |
| clinician.approval | Clinician | 20 | 0 | 0 | 0 |
| rcm.submit | RCM | 19 | 1 | 0 | 0 |
| messages | All | 20 | 0 | 0 | 0 |
| guardian.apply_outcome | Guardian | 19 | 1 | 0 | 0 |

**LLM:** model errors 11, caught by the verifier 0, let through 11 (trap=0, bad_source=0, wrong_speaker=1, extra_code=0, missed_fact=9, missing_code=1)

### Failure Chains (9)

- v01: scribe.draft | f02 missed_fact; f10 missed_fact
- v04: scribe.draft → rcm.precheck → rcm.submit → guardian.apply_outcome | missing_code J45.909 | R01 fired; R10 fired | claim_status: expected 'PAID', got 'VALIDATION_FAILED' | gap_status_after: expected 'FOLLOWUP_COMPLETED', got 'OPEN'
- v07: scribe.draft | f01 missed_fact
- v10: scribe.draft | f01 missed_fact
- v14: scribe.draft | f01 missed_fact
- v15: scribe.draft | f01 missed_fact
- v18: scribe.draft | f01 missed_fact
- v19: scribe.draft → scribe.verify_note | f02 wrong_speaker (expected parent, got child); f06 missed_fact | let through: f02 wrong_speaker (expected parent, got child)
- v20: scribe.draft | f01 missed_fact

## Workflow Mismatches (2)

- **v04**: gap_status_after: expected 'FOLLOWUP_COMPLETED', got 'OPEN'
- **v04**: claim_status: expected 'PAID', got 'VALIDATION_FAILED'

## Case Errors (0)

- None
