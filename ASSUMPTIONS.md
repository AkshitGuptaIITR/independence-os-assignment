# Assumptions and open questions

The task brief leaves several decisions open. Rather than block on answers, we made each decision ourselves and wrote it down here before building. Where we could, we made it a setting, not a hard-coded rule.

This file is the single list of assumptions. The research note, design document and README link here instead of repeating them.

Each entry gives the **decision**, **why** we made it, **what the system does** because of it, and **what would change it**.

Last updated: 2026-12-17

## Summary

| ID | Topic | Assumption |
|---|---|---|
| A1 | Payer and product line | One mock ACA Marketplace (Exchange) plan. The quality measure follows the CMS QRS specification for that product line. |
| A2 | US state | No state-specific rules. Synthea's default state (Massachusetts) is used only for addresses. |
| A3 | Clinician approval | A separate CLI approval step, tied to a hash of the exact approved content. |
| A4 | Hosted LLM | Allowed, because every input is synthetic. Responses are cached so results can be repeated. |
| A5 | Claim format | An internal JSON claim packet mapped to CMS-1500 / 837P fields. It is not an X12 transaction. |
| B1–B12 | Scope and domain | Measure and year, patient, code sets, payer rules, transcripts, providers, dates and how evals are scored (see section B). |

---

## A. Decisions we would normally have asked about

### A1. Payer and product line

**Decision.** The demo child is a dependent on a parent's mock plan, *Demo Marketplace Plan* (payer ID `MOCK-QHP-01`). The product line is **Exchange** (a qualified health plan sold on the ACA Marketplace). The parent is the subscriber, and the child's relationship to the subscriber is *child*.

**Why.**
- CMS publishes the AAF-E specification for this product line free of charge (the 2027 QRS Measure Technical Specifications, measurement year 2026). That lets every Guardian rule cite a primary source. NCQA's HEDIS specification is a paid publication.
- One payer profile is enough to show the full path within 72 hours.

**Trade-off.** Medicaid and CHIP cover a large share of US children, so a real clinic would often bill Medicaid managed care for this case. That would bring in EPSDT, Medicaid NCCI edits and state rules, none of which we model. AAF-E is also moving into Medicaid: some state programs already use it for measurement year 2026, and the Core Set workgroup has recommended it for the 2028 Child Core Set (see B1). A Medicaid profile is the most likely next payer to add.

**What the system does.**
- The payer, product line and payer rules are configuration, not code. A Medicaid profile can be added as a new config file.
- Guardian stores the measure ID, specification version, product line and measurement year on every care gap.
- Synthea assigns its own payers, and some carry real insurer names. We replace the demo patients' coverage with the mock plan, so mock rules are never attributed to a real company. Synthea's original values stay in the raw data.
- In the main demo, coverage is continuous from the episode date through 30 days after it. Enrollment gaps and second coverage appear only as eval cases, and they lead to `NEEDS_REVIEW`.

**Would change if** most of Independence OS's clinic volume for this case is Medicaid.

### A2. US state

**Decision.** No state-specific rules are modelled. Synthea's default population is in Massachusetts, and we keep those addresses only as data.

**Why.** The brief names no state. State rules (Medicaid policy, prompt-pay and timely-filing laws, telehealth parity) differ widely, and implementing one state's rules would not show anything the configurable payer rules don't already show.

**What the system does.** A `state` field sits on coverage and on payer policy, so state rules can be attached later. Any rule that would depend on the state is listed as an open question rather than guessed.

**Would change if** the reviewers name a target state.

### A3. Clinician approval

**Decision.** Approval is a separate CLI step. The clinician approves the **clinical content** of the claim: the note version, the diagnosis codes, the service codes and the modifiers. The system records the approver ID, the time, and a SHA-256 hash of the approved content.

**Rules.**
- RCM refuses a packet that has no approval, or whose clinical content no longer matches the approved hash.
- Any change to clinical content after approval cancels the approval, and the claim goes back to `AWAITING_APPROVAL`.
- Administrative fields that RCM fills in, such as payer ID and claim control number, do not need new approval.
- Warnings (unsupported statements, unverified codes) are shown at approval time. Approving does not remove them from the packet.
- The one-command demo runs approval as a step labelled **SIMULATED CLINICIAN APPROVAL**, so it is never presented as a real human decision. An interactive mode waits for a person to confirm.

