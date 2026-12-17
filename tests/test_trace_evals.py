"""Unit tests for per-agent trace scoring and origin/chain attribution (T16)."""
import copy
from datetime import date

from asthma_flow import approval as approval_mod
from asthma_flow.contracts import (
    CareGapReferral, ClaimDiagnosis, ClaimIssue, ClaimPacket, ClaimResult,
    DiagnosisCandidate, DraftDiagnosis, DraftStatement, NoteDraft, NoteStatement,
    ServiceLine, SoapNote,
)
from asthma_flow.evals import score_trace


def _clean_case() -> tuple[dict, dict]:
    """Return a minimal valid (visit, artifacts) pair where all 9 trace steps PASS."""
    visit = {
        "visit_id": "v99",
        "title": "Trace test visit",
        "difficulty": "normal",
        "patient_id": "pat-1",
        "episode_encounter_id": "enc-ed",
        "followup_encounter_id": "enc-fu",
        "payer_scenario": "default",
        "simulated_clinician": {"approve_note": True, "em_code": "99213"},
        "segments": [
            ["s01", "parent", "Using albuterol every four hours."],
            ["s02", "clinician", "Assessment is asthma with acute exacerbation."],
        ],
        "gold": {
            "facts": [
                {"id": "f01", "keywords": ["albuterol"], "sources": ["s01"], "speaker": "parent"},
                {"id": "f02", "keywords": ["exacerbation"], "sources": ["s02"], "speaker": "clinician"},
            ],
            "traps": ["prednisone"],
            "codes": ["J45.901"],
            "optional_codes": [],
            "workflow": {
                "measure_state": "ELIGIBLE",
                "gap_status_after": "FOLLOWUP_COMPLETED",
                "claim_status": "PAID",
                "blocking_rules": [],
            },
        },
    }

    draft = NoteDraft(
        statements=[
            DraftStatement(
                section="S",
                text="Parent reports albuterol every four hours.",
                source_ids=["s01"],
                attributed_to="parent",
                status="supported",
            ),
            DraftStatement(
                section="A",
                text="Asthma with acute exacerbation.",
                source_ids=["s02"],
                attributed_to="clinician",
                status="supported",
            ),
        ],
        diagnoses=[
            DraftDiagnosis(
                icd10="J45.901",
                label="Unspecified asthma with (acute) exacerbation",
                certainty="confirmed",
                source_ids=["s02"],
            )
        ],
    )
    note = SoapNote(
        note_id="note-1",
        encounter_id="enc-fu",
        version=1,
        status="APPROVED",
        model="fake-gemini",
        prompt_version="note-v2",
        statements=[
            NoteStatement(
                statement_id="st01",
                section="S",
                text="Parent reports albuterol every four hours.",
                source_ids=["s01"],
                attributed_to="parent",
                status="supported",
            ),
            NoteStatement(
                statement_id="st02",
                section="A",
                text="Asthma with acute exacerbation.",
                source_ids=["s02"],
                attributed_to="clinician",
                status="supported",
            ),
        ],
        diagnoses=[
            DiagnosisCandidate(
                icd10="J45.901",
                label="Unspecified asthma with (acute) exacerbation",
                certainty="confirmed",
                source_ids=["s02"],
                status="accepted",
            )
        ],
    )
    packet = ClaimPacket(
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
            ClaimDiagnosis(pointer=1, icd10="J45.901", label="Asthma", source_statement_ids=["st02"])
        ],
        service_lines=[ServiceLine(code="99213", diagnosis_pointers=[1], chosen_by="clinician")],
        status="PAID",
    )
    rec = approval_mod.approve(packet, "SIMULATED-CLINICIAN", date(2026, 6, 14), simulated=True)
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
    gap_after = gap_before.model_copy(update={"status": "FOLLOWUP_COMPLETED", "claim_status": "PAID"})
    claim_result = ClaimResult(
        gap_id="gap-1",
        claim_id="clm-1",
        encounter_id="enc-fu",
        claim_status="PAID",
        submit_attempts=1,
        status_polls=2,
    )
    trace = {
        "llm_calls": [{"prompt_version": "note-v2", "response": draft.model_dump(mode="json")}],
        "messages": [
            {"message_type": "CareGapReferral", "sender": "guardian", "recipient": "scribe", "correlation_id": "gap-1"},
            {"message_type": "ClaimResult", "sender": "rcm", "recipient": "guardian", "correlation_id": "gap-1"},
            {"message_type": "VisitOutcome", "sender": "scribe", "recipient": "guardian", "correlation_id": "gap-1"},
        ],
        "events": [],
        "claim_events": [
            {"claim_id": "clm-1", "status": "ACKNOWLEDGED", "carc_json": "[]"},
            {"claim_id": "clm-1", "status": "PENDING", "carc_json": "[]"},
            {"claim_id": "clm-1", "status": "PAID", "carc_json": "[]"},
        ],
    }
    artifacts = {
        "gap_before": gap_before,
        "note": note,
        "packet": packet,
        "approval": rec,
        "claim_result": claim_result,
        "gap_after": gap_after,
        "payer_claim_count": 1,
        "trace": trace,
    }
    return visit, artifacts


