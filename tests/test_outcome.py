"""Visit outcome and Guardian gap update tests (T10)."""
from datetime import date

from asthma_flow.contracts import (ClaimResult, DiagnosisCandidate, NoteStatement,
                                   SoapNote, VisitOutcome)
from asthma_flow.guardian import apply_outcome, find_gaps
from asthma_flow.scribe import visit_outcome
from asthma_flow.store import connect, load_ehr

DEMO_PATIENT = "37d59dbe-6090-c49b-2bc8-f203b73951dd"
DEMO_FOLLOWUP = "37d59dbe-6090-c49b-699c-d545a6ccc4bb"


def _demo_gap():
    """Return (con, demo_gap) as of 2026-06-13."""
    con = connect(":memory:")
    load_ehr(con)
    demo = next(
        g for g in find_gaps(con, date(2026, 6, 13)) if g.patient_id == DEMO_PATIENT
    )
    return con, demo


def _make_outcome(gap_id: str, visit_date: date = date(2026, 6, 14),
                  encounter_class: str = "ambulatory", place_of_service: str = "11",
                  note_approved: bool = True, confirmed_icd10: list[str] | None = None) -> VisitOutcome:
    """Build a hand-made VisitOutcome."""
    return VisitOutcome(
        gap_id=gap_id,
        encounter_id=DEMO_FOLLOWUP,
        visit_date=visit_date,
        encounter_class=encounter_class,
        place_of_service=place_of_service,
        note_id=f"note-{DEMO_FOLLOWUP}",
        note_version=1,
        note_approved=note_approved,
        confirmed_icd10=["J45.901"] if confirmed_icd10 is None else confirmed_icd10,
        evidence_statement_ids=["st01"],
    )


def test_apply_outcome_closes_gap_and_is_idempotent() -> None:
    """Qualifying approved outcome closes the gap, sets numerator_met, and ignores repeat calls."""
    con, demo = _demo_gap()
    out = _make_outcome(demo.gap_id)

    closed = apply_outcome(con, demo.gap_id, outcome=out)
    assert closed.status == "FOLLOWUP_COMPLETED"
    assert closed.numerator_met is True
    assert closed.version == 2
    assert any(e.kind == "note" and f"note-{DEMO_FOLLOWUP} v1" == e.ref for e in closed.evidence)

    again = apply_outcome(con, demo.gap_id, outcome=out)
    assert again.version == 2
    assert again.status == "FOLLOWUP_COMPLETED"


def test_apply_outcome_rejects_same_day_urgentcare_and_non_asthma() -> None:
    """Same-day, urgentcare/POS-20, and non-asthma-only visits keep the gap OPEN with reasons."""
    con1, demo1 = _demo_gap()
    same_day = apply_outcome(con1, demo1.gap_id, outcome=_make_outcome(demo1.gap_id, visit_date=date(2026, 6, 13)))
    assert same_day.status == "OPEN"
    assert same_day.numerator_met is False
    assert any("same day" in r for r in same_day.reasons)

    con2, demo2 = _demo_gap()
    urgent = apply_outcome(
        con2, demo2.gap_id,
        outcome=_make_outcome(demo2.gap_id, encounter_class="urgentcare", place_of_service="20"),
    )
    assert urgent.status == "OPEN"
    assert any("urgent care" in r for r in urgent.reasons)

    con3, demo3 = _demo_gap()
    non_asthma = apply_outcome(
        con3, demo3.gap_id,
        outcome=_make_outcome(demo3.gap_id, confirmed_icd10=["J06.9"]),
    )
    assert non_asthma.status == "OPEN"
    assert any("no confirmed asthma diagnosis" in r for r in non_asthma.reasons)


def test_apply_outcome_claim_result_never_changes_gap_status() -> None:
    """A DENIED ClaimResult updates claim_status while leaving FOLLOWUP_COMPLETED intact."""
    con, demo = _demo_gap()
    apply_outcome(con, demo.gap_id, outcome=_make_outcome(demo.gap_id))

    claim_res = ClaimResult(
        gap_id=demo.gap_id,
        claim_id="clm-123",
        encounter_id=DEMO_FOLLOWUP,
        claim_status="DENIED",
        reason_codes=["27"],
    )
    after = apply_outcome(con, demo.gap_id, claim=claim_res)
    assert after.claim_status == "DENIED"
    assert after.status == "FOLLOWUP_COMPLETED"
    assert after.numerator_met is True
    assert after.version == 3