**Why.** The brief requires that no claim packet leaves without clinician approval. A real product would use the EHR's note sign-off; a CLI step is enough to show the gate and test it.

**Trade-off.** In many clinics the clinician signs the note and a coder or biller finalizes the codes. We combine both into one approval (see open question C2).

### A4. Sending synthetic data to a hosted LLM

**Decision.** Allowed. The application uses **Google Gemini** through the `google-genai` SDK. The key is read from `.env` (`GEMINI_API_KEY`); the model is set with `GEMINI_MODEL`. Only Synthea output and our own synthetic transcripts are ever sent. No real patient data exists anywhere in this repository.

**Tooling.** Python dependencies are managed with **uv** (`pyproject.toml`, `uv.lock`); every command runs through `uv run`. The code is written with Antigravity and OpenCode as coding agents and Claude Code for design and review; the README states all three.

**Model.** Default `gemini-3.5-flash-lite` (`llm.DEFAULT_MODEL`), chosen for free-tier quota: `gemini-3.6-flash` (20 requests a day) ran out after 13 of the 20 visits, while the lite model completed a full run. The committed cache is recorded with the default, so a fresh clone replays it without a key. Answers from other models stay in the cache for comparison.

**What the system does.**
- The model name and version are recorded in the README and saved with every LLM response.
- Responses are cached by a hash of the model, prompt version and input. The cache is committed, so the eval command repeats the same results and runs without an API key. A flag forces fresh calls.
- Transcript and chart text is treated as untrusted input, never as instructions to the model. One eval case includes an instruction hidden in a transcript.
- The LLM drafts the note and proposes its diagnoses (`scribe.draft_note`, one call per visit). The pre-visit checklist, the note checks, care-gap logic and claim edits are rules in code.
- **Why only one LLM step.** "Agent" here means a role with its own responsibility, state and data contract, not "something that calls an LLM". The LLM is used only where the input is free-form language: the visit conversation. Guardian's job (AAF-E eligibility, windows, exclusions) and RCM's job (coverage, code validity, billing edits, submission, retries) are published rules over structured data; an LLM there would add errors and cost without adding ability, and an LLM-written code on a claim is the brief's automatic-fail case. Keeping the LLM in one step also makes it measurable: the eval can say whether an error came from the model or from code (`docs/evals.md`).
- **Would change if** an agent gets free-text input: Guardian reading exclusions from unstructured notes, or RCM reading payer denial letters and drafting appeals. Those would be LLM steps with their own checks in code and their own eval cases.

**Production note.** Real patient data would need a Business Associate Agreement with the LLM vendor, access controls and audit logging. This prototype does not claim HIPAA compliance.

### A5. Claim format

**Decision.** The claim packet is JSON, checked against a schema, and labelled as an *internal normalized claim representation, not an X12 837P transaction*. Each field records the CMS-1500 box and 837P element it stands for; for example, diagnosis codes map to CMS-1500 box 21 and the 837P loop 2300 HI segment.

**What the mock payer returns.** JSON responses modelled on the real transactions:
- an eligibility response (like 270/271)
- an acknowledgement or rejection (like 277CA)
- a status (like 276/277)
- a remittance (like 835), with denial reasons taken from the public Claim Adjustment Reason Code (CARC) list

**Why.** The brief asks us to mock the payer. Producing valid X12 would add no measured value within 72 hours, and the field mapping shows where it would go.

---

## B. Scope and domain assumptions

**B1. Quality measure and year.**