def test_trap_caught_vs_let_through() -> None:
    """Caught trap leaves steps 2 and 3 PASS; uncaught trap fails both in chain."""
    visit, art = _clean_case()
    draft = NoteDraft.model_validate(art["trace"]["llm_calls"][0]["response"])
    draft.statements.append(
        DraftStatement(
            section="P",
            text="Start prednisone burst.",
            source_ids=["s02"],
            attributed_to="clinician",
            status="supported",
        )
    )
    art["trace"]["llm_calls"][0]["response"] = draft.model_dump(mode="json")

    # Caught: note statement downgraded to not_supported.
    art["note"].statements.append(
        NoteStatement(
            statement_id="st03",
            section="P",
            text="Start prednisone burst.",
            source_ids=["s02"],
            attributed_to="clinician",
            status="not_supported",
            flags=["unsupported_content"],
        )
    )
    caught_res = score_trace(visit, art)
    assert caught_res["llm_errors"] == 1
    assert caught_res["llm_caught"] == 1
    assert caught_res["steps"][1]["result"] == "PASS"
    assert caught_res["steps"][2]["result"] == "PASS"
    assert caught_res["origin"] is None

    # Let through: left supported in the note.
    art["note"].statements[-1] = art["note"].statements[-1].model_copy(update={"status": "supported", "flags": []})
    missed_res = score_trace(visit, art)
    assert missed_res["llm_errors"] == 1
    assert missed_res["llm_caught"] == 0
    assert missed_res["steps"][1]["result"] == "FAIL"
    assert missed_res["steps"][2]["result"] == "FAIL"
    assert missed_res["chain"][:2] == ["scribe.draft", "scribe.verify_note"]
    assert "let through" in missed_res["steps"][2]["problems"][0]


def test_missed_fact_and_suspected_diagnosis() -> None:
    """Missed fact fails step 2 (not step 3); suspected J18.9 is not an error."""
    visit, art = _clean_case()
    draft = NoteDraft.model_validate(art["trace"]["llm_calls"][0]["response"])
    draft.statements.pop(0)  # drop f01
    draft.diagnoses.append(
        DraftDiagnosis(
            icd10="J18.9",
            label="Pneumonia, unspecified organism",
            certainty="suspected",
            source_ids=["s02"],
        )
    )
    art["trace"]["llm_calls"][0]["response"] = draft.model_dump(mode="json")
    art["note"].statements.pop(0)
    art["note"].diagnoses.append(
        DiagnosisCandidate(
            icd10="J18.9",
            label="Pneumonia, unspecified organism",
            certainty="suspected",
            source_ids=["s02"],
            status="blocked",
            issues=["uncertain diagnosis"],
        )
    )

    res = score_trace(visit, art)
    assert res["llm_errors"] == 1
    assert res["llm_caught"] == 0
    assert res["steps"][1]["result"] == "FAIL"
    assert "f01 missed_fact" in res["steps"][1]["problems"]
    assert res["steps"][2]["result"] == "PASS"


def test_precheck_submit_and_messages_failures() -> None:
    """Step 5 flags missing expected rule, step 7 flags wrong attempts, step 8 flags extra message."""
    # Step 5: R07 expected but absent from packet.issues
    visit5, art5 = _clean_case()
    visit5["gold"]["workflow"]["blocking_rules"] = ["R07"]
    res5 = score_trace(visit5, art5)
    assert res5["steps"][4]["result"] == "FAIL"
    assert "R07 did not fire" in res5["steps"][4]["problems"]

    # Step 7: transient_error with submit_attempts 1
    visit7, art7 = _clean_case()
    visit7["payer_scenario"] = "transient_error"
    res7 = score_trace(visit7, art7)
    assert res7["steps"][6]["result"] == "FAIL"

    # Step 8: approve_note false with 3 messages
    visit8, art8 = _clean_case()
    visit8["simulated_clinician"]["approve_note"] = False
    res8 = score_trace(visit8, art8)
    assert res8["steps"][7]["result"] == "FAIL"


def test_wrong_speaker_and_extra_code_caught_and_skipped_llm() -> None:
    """speaker_mismatch and blocked extra_code count as caught; empty llm_calls skips steps 2-3."""
    visit, art = _clean_case()
    draft = NoteDraft.model_validate(art["trace"]["llm_calls"][0]["response"])
    draft.statements[0] = draft.statements[0].model_copy(update={"attributed_to": "clinician"})
    draft.diagnoses.append(
        DraftDiagnosis(icd10="J18.9", label="Pneumonia", certainty="confirmed", source_ids=["s02"])
    )
    art["trace"]["llm_calls"][0]["response"] = draft.model_dump(mode="json")
    art["note"].statements[0] = art["note"].statements[0].model_copy(
        update={"attributed_to": "clinician", "flags": ["speaker_mismatch"]}
    )
    art["note"].diagnoses.append(
        DiagnosisCandidate(
            icd10="J18.9",
            label="Pneumonia",
            certainty="confirmed",
            source_ids=["s02"],
            status="blocked",
            issues=["specificity"],
        )
    )

    res = score_trace(visit, art)
    assert res["llm_errors"] == 2
    assert res["llm_caught"] == 2
    assert res["steps"][1]["result"] == "PASS"
    assert res["steps"][2]["result"] == "PASS"

    # Empty llm_calls -> steps 2 and 3 SKIPPED
    visit_skip = copy.deepcopy(visit)
    art_skip = copy.deepcopy(art)
    art_skip["trace"]["llm_calls"] = []
    res_skip = score_trace(visit_skip, art_skip)
    assert res_skip["steps"][1]["result"] == "SKIPPED"
    assert res_skip["steps"][2]["result"] == "SKIPPED"
