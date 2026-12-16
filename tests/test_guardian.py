"""Guardian tests: AAF-E episode detection, eligibility, exclusions, and idempotency (T03)."""
from datetime import date

from asthma_flow.guardian import _merge, find_gaps
from asthma_flow.store import connect, load_ehr


def test_find_gaps_as_of_demo_date() -> None:
    """find_gaps(date(2026, 6, 13)) returns 5 gaps with the demo patient OPEN."""
    con = connect(":memory:")
    load_ehr(con)

    gaps = find_gaps(con, date(2026, 6, 13))
    assert len(gaps) == 5

    demo = next(g for g in gaps if g.patient_id == "37d59dbe-6090-c49b-2bc8-f203b73951dd")
    assert demo.source_encounter_id == "37d59dbe-6090-c49b-ef9c-ac5055e23009"
    assert demo.episode_date == date(2026, 6, 13)
    assert demo.episode_class == "emergency"
    assert demo.age_at_episode == 8
    assert demo.age_stratum == "5-11"
    assert demo.measure_state == "ELIGIBLE"
    assert demo.status == "OPEN"
    assert demo.measure_deadline == date(2026, 7, 13)
    assert demo.clinical_target == date(2026, 6, 20)
    assert demo.numerator_met is False
    assert any(e.kind == "encounter" and e.ref == demo.source_encounter_id for e in demo.evidence)
    assert any(e.kind == "coverage" for e in demo.evidence)


def test_find_gaps_as_of_year_end() -> None:
    """find_gaps(date(2026, 12, 17)) returns all 7 gaps with expected states and statuses."""
    con = connect(":memory:")
    load_ehr(con)

    gaps = find_gaps(con, date(2026, 12, 17))
    assert len(gaps) == 7

    by_prefix = {g.patient_id[:8]: g for g in gaps}
    expected = [
        ("bec25def", date(2026, 1, 15), 4, "NOT_ELIGIBLE", "FOLLOWUP_COMPLETED", False),
        ("b9749922", date(2026, 2, 18), 6, "ELIGIBLE", "FOLLOWUP_COMPLETED", True),
        ("17cb5ccc", date(2026, 2, 21), 9, "ELIGIBLE", "FOLLOWUP_COMPLETED", True),
        ("d11d0f5f", date(2026, 4, 20), 5, "ELIGIBLE", "FOLLOWUP_COMPLETED", True),
        ("37d59dbe", date(2026, 6, 13), 8, "ELIGIBLE", "FOLLOWUP_COMPLETED", True),
        ("7caa3df3", date(2026, 9, 27), 8, "ELIGIBLE", "FOLLOWUP_COMPLETED", True),
        ("46ee9d82", date(2026, 10, 17), 10, "ELIGIBLE", "FOLLOWUP_COMPLETED", True),
    ]
    for prefix, ep_date, age, m_state, status, num_met in expected:
        g = by_prefix[prefix]
        assert g.episode_date == ep_date
        assert g.age_at_episode == age
        assert g.measure_state == m_state
        assert g.status == status
        assert g.numerator_met is num_met

    assert any("age 4" in r for r in by_prefix["bec25def"].reasons)
    assert by_prefix["bec25def"].age_stratum is None


def test_find_gaps_idempotent() -> None:
    """Calling find_gaps twice with the same as_of returns identical gap_ids and 7 rows."""
    con = connect(":memory:")
    load_ehr(con)

    first = find_gaps(con, date(2026, 12, 17))
    second = find_gaps(con, date(2026, 12, 17))

    assert [g.gap_id for g in first] == [g.gap_id for g in second]
    count = con.execute("SELECT COUNT(*) FROM care_gap").fetchone()[0]
    assert count == 7


def test_missing_coverage_gives_needs_review() -> None:
    """Deleting coverage rows before find_gaps yields NEEDS_REVIEW."""
    con = connect(":memory:")
    load_ehr(con)
    con.execute("DELETE FROM coverage WHERE patient_id = ?", ("37d59dbe-6090-c49b-2bc8-f203b73951dd",))
    con.commit()

    gaps = find_gaps(con, date(2026, 6, 13))
    demo = next(g for g in gaps if g.patient_id == "37d59dbe-6090-c49b-2bc8-f203b73951dd")
    assert demo.measure_state == "NEEDS_REVIEW"
    assert demo.status == "NEEDS_REVIEW"
    assert "no coverage data" in demo.reasons


def test_merge_adjacent_periods() -> None:
    """_merge joins periods separated by 1 day into a single continuous period."""
    merged = _merge([
        (date(2025, 5, 4), date(2026, 5, 3)),
        (date(2026, 5, 4), date(2027, 5, 3)),
    ])
    assert merged == [(date(2025, 5, 4), date(2027, 5, 3))]
