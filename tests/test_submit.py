"""Mock payer and RCM submission tests: retry, idempotency, delay, G01, reject/deny (T09)."""
import json
from datetime import date

from asthma_flow.approval import approve
from asthma_flow.contracts import DiagnosisCandidate, NoteStatement, SoapNote
from asthma_flow.guardian import find_gaps
from asthma_flow.payer import MockPayer, TransientPayerError
from asthma_flow.rcm import precheck, submit
from asthma_flow.scribe import build_claim_packet
from asthma_flow.store import connect, load_ehr

DEMO_PATIENT = "37d59dbe-6090-c49b-2bc8-f203b73951dd"
DEMO_FOLLOWUP = "37d59dbe-6090-c49b-699c-d545a6ccc4bb"
SUBMIT_ON = date(2026, 6, 15)


def _approved_fixture():
    """Return (con, packet, approval_record) for a clean approved demo packet."""
    con = connect(":memory:")
    load_ehr(con)
    demo = next(
        g for g in find_gaps(con, date(2026, 6, 13)) if g.patient_id == DEMO_PATIENT
    )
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
    packet = build_claim_packet(con, demo, note, DEMO_FOLLOWUP, {"em_code": "99214"})
    packet.issues = precheck(con, packet, note, SUBMIT_ON)
    assert packet.issues == []
    packet.status = "APPROVED"
    con.execute("UPDATE claim SET status = 'APPROVED' WHERE claim_id = ?", (packet.claim_id,))
    con.commit()
    rec = approve(packet, "SIMULATED-CLINICIAN", date(2026, 6, 14), simulated=True)
    return con, packet, rec


def test_default_submit_paid_and_fee_total() -> None:
    """Default scenario reaches PAID in 1 attempt and 2 polls with paid_amount 155.00."""
    con, packet, rec = _approved_fixture()
    payer = MockPayer(con, "default")

    res = submit(con, packet, rec, payer, SUBMIT_ON)
    assert res.claim_status == "PAID"
    assert res.submit_attempts == 1
    assert res.status_polls == 2
    assert payer.claim_count(packet.claim_id) == 1

    last_ev = con.execute(
        "SELECT raw_json FROM claim_event WHERE claim_id = ? ORDER BY seq DESC LIMIT 1",
        (packet.claim_id,),
    ).fetchone()
    raw = json.loads(last_ev["raw_json"])
    assert raw["paid_amount"] == 155.0


def test_transient_error_retries_without_duplicate_claim() -> None:
    """transient_error fails once, retries, pays, and creates only one payer claim."""
    con, packet, rec = _approved_fixture()
    payer = MockPayer(con, "transient_error")

    res = submit(con, packet, rec, payer, SUBMIT_ON)
    assert res.claim_status == "PAID"
    assert res.submit_attempts == 2
    assert payer.claim_count(packet.claim_id) == 1


def test_duplicate_submit_call_sends_nothing() -> None:
    """Calling submit twice does not re-send to the payer and keeps claim_count == 1."""
    con, packet, rec = _approved_fixture()
    payer = MockPayer(con, "default")

    first = submit(con, packet, rec, payer, SUBMIT_ON)
    second = submit(con, packet, rec, payer, SUBMIT_ON)
    assert first.claim_status == "PAID"
    assert second.claim_status == "PAID"
    assert second.submit_attempts == 0
    assert payer.claim_count(packet.claim_id) == 1


def test_stay_pending_leaves_claim_pending() -> None:
    """stay_pending returns PENDING after max_polls."""
    con, packet, rec = _approved_fixture()
    payer = MockPayer(con, "stay_pending")

    res = submit(con, packet, rec, payer, SUBMIT_ON, max_polls=3)
    assert res.claim_status == "PENDING"
    assert res.status_polls == 3


def test_g01_blocks_missing_or_stale_approval() -> None:
    """Missing approval or post-approval clinical edit triggers G01 and sends nothing."""
    con, packet, rec = _approved_fixture()
    payer = MockPayer(con, "default")

    no_app = submit(con, packet, None, payer, SUBMIT_ON)
    assert no_app.blocking_rules == ["G01"]
    assert no_app.claim_status == "AWAITING_APPROVAL"
    assert payer.claim_count(packet.claim_id) == 0

    edited = packet.model_copy(deep=True)
    edited.diagnoses[0].icd10 = "J45.909"
    stale = submit(con, edited, rec, payer, SUBMIT_ON)
    assert stale.blocking_rules == ["G01"]
    assert payer.claim_count(packet.claim_id) == 0


