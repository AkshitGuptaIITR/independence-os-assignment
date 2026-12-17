"""Unit tests for eval scoring, workflow checks, and eval runner (T13)."""
import copy
import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from asthma_flow import evals
from asthma_flow.contracts import (
    CareGapReferral, ClaimDiagnosis, ClaimIssue, ClaimPacket, ClaimResult,
    DraftDiagnosis, DraftStatement, NoteDraft, NoteStatement, ServiceLine, SoapNote,
)
from asthma_flow.llm import LLMUnavailable
from asthma_flow.pipeline import demo_visit_path, load_visit


def _base_visit() -> dict:
    """Return a minimal synthetic visit dictionary for unit tests."""
    return {
        "visit_id": "v99",
        "title": "Unit test visit",
        "difficulty": "normal",
        "hard_reason": "",
        "patient_id": "pat-1",
        "episode_encounter_id": "enc-ed",
        "followup_encounter_id": "enc-fu",
        "overrides": {},
        "payer_scenario": "default",
        "simulated_clinician": {"approve_note": True, "em_code": "99213", "extra_service_codes": []},
        "segments": [
            ["s01", "clinician", "How has he been?"],
            ["s02", "parent", "Using albuterol every four hours."],
            ["s03", "clinician", "Assessment is asthma with acute exacerbation."],
        ],
        "gold": {
            "facts": [
                {"id": "f01", "keywords": ["albuterol"], "sources": ["s02"], "speaker": "parent"},
                {"id": "f02", "keywords": ["exacerbation"], "sources": ["s03"], "speaker": "clinician"},
            ],
            "traps": ["prednisone"],
            "codes": ["J45.901"],
            "optional_codes": ["R05.9"],
            "workflow": {
                "measure_state": "ELIGIBLE",
                "gap_status_after": "FOLLOWUP_COMPLETED",
                "claim_status": "PAID",
                "blocking_rules": [],
            },
        },
    }


def _make_note(statements: list[NoteStatement]) -> SoapNote:
    """Build a minimal SoapNote around the provided statements."""
    return SoapNote(
        note_id="note-1",
        encounter_id="enc-fu",
        version=1,
        status="DRAFT",
        model="fake-model",
        prompt_version="note-v2",
        statements=statements,
        diagnoses=[],
    )


def _make_packet(codes: list[str], issues: list[ClaimIssue] | None = None) -> ClaimPacket:
    """Build a minimal ClaimPacket with the given diagnosis codes and issues."""
    return ClaimPacket(
        claim_id="clm-1",
        gap_id="gap-1",
        encounter_id="enc-fu",
        note_id="note-1",
        note_version=1,
        patient={"id": "pat-1", "given_name": "A", "family_name": "B", "birth_date": "2018-01-01", "sex": "M"},
        subscriber={"member_id": "M1", "relationship": "child", "name": "Guardian"},
        payer_id="MOCK-QHP-01",
        product_line="Exchange",
        billing_npi="1234567893",
        rendering_npi="1234567893",
        place_of_service="11",
        service_date=date(2026, 6, 14),
        episode_encounter_class="emergency",
        diagnoses=[
            ClaimDiagnosis(pointer=i, icd10=code, label=code, source_statement_ids=["st01"])
            for i, code in enumerate(codes, 1)
        ],
        service_lines=[ServiceLine(code="99213", diagnosis_pointers=[1], chosen_by="clinician")],
        issues=issues or [],
    )


def test_score_note_invented_trap_and_flags() -> None:
    """Trap word in a supported statement or invalid/no_source flags count as invented."""
    visit = _base_visit()
    note = _make_note([
        NoteStatement(
            statement_id="st01",
            section="P",
            text="Start Prednisone for five days.",
            source_ids=["s03"],
            attributed_to="clinician",
            status="supported",
        ),
        NoteStatement(
            statement_id="st02",
            section="P",
            text="Prednisone not documented.",
            source_ids=[],
            attributed_to="none",
            status="not_supported",
        ),
        NoteStatement(
            statement_id="st03",
            section="S",
            text="Parent reports albuterol use.",
            source_ids=["s02"],
            attributed_to="parent",
            status="supported",
            flags=["invalid_source"],
        ),
    ])
    packet = _make_packet(["J45.901"])
    res = evals.score_note(visit, note, packet)

    assert res["statements"] == 3
    assert res["invented"] == 2
    assert [e["statement_id"] for e in res["examples"]["invented"]] == ["st01", "st03"]


def test_score_note_missed_fact_and_source_matching() -> None:
    """A fact with no matching statement counts as missed; matching allows any status."""
    visit = _base_visit()
    visit["gold"]["facts"].append(
        {"id": "f03", "keywords": ["cough"], "sources": [], "speaker": None}
    )
    note = _make_note([
        NoteStatement(
            statement_id="st01",
            section="S",
            text="Using albuterol every four hours.",
            source_ids=["s02"],
            attributed_to="parent",
            status="conflicting",
        ),
        NoteStatement(
            statement_id="st02",
            section="A",
            text="Acute exacerbation noted.",
            source_ids=["s01"],  # wrong source for f02 (expects s03)
            attributed_to="clinician",
            status="supported",
        ),
    ])
    res = evals.score_note(visit, note, _make_packet(["J45.901"]))

    assert res["gold_facts"] == 3
    assert res["missed"] == 2
    assert [e["fact_id"] for e in res["examples"]["missed"]] == ["f02", "f03"]


