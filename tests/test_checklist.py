"""Scribe pre-visit checklist and chart facts tests (T04)."""
import re
from datetime import date

from asthma_flow.guardian import find_gaps
from asthma_flow.scribe import build_checklist, chart_facts
from asthma_flow.store import connect, load_ehr

DEMO_PATIENT = "37d59dbe-6090-c49b-2bc8-f203b73951dd"
DEMO_EPISODE = "37d59dbe-6090-c49b-ef9c-ac5055e23009"


def test_chart_facts_demo_patient() -> None:
    """chart_facts returns expected active conditions, meds, allergies, patient, and episode."""
    con = connect(":memory:")
    load_ehr(con)

    facts = {f["id"]: f["text"] for f in chart_facts(con, DEMO_PATIENT, date(2026, 6, 13))}
    assert facts["chart:patient"] == "8-year-old male"

    for code in ("896001", "859088", "997488", "1870230"):
        assert f"chart:med:{code}" in facts
    assert "Flovent" in facts["chart:med:896001"]
    assert "Ventolin" in facts["chart:med:859088"]

    for code in ("233678006", "367498001", "24079001"):
        assert f"chart:cond:{code}" in facts
    assert "chart:cond:10509002" not in facts

    for code in ("260147004", "264287008", "84489001"):
        assert f"chart:allergy:{code}" in facts

    assert f"chart:enc:{DEMO_EPISODE}" in facts
    assert "MOUNT AUBURN HOSPITAL" in facts[f"chart:enc:{DEMO_EPISODE}"]


def test_build_checklist_demo_patient() -> None:
    """build_checklist builds categorized items in order with no treatment advice."""
    con = connect(":memory:")
    load_ehr(con)
    gaps = find_gaps(con, date(2026, 6, 13))
    demo = next(g for g in gaps if g.patient_id == DEMO_PATIENT)

    checklist = build_checklist(con, demo)
    assert checklist.gap_id == demo.gap_id
    assert checklist.patient_id == DEMO_PATIENT

    med_items = [i for i in checklist.items if i.category == "medications"]
    assert any(i.text.startswith("Controller: ") and i.source_ids == ["chart:med:896001"] for i in med_items)
    assert any(i.text.startswith("Reliever: ") and i.source_ids == ["chart:med:859088"] for i in med_items)
    assert not any("No controller" in i.text for i in med_items)

    measure_items = [i for i in checklist.items if i.category == "measure"]
    assert len(measure_items) == 1
    assert "2026-07-13" in measure_items[0].text
    assert "2026-06-20" in measure_items[0].text

    cov_items = [i for i in checklist.items if i.category == "coverage"]
    assert len(cov_items) == 1
    assert cov_items[0].source_ids[0].startswith("chart:coverage:")

    ask_items = [i for i in checklist.items if i.category == "ask" and i.kind == "to_ask"]
    assert len(ask_items) == 7

    for item in checklist.items:
        low = item.text.lower()
        assert not re.search(r"\b(prescribe|increase|start)\b", low)


def test_build_checklist_stopped_controller_emits_conflict() -> None:
    """A controller stopped before the episode with no active controller emits kind='conflict' (P3-9)."""
    con = connect(":memory:")
    load_ehr(con)
    con.execute(
        "DELETE FROM medication WHERE patient_id = ? AND code = ? AND stop IS NULL",
        (DEMO_PATIENT, "896001"),
    )
    con.commit()

    gaps = find_gaps(con, date(2026, 6, 13))
    demo = next(g for g in gaps if g.patient_id == DEMO_PATIENT)
    checklist = build_checklist(con, demo)

    conflicts = [i for i in checklist.items if i.kind == "conflict"]
    assert len(conflicts) == 1
    assert conflicts[0].category == "medications"
    assert conflicts[0].source_ids == ["chart:med:896001"]
    assert "Stopped controller" in conflicts[0].text


def test_build_checklist_missing_controller_and_coverage() -> None:
    """Missing controller and missing coverage produce missing checklist items."""
    con = connect(":memory:")
    load_ehr(con)
    con.execute("DELETE FROM medication WHERE patient_id = ? AND code = ?", (DEMO_PATIENT, "896001"))
    con.execute("DELETE FROM coverage WHERE patient_id = ?", (DEMO_PATIENT,))
    con.commit()

    gaps = find_gaps(con, date(2026, 6, 13))
    demo = next(g for g in gaps if g.patient_id == DEMO_PATIENT)
    checklist = build_checklist(con, demo)

    assert any(
        i.category == "medications" and i.kind == "missing" and "No controller" in i.text
        for i in checklist.items
    )
    assert any(
        i.category == "coverage" and i.kind == "missing" and "No active coverage" in i.text
        for i in checklist.items
    )
    measure_item = next(i for i in checklist.items if i.category == "measure")
    assert "no coverage data" in measure_item.text