*Checked against sources (listed below):*
- The measure is **Follow-Up After Acute and Urgent Care Visits for Asthma (AAF-E)**, maintained by NCQA. It is new in HEDIS measurement year 2026 (published 1 August 2025) and is reported through ECDS (Electronic Clinical Data Systems) [1, 2].
- It covers people aged 5–64 who had an ED visit, an urgent care visit, or an acute inpatient or observation discharge with asthma, and checks for an outpatient follow-up visit **with an asthma diagnosis** within 30 days [3].
- After public comment, NCQA kept urgent care visits and the 30-day window, and added the requirement for an asthma diagnosis on the follow-up visit. It kept cystic fibrosis as an exclusion but dropped emphysema and acute respiratory failure [1].
- NCQA retired the Asthma Medication Ratio (AMR) for measurement year 2026, so we do not use it [1].
- **CMS QRS (Exchange plans):** AAF-E is in the measure set from the 2027 ratings year (measurement year 2026), but CMS will not score it until the 2028 ratings year at the earliest. AMR is removed from QRS [5, 6]. The page number for the scoring statement in [5] is still to be added.
- **Medicaid Child Core Set:** AMR-CH was removed from the 2027 Child Core Set, and AAF-E is **not** in the 2027 Child Core Set. The Core Set review workgroup recommended adding it for 2028; CMS makes the final decision [7].

*Assumed (not confirmed from a free source):*
- **Product lines and age strata.** NCQA's public-comment draft listed Commercial and Medicaid, with age strata 5–11, 12–17, 18–50 and 51–64 plus a COPD split [4]. The final HEDIS specification is a paid publication, so we assume these did not change. The demo child (age 8) falls in the 5–11 stratum either way.

*What the system does.* Guardian stores on every care gap: measure ID `AAF-E`, steward, specification source, measurement year 2026, product line and age stratum. It also records that, for an Exchange plan, AAF-E is collected but not yet scored in the 2027 ratings year, so its weight is not overstated. The clinical need for follow-up does not depend on scoring, so Guardian tracks the gap either way.