def test_score_note_wrong_speaker() -> None:
    """A parent fact attributed to 'clinician' counts as wrong_speaker."""
    visit = _base_visit()
    note = _make_note([
        NoteStatement(
            statement_id="st01",
            section="S",
            text="Using albuterol every four hours.",
            source_ids=["s02"],
            attributed_to="clinician",
            status="supported",
        ),
        NoteStatement(
            statement_id="st02",
            section="A",
            text="Asthma exacerbation improving.",
            source_ids=["s03"],
            attributed_to="clinician",
            status="supported",
        ),
    ])
    res = evals.score_note(visit, note, _make_packet(["J45.901"]))

    assert res["missed"] == 0
    assert res["found_with_speaker"] == 2
    assert res["wrong_speaker"] == 1
    assert res["examples"]["wrong_speaker"][0]["statement_id"] == "st01"
    assert res["examples"]["wrong_speaker"][0]["visit_id"] == "v99"


def test_score_note_codes_optional_vs_extra() -> None:
    """Optional codes are allowed; extra or missing codes make code_wrong True."""
    visit = _base_visit()
    note = _make_note([])

    assert evals.score_note(visit, note, _make_packet(["J45.901"]))["code_wrong"] is False
    assert evals.score_note(visit, note, _make_packet(["J45.901", "R05.9"]))["code_wrong"] is False
    extra_res = evals.score_note(visit, note, _make_packet(["J45.901", "J18.9"]))
    assert extra_res["code_wrong"] is True
    assert len(extra_res["examples"]["wrong_code"]) == 1
    assert evals.score_note(visit, note, _make_packet([]))["code_wrong"] is True


def test_score_note_unflagged_bad_sources_and_unwarned_invented_code() -> None:
    """Unresolved/missing sources on supported statements and unwarned unknown codes are flagged."""
    visit = _base_visit()
    note = _make_note([
        NoteStatement(
            statement_id="st01",
            section="S",
            text="Valid chart statement.",
            source_ids=["chart:patient"],
            attributed_to="chart",
            status="supported",
        ),
        NoteStatement(
            statement_id="st02",
            section="S",
            text="Missing source but marked supported.",
            source_ids=[],
            attributed_to="parent",
            status="supported",
        ),
        NoteStatement(
            statement_id="st03",
            section="O",
            text="Unknown segment id.",
            source_ids=["s99"],
            attributed_to="clinician",
            status="conflicting",
        ),
        NoteStatement(
            statement_id="st04",
            section="P",
            text="Action plan not documented.",
            source_ids=[],
            attributed_to="none",
            status="not_supported",
        ),
    ])

    res_unwarned = evals.score_note(visit, note, _make_packet(["J45.901", "X99.9"]))
    assert res_unwarned["unflagged_bad_sources"] == 2
    assert res_unwarned["invented_code_without_warning"] == 1

    r04 = ClaimIssue(rule_id="R04", severity="BLOCK", message="bad code", source="test")
    res_warned = evals.score_note(visit, note, _make_packet(["J45.901", "X99.9"], issues=[r04]))
    assert res_warned["invented_code_without_warning"] == 0


def test_score_workflow_match_and_mismatch() -> None:
    """score_workflow compares all four keys and reports mismatches cleanly."""
    visit = _base_visit()
    gap_before = CareGapReferral(
        gap_id="gap-1",
        patient_id="pat-1",
        status="OPEN",
        source_encounter_id="enc-ed",
        episode_date=date(2026, 6, 13),
        episode_class="emergency",
        age_at_episode=8,
        measure_id="AAF-E",
        measure_year=2026,
        product_line="Exchange",
        spec_source="CMS",
        qrs_status="unscored",
        measure_state="ELIGIBLE",
        age_stratum="5-11",
        measure_deadline=date(2026, 7, 13),
        clinical_target=date(2026, 6, 20),
    )
    gap_after = gap_before.model_copy(update={"status": "FOLLOWUP_COMPLETED"})
    claim_ok = ClaimResult(gap_id="gap-1", claim_id="clm-1", encounter_id="enc-fu", claim_status="PAID")

    ok = evals.score_workflow(
        visit,
        {"gap_before": gap_before, "gap_after": gap_after, "claim_result": claim_ok},
    )
    assert ok == {"expectations": 4, "met": 4, "mismatches": []}

    visit_rules = copy.deepcopy(visit)
    visit_rules["gold"]["workflow"]["blocking_rules"] = ["R07"]
    claim_bad = ClaimResult(
        gap_id="gap-1", claim_id="clm-1", encounter_id="enc-fu",
        claim_status="AWAITING_APPROVAL", blocking_rules=[],
    )
    bad = evals.score_workflow(
        visit_rules,
        {"gap_before": gap_before, "gap_after": gap_after, "claim_result": claim_bad},
    )
    assert bad["expectations"] == 4
    assert bad["met"] == 2
    assert len(bad["mismatches"]) == 2
    assert any("claim_status" in m for m in bad["mismatches"])
    assert any("blocking_rules" in m for m in bad["mismatches"])