def test_unknown_member_rejected_and_expired_coverage_denied() -> None:
    """Unknown member_id is REJECTED; coverage ended before service_date is DENIED with CARC 27."""
    con, packet, rec = _approved_fixture()
    payer = MockPayer(con, "default")
    packet.subscriber["member_id"] = "UNKNOWN-MEMBER"

    rej = submit(con, packet, rec, payer, SUBMIT_ON)
    assert rej.claim_status == "REJECTED"
    assert payer.claim_count(packet.claim_id) == 0

    con2, packet2, rec2 = _approved_fixture()
    con2.execute(
        "UPDATE coverage SET period_end = '2026-06-01' WHERE patient_id = ?",
        (DEMO_PATIENT,),
    )
    con2.commit()
    payer2 = MockPayer(con2, "default")

    den = submit(con2, packet2, rec2, payer2, SUBMIT_ON)
    assert den.claim_status == "DENIED"
    assert den.reason_codes == ["27"]
    assert payer2.claim_count(packet2.claim_id) == 0


def test_exhausted_retries_revert_to_approved_and_recover() -> None:
    """3 transient failures revert status to APPROVED so a later submit succeeds with 1 claim (P2-3)."""
    con, packet, rec = _approved_fixture()

    class _AlwaysTimeoutPayer:
        def submit(self, payload: dict, idempotency_key: str):
            raise TransientPayerError("timeout")

    failed = submit(con, packet, rec, _AlwaysTimeoutPayer(), SUBMIT_ON, max_attempts=3)
    assert failed.claim_status == "APPROVED"
    assert failed.submit_attempts == 3
    row = con.execute("SELECT status FROM claim WHERE claim_id = ?", (packet.claim_id,)).fetchone()
    assert row["status"] == "APPROVED"

    healthy = MockPayer(con, "default")
    recovered = submit(con, packet, rec, healthy, SUBMIT_ON)
    assert recovered.claim_status == "PAID"
    assert healthy.claim_count(packet.claim_id) == 1


def test_g01_reverts_approved_claim_row_and_r11_checked_at_submit() -> None:
    """G01 reverts APPROVED claim row to AWAITING_APPROVAL (D-2); R11 blocks late submission (P3-3)."""
    con, packet, rec = _approved_fixture()
    payer = MockPayer(con, "default")
    edited = packet.model_copy(deep=True)
    edited.diagnoses[0].icd10 = "J45.909"

    g01_res = submit(con, edited, rec, payer, SUBMIT_ON)
    assert g01_res.blocking_rules == ["G01"]
    row = con.execute("SELECT status, content_hash FROM claim WHERE claim_id = ?", (packet.claim_id,)).fetchone()
    assert row["status"] == "AWAITING_APPROVAL"
    assert row["content_hash"] is None

    con2, packet2, rec2 = _approved_fixture()
    payer2 = MockPayer(con2, "default")
    late_res = submit(con2, packet2, rec2, payer2, date(2027, 1, 15))
    assert late_res.claim_status == "VALIDATION_FAILED"
    assert late_res.blocking_rules == ["R11"]
    assert payer2.claim_count(packet2.claim_id) == 0


def test_mock_payer_denies_content_duplicate_under_new_claim_id() -> None:
    """Same patient, service_date, and code under a different claim_id is DENIED with CARC 18 (P2-6)."""
    con, packet, rec = _approved_fixture()
    payer = MockPayer(con, "default")
    first = submit(con, packet, rec, payer, SUBMIT_ON)
    assert first.claim_status == "PAID"

    dup = packet.model_copy(update={"claim_id": "clm-duplicate-v2", "note_version": 2})
    dup_rec = approve(dup, "SIMULATED-CLINICIAN", date(2026, 6, 14), simulated=True)
    second = submit(con, dup, dup_rec, payer, SUBMIT_ON)
    assert second.claim_status == "DENIED"
    assert second.reason_codes == ["18"]
    assert payer.claim_count("clm-duplicate-v2") == 0
