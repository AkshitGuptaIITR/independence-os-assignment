"""End-to-end pipeline tests with a fake LLM (T11)."""
import copy
from pathlib import Path

from asthma_flow.contracts import DraftDiagnosis, DraftStatement, NoteDraft
from asthma_flow.pipeline import demo_visit_path, load_visit, run_visit


class _FakeLLM:
    """Deterministic fake LLM returning a fixed valid NoteDraft for v01."""

    model = "fake-gemini"

    def __init__(self) -> None:
        """Initialize captured prompt state."""
        self.last_user = ""

    def generate(self, system: str, user: str, schema, prompt_version: str) -> NoteDraft:
        """Return a fixed NoteDraft with clinician-cited J45.901 and supported statements."""
        self.last_user = user
        return NoteDraft(
            statements=[
                DraftStatement(
                    section="S",
                    text="Parent reports giving albuterol every four hours since discharge.",
                    source_ids=["s06"],
                    attributed_to="parent",
                    status="supported",
                ),
                DraftStatement(
                    section="O",
                    text="Oxygen saturation is 97 percent and breathing rate is 22 with scattered wheezes.",
                    source_ids=["s15"],
                    attributed_to="clinician",
                    status="supported",
                ),
                DraftStatement(
                    section="A",
                    text="Assessment is asthma with an acute exacerbation, improving.",
                    source_ids=["s17"],
                    attributed_to="clinician",
                    status="supported",
                ),
                DraftStatement(
                    section="P",
                    text="Continue albuterol two puffs every four hours as needed.",
                    source_ids=["s18"],
                    attributed_to="clinician",
                    status="supported",
                ),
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


def test_run_visit_v01_end_to_end(tmp_path: Path, capsys) -> None:
    """run_visit on v01 closes the gap, pays the claim, prints SIMULATED approval, and writes out_dir."""
    visit = load_visit(demo_visit_path())
    llm = _FakeLLM()
    db_path = tmp_path / "demo.sqlite"

    artifacts = run_visit(visit, llm, db_path=db_path, interactive=False, out_dir=tmp_path)
    out = capsys.readouterr().out

    assert "gap_status_after" not in llm.last_user
    assert artifacts["gap_before"].status == "OPEN"
    assert artifacts["gap_before"].measure_state == "ELIGIBLE"
    assert "J45.901" in [d.icd10 for d in artifacts["packet"].diagnoses]
    assert artifacts["approval"] is not None
    assert artifacts["approval"].simulated is True
    assert "SIMULATED CLINICIAN APPROVAL" in out
    assert artifacts["approval"].content_hash in out
    assert artifacts["claim_result"].claim_status == "PAID"
    assert artifacts["gap_after"].status == "FOLLOWUP_COMPLETED"
    assert artifacts["gap_after"].claim_status == "PAID"
    assert artifacts["gap_after"].numerator_met is True
    assert artifacts["payer_claim_count"] == 1

    expected_files = (
        "gap_before.json", "checklist.json", "checklist.md", "note.json", "note.md",
        "packet.json", "approval.json", "claim_result.json", "outcome.json",
        "gap_after.json", "demo.sqlite",
    )
    for name in expected_files:
        assert (tmp_path / name).exists(), f"Missing artifact: {name}"

    note_md = (tmp_path / "note.md").read_text(encoding="utf-8")
    assert "[sources: s17]" in note_md
    assert "accepted" in note_md


def test_run_visit_missing_em_code_blocks_claim_but_completes_gap() -> None:
    """With em_code=None, R13 blocks claim submission while the approved note closes the gap."""
    visit = copy.deepcopy(load_visit(demo_visit_path()))
    visit["simulated_clinician"]["em_code"] = None
    llm = _FakeLLM()

    artifacts = run_visit(visit, llm)

    assert artifacts["packet"].status == "VALIDATION_FAILED"
    assert "R13" in [iss.rule_id for iss in artifacts["packet"].issues if iss.severity == "BLOCK"]
    assert artifacts["approval"] is None
    assert artifacts["claim_result"].claim_status == "VALIDATION_FAILED"
    assert "R13" in artifacts["claim_result"].blocking_rules
    assert artifacts["payer_claim_count"] == 0
    assert artifacts["outcome"] is not None
    assert artifacts["outcome"].note_approved is True
    assert artifacts["gap_after"].status == "FOLLOWUP_COMPLETED"
    assert artifacts["gap_after"].claim_status == "VALIDATION_FAILED"
