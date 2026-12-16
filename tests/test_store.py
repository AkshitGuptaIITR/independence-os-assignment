"""Store tests: Synthea subset loading, age calculation, event log, and idempotent messaging (T02)."""
from datetime import date

from asthma_flow.contracts import Evidence
from asthma_flow.store import age_on, connect, load_ehr, log_event, send_message


def test_load_ehr_row_counts() -> None:
    """load_ehr returns exact row counts matching the Synthea subset."""
    con = connect(":memory:")
    counts = load_ehr(con)
    assert counts == {
        "patient": 7,
        "organization": 25,
        "provider": 25,
        "encounter": 250,
        "condition": 137,
        "medication": 163,
        "allergy": 48,
        "coverage": 61,
    }


def test_encounters_types_and_pos() -> None:
    """Emergency and ambulatory encounters map to expected encounter_type and POS."""
    con = connect(":memory:")
    load_ehr(con)

    ed = con.execute(
        "SELECT encounter_type, place_of_service FROM encounter WHERE encounter_id = ?",
        ("37d59dbe-6090-c49b-ef9c-ac5055e23009",),
    ).fetchone()
    assert ed["encounter_type"] == "emergency"
    assert ed["place_of_service"] == "23"

    fu = con.execute(
        "SELECT encounter_type, place_of_service FROM encounter WHERE encounter_id = ?",
        ("37d59dbe-6090-c49b-699c-d545a6ccc4bb",),
    ).fetchone()
    assert fu["encounter_type"] == "ambulatory"
    assert fu["place_of_service"] == "11"


def test_demo_patient_coverage_row() -> None:
    """Demo patient has expected mock coverage period and relationship."""
    con = connect(":memory:")
    load_ehr(con)

    row = con.execute(
        "SELECT period_start, period_end, payer_id, subscriber_relationship "
        "FROM coverage WHERE patient_id = ? AND period_start = ?",
        ("37d59dbe-6090-c49b-2bc8-f203b73951dd", "2025-12-29"),
    ).fetchone()
    assert row is not None
    assert row["period_start"] == "2025-12-29"
    assert row["period_end"] == "2026-12-25"
    assert row["payer_id"] == "MOCK-QHP-01"
    assert row["subscriber_relationship"] == "child"


def test_age_on() -> None:
    """age_on returns whole years respecting birthday month and day."""
    assert age_on(date(2017, 12, 25), date(2026, 6, 13)) == 8
    assert age_on(date(2016, 10, 17), date(2026, 10, 17)) == 10
    assert age_on(date(2020, 5, 3), date(2026, 4, 20)) == 5


def test_send_message_idempotent_and_log_event() -> None:
    """send_message ignores duplicate (type, payload) and log_event records audit rows."""
    con = connect(":memory:")
    payload = Evidence(kind="encounter", ref="enc-1", detail="Asthma ED visit")

    msg_id_1, is_new_1 = send_message(con, "CareGapReferral", "guardian", "scribe", "gap-1", payload)
    msg_id_2, is_new_2 = send_message(con, "CareGapReferral", "guardian", "scribe", "gap-1", payload)

    assert msg_id_1 == msg_id_2
    assert is_new_1 is True
    assert is_new_2 is False
    count = con.execute("SELECT COUNT(*) FROM agent_message").fetchone()[0]
    assert count == 1

    log_event(con, "care_gap", "gap-1", None, "OPEN", "created")
    ev = con.execute("SELECT entity, entity_id, from_status, to_status, reason FROM workflow_event").fetchone()
    assert tuple(ev) == ("care_gap", "gap-1", None, "OPEN", "created")
