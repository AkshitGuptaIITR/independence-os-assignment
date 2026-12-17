# Asthma Flow

## What this is

A prototype of three AI agents (**Guardian**, **Scribe**, and **RCM**) handling pediatric asthma follow-up after an emergency or urgent-care visit, using **synthetic data only** (no real patient data). Guardian identifies AAF-E care gaps, Scribe generates a pre-visit checklist and a source-cited SOAP note from the visit transcript, a clinician approves the clinical content, RCM checks and submits the claim to a mock payer, and Guardian updates the care gap. See [docs/design.md](docs/design.md), [docs/evals.md](docs/evals.md), [ASSUMPTIONS.md](ASSUMPTIONS.md), [docs/research_note.md](docs/research_note.md), and [evals/results/report.md](evals/results/report.md) for architecture, decisions, evaluation methodology, and results.

## Requirements

- [uv](https://docs.astral.sh/uv/) (Python 3.11 is installed automatically by `uv`)
- Git
- Java is **not** needed (the Synthea CSV subset is already committed in `data/synthea_subset/`).

## Quick start

```bash
git clone <repo> && cd <repo>
uv sync
uv run python -m asthma_flow demo     # uses cached Gemini responses; no key needed
uv run python -m asthma_flow eval      # replays the committed run; no key needed
uv run pytest
```

The eval suite currently reports **FAIL** (`workflow` 0.9750 / 78 of 80 expectations met, caused by `v04` missing `J45.909`, with all other metrics and safety gates passing and 0 case errors) and exits with code `1`; this is the measured result reported in [evals/results/report.md](evals/results/report.md), not a setup error.

Optional live LLM calls:

```bash
cp .env.example .env   # then set GEMINI_API_KEY
uv run python -m asthma_flow eval --refresh-llm
```

> **Warning:** A fresh `--refresh-llm` eval run makes 20 live Gemini API calls (one per visit), which can exhaust a free-tier daily quota.

Manual single-visit check against gold labels (defaults to `data/manual/m01_manual_37d59dbe.json`, which is outside the graded eval set):

```bash
uv run python -m asthma_flow visit [path] [--live]
```

## What the demo shows

Running `uv run python -m asthma_flow demo` executes the `v01` visit end to end and writes artifacts to `runs/demo/`:

1. **Gap before (`gap_before.json`)**: Guardian evaluates AAF-E eligibility on the episode date and opens `CareGapReferral`.
2. **Pre-visit checklist (`checklist.json`, `checklist.md`)**: Scribe extracts rule-based chart facts, gaps, and questions to ask.
3. **SOAP note (`note.json`, `note.md`)**: Scribe drafts statements and diagnosis candidates with Gemini and verifies every source ID, speaker attribution, medication/number claim, and code in code.
4. **Claim packet (`packet.json`)**: Scribe maps accepted confirmed diagnoses and service lines into an internal claim packet, and RCM runs pre-checks (`R01`–`R13`, `W01`).
5. **Clinician approval (`approval.json`)**: Approves the note and binds a SHA-256 hash of the clinical content; the default demo prints and records **SIMULATED CLINICIAN APPROVAL**, while `--interactive` prompts a human to confirm in the terminal.
6. **Submission, outcome, and gap update (`claim_result.json`, `outcome.json`, `gap_after.json`, `demo.sqlite`, `trace.json`)**: RCM submits to the mock payer (requiring valid approval `G01`), Scribe emits `VisitOutcome`, Guardian closes the clinical follow-up gap independently of payment status, and the SQLite store and trace (`trace.json`) preserve the audit trail.

## How the evals work

- **Deterministic scoring (no LLM judge):** All 20 synthetic visits (`data/visits/*.json`) are scored in code against hand-written `gold` labels for invented facts, missed facts, wrong speaker, diagnosis codes, source links, safety gates, and workflow outcomes.
- **Pre-registered pass/fail limits:** Exit code `0` vs `1` comes strictly from [evals/thresholds.yaml](evals/thresholds.yaml); safety gates must all be `0` and case errors must be `0`.
- **Per-agent failure tracing:** A separate diagnostic trace layer checks each workflow step in order (`guardian.find_gaps` through `guardian.apply_outcome`) to show where a failure started without altering the pass/fail exit code.

See [docs/evals.md](docs/evals.md) for architecture and known shortcomings, and [evals/results/report.md](evals/results/report.md) for the latest run output.

## Repository map

- `asthma_flow/` — Core package: Guardian, Scribe, approval, RCM, mock payer, SQLite store, Gemini cache client, pipeline, evals, and CLI.
- `config/` — YAML configuration for the clinic, AAF-E measure, mock payer rules, ICD-10-CM subset, service codes, and SNOMED mappings.
- `data/` — Synthetic Synthea CSV subset (`synthea_subset/`), 20 graded eval visits (`visits/`), and manual check visits (`manual/`).
- `docs/` — Design specification (`design.md`), evaluation architecture and shortcomings (`evals.md`), and research note (`research_note.md`).
- `evals/` — Pre-registered pass thresholds (`thresholds.yaml`) and generated eval outputs (`results/latest.json`, `results/report.md`).
- `llm_cache/` — Committed Gemini JSON responses keyed by model, prompt version, and input for repeatable keyless runs.
- `tasks/` — Ordered implementation and review task cards (`T01`–`T16`).
- `tests/` — Automated `pytest` suite covering store, agents, approval, pipeline, CLI, and eval scoring.

## Data

All patient data is synthetic, generated with [Synthea](https://github.com/synthetichealth/synthea) (`synthea-with-dependencies.jar`, `master-branch-latest`, Java 25.0.1, seed `42`, 1,500 Massachusetts patients aged 5–11, reference date `2026-12-17`). See [data/synthea_subset/SOURCE.md](data/synthea_subset/SOURCE.md) for full details and data quirks.

To regenerate `data/synthea_subset/`:

```bash
# From synthea/ (with synthea-with-dependencies.jar):
java -jar synthea-with-dependencies.jar -s 42 -cs 42 -p 1500 -a 5-11 \
  --exporter.csv.export=true --exporter.fhir.export=false \
  --exporter.hospital.fhir.export=false --exporter.practitioner.fhir.export=false \
  --exporter.baseDirectory=./output Massachusetts
# Then from the repo root:
uv run python scripts/extract_subset.py synthea/output/csv data/synthea_subset
```

## Tools used

- **Antigravity**: coding agent
- **Claude Code**: design and review
- **Google Gemini (`gemini-3.5-flash-lite`)**: application LLM for SOAP note drafting (default in `asthma_flow/llm.py`; override with `GEMINI_MODEL` in `.env`)
- **uv**: Python 3.11 environment and dependency management

## Not finished / next steps

The eval analysis (each failure and its probable cause) is in [docs/evals.md, section 12](docs/evals.md#12-analysis-of-the-committed-run).

**Not finished**
- **The eval suite fails on one case (v04).** The model proposed no diagnosis for a resolved exacerbation, so the claim was blocked and the gap stayed open. It is reported, not fixed: the limits and gold labels were not changed.
- **Consistency is not measured.** Each visit is scored on one model answer. How often a case passes over repeated runs is unknown.
- **The verifier is not tested by real model output.** In the committed run the model made no errors of the kinds the verifier catches (traps, bad sources, extra codes); its catching is shown by unit tests only.
- **Statement meaning is not checked.** A statement that cites a real segment but changes its meaning passes both the verifier and the eval (`docs/evals.md`, shortcoming 3).
- **Gold labels have not been reviewed by a clinician**, and the transcripts are short, clean and pre-segmented.
- **Payer scope:** one mock Exchange plan. No Medicaid profile (EPSDT, Medicaid NCCI edits, state rules), no Exchange premium grace period, no patient responsibility, denial or appeal workflow.
- **No real interfaces:** no hospital ADT feed for Guardian, no X12 837P or clearinghouse, no FHIR.
- Research note items marked *[verify]* in [docs/research_note.md](docs/research_note.md).

**Next steps, in order**
1. Fix v04 at both ends: a prompt rule that a resolved exacerbation is coded as uncomplicated asthma (new prompt version), and a deterministic warning at approval when the assessment mentions asthma but no asthma diagnosis was proposed. Re-run the eval and commit the new cache and results.
2. Run `eval --refresh-llm` three times and report the spread per metric; repeat with a second model.
3. Add eval cases where the model is likely to invent (long, noisy transcripts) so the verifier is tested on real output.
4. Check statement meaning against the cited segment (an entailment check or an LLM judge calibrated on human labels), reported next to the deterministic scores.
5. Clinician review of the gold labels; grow the set past 20 cases.
6. Add a Medicaid payer profile, then the hospital ADT notification as Guardian's trigger.