def test_visit_outcome_from_approved_note() -> None:
    """visit_outcome extracts encounter metadata, confirmed codes, and section A evidence."""
    con, demo = _demo_gap()
    note = SoapNote(
        note_id=f"note-{DEMO_FOLLOWUP}",
        encounter_id=DEMO_FOLLOWUP,
        version=1,
        status="APPROVED",
        model="fake-model",
        prompt_version="note-v1",
        statements=[
            NoteStatement(
                statement_id="st01",
                section="A",
                text="Asthma with acute exacerbation.",
                source_ids=["s01"],
                attributed_to="clinician",
                status="supported",
            ),
            NoteStatement(
                statement_id="st02",
                section="P",
                text="Continue Flovent.",
                source_ids=["s01"],
                attributed_to="clinician",
                status="supported",
            ),
        ],
        diagnoses=[
            DiagnosisCandidate(
                icd10="J45.901",
                label="Unspecified asthma with (acute) exacerbation",
                certainty="confirmed",
                source_ids=["s01"],
                status="accepted",
            ),
            DiagnosisCandidate(
                icd10="J18.9",
                label="Pneumonia",
                certainty="suspected",
                source_ids=["s01"],
                status="blocked",
            ),
        ],
    )

    out = visit_outcome(con, demo, note, DEMO_FOLLOWUP)
    assert out.visit_date == date(2026, 6, 14)
    assert out.encounter_class == "ambulatory"
    assert out.place_of_service == "11"
    assert out.note_approved is True
    assert out.confirmed_icd10 == ["J45.901"]
    assert out.evidence_statement_ids == ["st01"]


def test_stale_claim_status_ignored_and_logged() -> None:
    """A lower-ranked ClaimResult does not move claim_status backwards or bump version (P2-2)."""
    con, demo = _demo_gap()
    apply_outcome(con, demo.gap_id, outcome=_make_outcome(demo.gap_id))
    paid = apply_outcome(
        con, demo.gap_id,
        claim=ClaimResult(gap_id=demo.gap_id, claim_id="clm-123", encounter_id=DEMO_FOLLOWUP, claim_status="PAID"),
    )
    assert paid.claim_status == "PAID"
    assert paid.version == 3

    stale = apply_outcome(
        con, demo.gap_id,
        claim=ClaimResult(gap_id=demo.gap_id, claim_id="clm-123", encounter_id=DEMO_FOLLOWUP, claim_status="PENDING"),
    )
    assert stale.claim_status == "PAID"
    assert stale.version == 3

    ev = con.execute(
        "SELECT reason FROM workflow_event WHERE entity_id = ? ORDER BY seq DESC LIMIT 1",
        (demo.gap_id,),
    ).fetchone()
    assert ev["reason"] == "stale claim status ignored"


def test_closed_gap_stays_closed_and_success_clears_outcome_failures() -> None:
    """Passing outcome leaves CLOSED gap CLOSED and clears earlier outcome failure reasons (P3-2)."""
    con = connect(":memory:")
    load_ehr(con)
    con.execute(
        "INSERT INTO condition (patient_id, encounter_id, code_system, code, description, onset) "
        "VALUES (?, ?, 'SNOMED', '190905008', 'Cystic fibrosis', '2020-01-01')",
        (DEMO_PATIENT, DEMO_FOLLOWUP),
    )
    con.commit()
    closed_gap = next(g for g in find_gaps(con, date(2026, 6, 13)) if g.patient_id == DEMO_PATIENT)
    assert closed_gap.status == "CLOSED"

    after_pass = apply_outcome(con, closed_gap.gap_id, outcome=_make_outcome(closed_gap.gap_id))
    assert after_pass.status == "CLOSED"
    assert after_pass.numerator_met is False

    con2, demo2 = _demo_gap()
    failed = apply_outcome(
        con2, demo2.gap_id, outcome=_make_outcome(demo2.gap_id, visit_date=date(2026, 6, 13)),
    )
    assert any("same day" in r for r in failed.reasons)
    succeeded = apply_outcome(con2, demo2.gap_id, outcome=_make_outcome(demo2.gap_id))
    assert succeeded.status == "FOLLOWUP_COMPLETED"
    assert succeeded.reasons == []
