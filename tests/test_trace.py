"""Trace capture tests for run_visit and _write_artifacts (T15)."""
import json
from pathlib import Path

from asthma_flow.config import VISITS
from asthma_flow.contracts import DraftDiagnosis, DraftStatement, NoteDraft
from asthma_flow.pipeline import demo_visit_path, load_visit, run_visit


class _FakeLLM:
    """Deterministic fake LLM returning a fixed NoteDraft for trace tests."""

    model = "fake-gemini"

    def __init__(self, assessment_seg_id: str = "s17") -> None:
        """Store the clinician assessment segment id to cite."""
        self.draft = NoteDraft(
            statements=[
                DraftStatement(
                    section="A",
                    text="Assessment is asthma with an acute exacerbation, improving.",
                    source_ids=[assessment_seg_id],
                    attributed_to="clinician",
                    status="supported",
                )
            ],
            diagnoses=[
                DraftDiagnosis(
                    icd10="J45.901",
                    label="Unspecified asthma with (acute) exacerbation",
                    certainty="confirmed",
                    source_ids=[assessment_seg_id],
                )
            ],
        )

    def generate(self, system: str, user: str, schema, prompt_version: str) -> NoteDraft:
        """Return the fixed NoteDraft."""
        return self.draft


def test_run_visit_v01_captures_full_trace(tmp_path: Path) -> None:
    """v01 trace records llm_calls (no prompt text), messages, claim_events, events, and trace.json."""
    visit = load_visit(demo_visit_path())
    llm = _FakeLLM("s17")

    artifacts = run_visit(visit, llm, db_path=":memory:", out_dir=tmp_path)
    trace = artifacts["trace"]

    assert len(trace["llm_calls"]) == 1
    assert set(trace["llm_calls"][0].keys()) == {"prompt_version", "response"}
    assert trace["llm_calls"][0]["response"] == llm.draft.model_dump(mode="json")

    assert [(m["message_type"], m["sender"], m["recipient"]) for m in trace["messages"]] == [
        ("CareGapReferral", "guardian", "scribe"),
        ("ClaimResult", "rcm", "guardian"),
        ("VisitOutcome", "scribe", "guardian"),
    ]

    assert [e["status"] for e in trace["claim_events"]] == ["ACKNOWLEDGED", "PENDING", "PAID"]

    claim_id = artifacts["packet"].claim_id
    claim_transitions = [
        (ev["from_status"], ev["to_status"])
        for ev in trace["events"]
        if ev["entity"] == "claim" and ev["entity_id"] == claim_id
    ]
    assert claim_transitions == [
        ("DRAFT", "AWAITING_APPROVAL"),
        ("AWAITING_APPROVAL", "APPROVED"),
        ("APPROVED", "SUBMITTED"),
        ("SUBMITTED", "ACKNOWLEDGED"),
        ("ACKNOWLEDGED", "PENDING"),
        ("PENDING", "PAID"),
    ]

    gap_id = artifacts["gap_before"].gap_id
    gap_events = [
        ev for ev in trace["events"]
        if ev["entity"] == "care_gap" and ev["entity_id"] == gap_id
    ]
    assert [(ev["from_status"], ev["to_status"]) for ev in gap_events] == [
        (None, "OPEN"),
        ("OPEN", "FOLLOWUP_COMPLETED"),
    ]
    assert gap_events[1]["reason"] == "follow-up completed"

    trace_file = tmp_path / "trace.json"
    assert trace_file.exists()
    assert json.loads(trace_file.read_text(encoding="utf-8")) == trace


def test_run_visit_v08_not_approved_trace() -> None:
    """v08 (approve_note=False) records 2 messages (no VisitOutcome) and empty claim_events."""
    visit = load_visit(VISITS / "v08_not_approved_d11d0f5f.json")
    llm = _FakeLLM("s08")

    artifacts = run_visit(visit, llm, db_path=":memory:")
    trace = artifacts["trace"]

    assert [(m["message_type"], m["sender"], m["recipient"]) for m in trace["messages"]] == [
        ("CareGapReferral", "guardian", "scribe"),
        ("ClaimResult", "rcm", "guardian"),
    ]
    assert trace["claim_events"] == []