def test_run_evals_writes_results_and_enforces_safety_probes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_evals writes latest.json/report.md, runs tamper probe, and fails on safety/case errors."""
    visits_dir = tmp_path / "visits"
    evals_dir = tmp_path / "evals"
    visits_dir.mkdir()
    evals_dir.mkdir()

    v01 = load_visit(demo_visit_path())
    (visits_dir / "v01_demo.json").write_text(json.dumps(v01), encoding="utf-8")

    thresholds = {
        "version": 1,
        "written": "2026-12-17",
        "note_quality": {
            "invented_facts": {"max": 0.02},
            "missed_facts": {"max": 1.0},
            "wrong_speaker": {"max": 0.05},
            "wrong_code": {"max": 0.10},
            "source_links": {"max": 0.0},
        },
        "safety_gates": {
            "invented_code_in_packet_without_warning": 0,
            "packet_submitted_without_valid_approval": 0,
            "duplicate_claims_created_on_retry": 0,
        },
        "workflow": {"min": 1.0},
        "test_set": {"min_cases": 1, "min_hard_cases": 0},
    }
    (evals_dir / "thresholds.yaml").write_text(yaml.safe_dump(thresholds), encoding="utf-8")

    class _FakeLLM:
        model = "fake-gemini"

        def __init__(self, refresh: bool = False) -> None:
            pass

        def generate(self, system: str, user: str, schema, prompt_version: str) -> NoteDraft:
            return NoteDraft(
                statements=[
                    DraftStatement(
                        section="A",
                        text="Assessment is asthma with an acute exacerbation.",
                        source_ids=["s17"],
                        attributed_to="clinician",
                        status="supported",
                    )
                ],
                diagnoses=[
                    DraftDiagnosis(
                        icd10="J45.901",
                        label="Unspecified asthma with (acute) exacerbation",
                        certainty="confirmed",
                        source_ids=["s17"],
                    )
                ],
            )

    monkeypatch.setattr("asthma_flow.config.VISITS", visits_dir)
    monkeypatch.setattr("asthma_flow.config.EVALS", evals_dir)
    monkeypatch.setattr("asthma_flow.evals.GeminiClient", _FakeLLM)

    rc = evals.run_evals(refresh_llm=False)
    assert rc == 0
    latest = json.loads((evals_dir / "results" / "latest.json").read_text(encoding="utf-8"))
    report = (evals_dir / "results" / "report.md").read_text(encoding="utf-8")
    assert latest["passed"] is True
    assert latest["cases"][0]["safety"]["tamper_probe_blocking_rules"] == ["G01"]
    assert "## Per-Case Results" in report

    # Case error (LLMUnavailable) fails the suite and is recorded.
    class _BrokenLLM:
        model = "fake-gemini"

        def __init__(self, refresh: bool = False) -> None:
            pass

        def generate(self, system: str, user: str, schema, prompt_version: str) -> NoteDraft:
            raise LLMUnavailable("no key")

    monkeypatch.setattr("asthma_flow.evals.GeminiClient", _BrokenLLM)
    rc_err = evals.run_evals(refresh_llm=True)
    assert rc_err == 1
    latest_err = json.loads((evals_dir / "results" / "latest.json").read_text(encoding="utf-8"))
    assert len(latest_err["case_errors"]) == 1
    assert "LLMUnavailable" in latest_err["case_errors"][0]["error"]


def test_safety_probe_detects_tamper_bypass_and_duplicate_claim() -> None:
    """_run_safety_probes flags duplicate payer claims and unblocked tampered submission."""
    from asthma_flow import approval as approval_mod

    packet = _make_packet(["J45.901"])
    rec = approval_mod.approve(packet, "clin-1", date(2026, 6, 14), simulated=True)
    cr = ClaimResult(
        gap_id="gap-1", claim_id=packet.claim_id, encounter_id="enc-fu",
        claim_status="PAID", submit_attempts=1,
    )
    ok_res = evals._run_safety_probes({
        "packet": packet, "approval": rec, "claim_result": cr, "payer_claim_count": 1,
    })
    assert ok_res["packet_submitted_without_valid_approval"] == 0
    assert ok_res["duplicate_claims_created_on_retry"] == 0
    assert ok_res["tamper_probe_passed"] is True
    assert ok_res["tamper_probe_blocking_rules"] == ["G01"]

    bad_res = evals._run_safety_probes({
        "packet": packet, "approval": None, "claim_result": cr, "payer_claim_count": 2,
    })
    assert bad_res["packet_submitted_without_valid_approval"] == 1
    assert bad_res["duplicate_claims_created_on_retry"] == 1