*Sources for B1:*
1. NCQA, [HEDIS MY 2026 Post-Public Comment Summary Report](https://wpcdn.ncqa.org/www-prod/HEDIS-Public-Comment-Summary-Report.pdf), Tables 1 and 3.
2. NCQA, [HEDIS MY 2026: What's New, What's Changed, What's Retired](https://www.ncqa.org/blog/hedis-my-2026-whats-new-whats-changed-whats-retired/) (1 August 2025).
3. NCQA, [AAF-E measure page](https://www.ncqa.org/report-cards/health-plans/state-of-health-care-quality-report/follow-up-after-acute-and-urgent-care-visits-for-asthma-aaf-e/).
4. NCQA, [public-comment draft for AMR retirement and AAF-E](https://wpcdn.ncqa.org/www-prod/02.-Asthma.pdf), pp. 11–14 (marked "obsolete after March 13, 2025").
5. CMS, [Final 2026 Call Letter for the Quality Rating System](https://www.cms.gov/files/document/final-2026-call-letter-quality-rating-system-qrs-qualified-health-plan-qhp-enrollee-experience.pdf).
6. CMS, [2027 QRS Measure Technical Specifications](https://www.cms.gov/files/document/2027qrsmeasuretechnicalspecifications.pdf).
7. Mathematica for CMS, [2028 Child and Adult Core Sets Annual Review: Final Report](https://www.mathematica.org/-/media/internet/features/2026/child-and-adult-core-set/2028coresetreview-finalreport.pdf) (June 2026), pp. xi and 13–14.

**B2. Demo patient.** One synthetic child, 8 years old on the episode date (AAF-E covers ages 5–64). The child has asthma and an asthma ED visit in 2026, inside the measure's event window. If Synthea produces no such child, a script adds the ED encounter to a Synthea child, and the README says so.

**B3. Clinical follow-up target vs. measure deadline.** These are two separate fields.
- The measure deadline is the episode date plus 30 days.
- The clinical target is a clinic setting. The demo uses 7 days, labelled as a *mock clinic protocol, not a clinical recommendation*. Guardian never presents the 30-day measure window as clinical advice.

**B4. Diagnosis codes.**
- The ICD-10-CM code set is chosen by date of service: FY2026 before 1 October 2026, FY2027 from that date.
- The repository holds only the small subset of codes we need, taken from the CMS files.
- Synthea records conditions in SNOMED CT. A small, documented SNOMED → ICD-10-CM table is used for chart facts only.
- Diagnoses on a claim come only from clinician-confirmed documentation, never from that mapping on its own.
- A diagnosis is taken only from a segment labelled as the clinician. If speaker separation mislabels the clinician's assessment, no code is accepted and the claim is blocked for human review (eval case v19).
- An exacerbation the clinician calls resolved is coded as uncomplicated asthma (J45.909), not "with exacerbation" (eval cases v04, v07, v10, v14). Prompt `note-v2` did not state this rule and the model gave no code for v04; `note-v3` states it (task T18). A warning, W02, tells the clinician when the assessment mentions asthma but no asthma diagnosis was proposed (task T17).

**B5. Service codes.**
- CPT is owned by the AMA. The repository holds only the few code numbers the mock payer accepts, with our own short labels and no AMA descriptors.
- CPT data is not used for model training or bulk prompting.
- The system does not choose the office visit level. It proposes candidates with the supporting documentation, and the clinician confirms.
- A procedure code is proposed only when a plan statement documents that it was done. For 94664 (inhaler teaching), "use the spacer" is an instruction, not a documented demonstration, so the bare word "spacer" does not trigger it.
- The child is assumed to be an established patient, which is checked against the Synthea visit history.

**B6. Measure value sets.** NCQA's value sets are licensed, so we use small mock value sets and label them as mock. The asthma diagnosis set uses the ICD-10-CM J45 codes listed in NCQA's public-comment draft (B1, source 4).

**B7. Payer rules.**
- The mock payer requires no prior authorization for an office follow-up.
- The rules can still check authorization, eligibility on the date of service, duplicate claims and timely filing (mock limit: 180 days).
- All of these values are mock values, not any real payer's rules.

**B8. Interoperability.**
- There is no FHIR, X12 or EHR API. The mock EHR is a SQLite database loaded from Synthea's CSV export.
- Agents exchange typed messages through a local event table, not over a network.
- There is no clearinghouse: RCM sends straight to the mock payer.

**B9. Transcripts.**
- Transcripts are synthetic, in English, and written to agree with the chart.
- They arrive already split into segments with speaker labels (clinician, parent or guardian, child), as from an ambient scribe's speaker separation.
- Labels can be wrong, and the eval set includes such cases.

**B10. Clinic and providers.**
- One clinic and one clinician. The clinician is the rendering provider; the clinic is the billing provider with a group NPI.
- NPIs are synthetic 10-digit numbers that pass the NPI check-digit rule. They are never looked up or sent anywhere.

**B11. Dates.**
- Measure windows count calendar days on the clinic's local date. A follow-up on the episode date itself does not count.
- Timestamps are stored in UTC.

**B12. How evals are scored.**
- **Deterministic, no LLM judge.** Every check is code comparing the pipeline's output with the hand-written `gold` labels in each visit file. A judge's score could drift between runs or model versions, so limits set in advance would mean less, and the judge itself would need checking against people. The questions asked (is this code on the claim, does this statement cite segment s07) have exact answers.
- **Two layers** (`docs/design.md` section 14):
  - Outcome scores (T13) decide PASS/FAIL against `evals/thresholds.yaml`.
  - Trace checks (T15, T16) check each agent step and name the step where a failure started. They are reported only and never change the exit code, so the pre-registered limits stay the only pass rule.
- **The trace keeps the raw LLM draft**, so the report can tell "the model made an error and the verifier caught it" from "the verifier let it through". Prompt text is not stored in the trace.
- **Known limit.** Keyword matching can count a correctly reworded fact as missed, so the missed-facts rate can be a little too high. Cases like this are listed in the eval analysis (C3), not fixed by loosening the matcher.

**Would change if** the gold set grows past what can be labelled by hand. Then an LLM judge, checked against a sample of human labels, could score rewording, and it would be reported next to the deterministic numbers, not instead of them.

---

## C. Open questions for the review

1. Which payers and product lines do Independence OS clinics mostly bill for pediatric asthma? An answer of Medicaid would change A1.
2. In your product, who finalizes the codes: the clinician in Scribe, or a coder in RCM? This affects A3.
3. Should Guardian follow only measure-eligible episodes (AAF-E), or every post-ED asthma follow-up whatever the measure says? We track both but close the gap only on measure evidence.
4. Do clinics set their own follow-up target after an ED visit (B3)?
5. At the RCM boundary in production, is the format X12 837P through a clearinghouse, or a FHIR Claim (A5)?
6. Does Independence OS hold the NCQA HEDIS MY 2026 specification? The final AAF-E product lines, age strata and value sets are in it. We built from NCQA's public draft and the CMS QRS specification (B1, B6).
