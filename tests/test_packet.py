"""Claim packet assembly and clinician approval hash tests (T07)."""
from datetime import date

import pytest

from asthma_flow.approval import approve, content_hash, is_valid
from asthma_flow.contracts import ClaimIssue, DiagnosisCandidate, NoteStatement, SoapNote
from asthma_flow.guardian import find_gaps
from asthma_flow.scribe import build_claim_packet
from asthma_flow.store import connect, load_ehr

DEMO_PATIENT = "37d59dbe-6090-c49b-2bc8-f203b73951dd"
DEMO_FOLLOWUP = "37d59dbe-6090-c49b-699c-d545a6ccc4bb"


def _hand_made_note() -> SoapNote:
    """Hand-made verified SoapNote with accepted J45.901 and inhaler technique plan."""
    return SoapNote(
        note_id=f"note-{DEMO_FOLLOWUP}",
        encounter_id=DEMO_FOLLOWUP,
        version=1,
        status="DRAFT",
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
                text="Inhaler technique reviewed with spacer.",
                source_ids=["s03"],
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
        ],
    )


def test_build_claim_packet_demo_patient() -> None:
    """build_claim_packet populates diagnoses, E/M + proposed procedure lines, modifiers, and metadata."""
    con = connect(":memory:")
    load_ehr(con)
    demo = next(
        g for g in find_gaps(con, date(2026, 6, 13)) if g.patient_id == DEMO_PATIENT
    )
    note = _hand_made_note()

    packet = build_claim_packet(con, demo, note, DEMO_FOLLOWUP, {"em_code": "99214"})
    packet_repeat = build_claim_packet(con, demo, note, DEMO_FOLLOWUP, {"em_code": "99214"})
    assert packet.claim_id == packet_repeat.claim_id

    assert len(packet.diagnoses) == 1
    assert packet.diagnoses[0].icd10 == "J45.901"
    assert packet.diagnoses[0].pointer == 1
    assert packet.diagnoses[0].source_statement_ids == ["st01"]

    by_code = {line.code: line for line in packet.service_lines}
    assert by_code["99214"].modifiers == ["25"]
    assert by_code["99214"].chosen_by == "clinician"
    assert by_code["94664"].chosen_by == "scribe_proposal"
    assert by_code["94664"].source_statement_ids == ["st02"]

    assert packet.place_of_service == "11"
    assert packet.service_date == date(2026, 6, 14)
    assert packet.rendering_npi == "9999996496"
    assert packet.billing_npi == "9999900019"
    assert packet.payer_id == "MOCK-QHP-01"
    assert packet.subscriber["relationship"] == "child"

    row = con.execute("SELECT status, content_hash FROM claim WHERE claim_id = ?", (packet.claim_id,)).fetchone()
    assert row["status"] == "DRAFT"
    assert row["content_hash"] is None


def test_content_hash_and_approval_lifecycle() -> None:
    """content_hash tracks clinical edits only, approve blocks on BLOCK issues, and is_valid detects tampering."""
    con = connect(":memory:")
    load_ehr(con)
    demo = next(
        g for g in find_gaps(con, date(2026, 6, 13)) if g.patient_id == DEMO_PATIENT
    )
    packet = build_claim_packet(con, demo, _hand_made_note(), DEMO_FOLLOWUP, {"em_code": "99214"})

    h_initial = content_hash(packet)
    packet_admin = packet.model_copy(update={"payer_id": "OTHER", "status": "AWAITING_APPROVAL"})
    assert content_hash(packet_admin) == h_initial

    blocked = packet.model_copy(update={
        "issues": [ClaimIssue(rule_id="R01", severity="BLOCK", message="missing field", source="test")]
    })
    with pytest.raises(ValueError):
        approve(blocked, "SIMULATED-CLINICIAN", date(2026, 6, 14), simulated=True)

    rec = approve(packet, "SIMULATED-CLINICIAN", date(2026, 6, 14), simulated=True)
    assert is_valid(packet, rec) is True
    assert is_valid(packet, None) is False
    assert is_valid(packet.model_copy(update={"claim_id": "clm-other"}), rec) is False

    edited = packet.model_copy(deep=True)
    edited.diagnoses[0].icd10 = "J45.909"
    assert content_hash(edited) != h_initial
    assert is_valid(edited, rec) is False


def test_build_claim_packet_does_not_overwrite_post_draft_claim() -> None:
    """Rebuilding a packet past DRAFT returns the stored packet unchanged (P2-1)."""
    con = connect(":memory:")
    load_ehr(con)
    demo = next(
        g for g in find_gaps(con, date(2026, 6, 13)) if g.patient_id == DEMO_PATIENT
    )
    note = _hand_made_note()
    packet = build_claim_packet(con, demo, note, DEMO_FOLLOWUP, {"em_code": "99214"})
    paid_packet = packet.model_copy(update={"status": "PAID"})
    con.execute(
        "UPDATE claim SET status = 'PAID', packet_json = ? WHERE claim_id = ?",
        (paid_packet.model_dump_json(), packet.claim_id),
    )
    con.commit()

    rebuilt = build_claim_packet(con, demo, note, DEMO_FOLLOWUP, {"em_code": "99213"})
    assert rebuilt.status == "PAID"
    assert rebuilt.service_lines[0].code == "99214"
    row = con.execute("SELECT status FROM claim WHERE claim_id = ?", (packet.claim_id,)).fetchone()
    assert row["status"] == "PAID"
