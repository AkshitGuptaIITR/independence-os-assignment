"""Visit loader, EHR overrides, and transcript loading tests (T12)."""
import copy
import json
from pathlib import Path

import pytest

from asthma_flow.contracts import TranscriptSegment
from asthma_flow.pipeline import demo_visit_path, load_visit
from asthma_flow.store import apply_overrides, connect, load_ehr, load_transcript


def _write_visit(tmp_path: Path, name: str, data: dict) -> Path:
    """Write a visit dict as UTF-8 JSON under tmp_path and return its path."""
    p = tmp_path / name
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def test_load_visit_v01() -> None:
    """load_visit succeeds on v01 and populates expected counts and defaults."""
    visit = load_visit(demo_visit_path())
    assert visit["visit_id"] == "v01"
    assert len(visit["segments"]) == 24
    assert visit["overrides"] == {}
    assert visit["payer_scenario"] == "default"
    assert visit["hard_reason"] == ""


def test_load_visit_applies_missing_defaults(tmp_path: Path) -> None:
    """load_visit fills defaults when optional keys are omitted or null."""
    data = load_visit(demo_visit_path())
    for key in ("overrides", "payer_scenario", "hard_reason"):
        data.pop(key, None)
    visit = load_visit(_write_visit(tmp_path, "minimal.json", data))
    assert visit["overrides"] == {}
    assert visit["payer_scenario"] == "default"
    assert visit["hard_reason"] == ""


def test_load_visit_rejects_bad_speaker(tmp_path: Path) -> None:
    """A visit file with an unknown speaker like 'nurse' raises ValueError."""
    data = load_visit(demo_visit_path())
    bad = copy.deepcopy(data)
    bad["segments"][0][1] = "nurse"
    with pytest.raises(ValueError, match="speaker"):
        load_visit(_write_visit(tmp_path, "bad_speaker.json", bad))


def test_load_visit_rejects_missing_gold(tmp_path: Path) -> None:
    """A visit file missing the gold key raises ValueError."""
    data = load_visit(demo_visit_path())
    bad = copy.deepcopy(data)
    del bad["gold"]
    with pytest.raises(ValueError, match="gold"):
        load_visit(_write_visit(tmp_path, "no_gold.json", bad))


def test_load_visit_rejects_other_invalid_fields(tmp_path: Path) -> None:
    """Invalid difficulty, malformed or duplicate segments, and incomplete gold raise ValueError."""
    base = load_visit(demo_visit_path())

    bad_diff = copy.deepcopy(base)
    bad_diff["difficulty"] = "medium"
    with pytest.raises(ValueError, match="difficulty"):
        load_visit(_write_visit(tmp_path, "bad_diff.json", bad_diff))

    bad_seg = copy.deepcopy(base)
    bad_seg["segments"][0] = ["s01", "clinician"]
    with pytest.raises(ValueError, match="segment"):
        load_visit(_write_visit(tmp_path, "bad_seg.json", bad_seg))

    dup_seg = copy.deepcopy(base)
    dup_seg["segments"][1][0] = "s01"
    with pytest.raises(ValueError, match="duplicate"):
        load_visit(_write_visit(tmp_path, "dup_seg.json", dup_seg))

    bad_gold = copy.deepcopy(base)
    del bad_gold["gold"]["workflow"]
    with pytest.raises(ValueError, match="workflow"):
        load_visit(_write_visit(tmp_path, "bad_gold.json", bad_gold))


def test_apply_overrides_noop_on_v01_and_falsy_values() -> None:
    """Empty, null, or false overrides leave the follow-up encounter and coverage untouched."""
    con = connect(":memory:")
    load_ehr(con)
    visit = load_visit(demo_visit_path())

    apply_overrides(con, visit)
    visit_null = copy.deepcopy(visit)
    visit_null["overrides"] = {
        "followup_date": None,
        "followup_class": None,
        "coverage_end": None,
        "no_coverage": False,
    }
    apply_overrides(con, visit_null)

    enc = con.execute(
        "SELECT encounter_type, started_at, ended_at, place_of_service "
        "FROM encounter WHERE encounter_id = ?",
        (visit["followup_encounter_id"],),
    ).fetchone()
    assert enc["started_at"] == "2026-06-14T09:17:56Z"
    assert enc["ended_at"] == "2026-06-14T09:32:56Z"
    assert enc["encounter_type"] == "ambulatory"
    assert enc["place_of_service"] == "11"
    events = con.execute("SELECT COUNT(*) FROM workflow_event").fetchone()[0]
    assert events == 0


def test_apply_overrides_followup_date_and_class() -> None:
    """followup_date keeps time while changing date; followup_class updates type and POS."""
    con = connect(":memory:")
    load_ehr(con)
    visit = load_visit(demo_visit_path())
    visit["overrides"] = {"followup_date": "2026-06-13", "followup_class": "urgentcare"}

    apply_overrides(con, visit)

    enc = con.execute(
        "SELECT encounter_type, started_at, ended_at, place_of_service "
        "FROM encounter WHERE encounter_id = ?",
        ("37d59dbe-6090-c49b-699c-d545a6ccc4bb",),
    ).fetchone()
    assert enc["started_at"] == "2026-06-13T09:17:56Z"
    assert enc["ended_at"] == "2026-06-13T09:32:56Z"
    assert enc["encounter_type"] == "urgentcare"
    assert enc["place_of_service"] == "20"

    events = con.execute(
        "SELECT entity, entity_id, from_status, to_status, reason FROM workflow_event ORDER BY seq"
    ).fetchall()
    assert [tuple(r) for r in events] == [
        ("ehr_override", "37d59dbe-6090-c49b-699c-d545a6ccc4bb", None, "followup_date", "2026-06-13"),
        ("ehr_override", "37d59dbe-6090-c49b-699c-d545a6ccc4bb", None, "followup_class", "urgentcare"),
    ]


def test_apply_overrides_coverage_end_and_no_coverage() -> None:
    """coverage_end truncates active coverage and deletes later periods; no_coverage removes all."""
    con = connect(":memory:")
    load_ehr(con)
    visit = load_visit(demo_visit_path())
    pid = visit["patient_id"]

    con.execute(
        "INSERT INTO coverage (coverage_id, patient_id, payer_id, period_start, period_end) "
        "VALUES (?, ?, ?, ?, ?)",
        (f"{pid}:2026-12-25", pid, "MOCK-QHP-01", "2026-12-25", "2027-12-25"),
    )
    con.commit()

    visit_end = copy.deepcopy(visit)
    visit_end["overrides"] = {"coverage_end": "2026-06-20"}
    apply_overrides(con, visit_end)

    rows = con.execute(
        "SELECT period_start, period_end FROM coverage WHERE patient_id = ? ORDER BY period_start",
        (pid,),
    ).fetchall()
    assert len(rows) > 0
    assert all(r["period_end"] is not None and r["period_end"] <= "2026-06-20" for r in rows)
    assert rows[-1]["period_end"] == "2026-06-20"

    visit_none = copy.deepcopy(visit)
    visit_none["overrides"] = {"no_coverage": True}
    apply_overrides(con, visit_none)

    remaining = con.execute("SELECT COUNT(*) FROM coverage WHERE patient_id = ?", (pid,)).fetchone()[0]
    assert remaining == 0
    other_cov = con.execute("SELECT COUNT(*) FROM coverage WHERE patient_id != ?", (pid,)).fetchone()[0]
    assert other_cov > 0


def test_load_transcript_v01() -> None:
    """load_transcript inserts and returns 24 ordered TranscriptSegment rows with expected ms."""
    con = connect(":memory:")
    load_ehr(con)
    visit = load_visit(demo_visit_path())

    segments = load_transcript(con, visit)

    assert len(segments) == 24
    assert all(isinstance(s, TranscriptSegment) for s in segments)
    assert [s.segment_id for s in segments] == [seg[0] for seg in visit["segments"]]
    assert segments[0].segment_id == "s01"
    assert segments[0].speaker == "clinician"
    assert segments[0].start_ms == 0
    assert segments[0].end_ms == 7000
    assert segments[-1].segment_id == "s24"
    assert segments[-1].start_ms == 184000
    assert segments[-1].end_ms == 191000

    db_rows = con.execute(
        "SELECT segment_id, encounter_id, speaker, start_ms, end_ms, text "
        "FROM transcript_segment WHERE encounter_id = ? ORDER BY start_ms",
        (visit["followup_encounter_id"],),
    ).fetchall()
    assert len(db_rows) == 24
    assert db_rows[0]["segment_id"] == "s01"
    assert db_rows[-1]["segment_id"] == "s24"
