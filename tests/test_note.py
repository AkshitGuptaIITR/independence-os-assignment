"""Scribe SOAP note verification and drafting tests (T06)."""
import json
from datetime import date

from asthma_flow.contracts import DraftDiagnosis, DraftStatement, NoteDraft, TranscriptSegment
from asthma_flow.guardian import find_gaps
from asthma_flow.scribe import build_note_input, draft_note, verify_note
from asthma_flow.store import connect, load_ehr

DEMO_PATIENT = "37d59dbe-6090-c49b-2bc8-f203b73951dd"
DEMO_FOLLOWUP = "37d59dbe-6090-c49b-699c-d545a6ccc4bb"


def _sample_segments() -> list[TranscriptSegment]:
    """Two-segment transcript fixture from T06."""
    return [
        TranscriptSegment(
            segment_id="s01",
            encounter_id=DEMO_FOLLOWUP,
            speaker="clinician",
            start_ms=0,
            end_ms=7000,
            text="Assessment: asthma with an acute exacerbation",
        ),
        TranscriptSegment(
            segment_id="s02",
            encounter_id=DEMO_FOLLOWUP,
            speaker="parent",
            start_ms=8000,
            end_ms=15000,
            text="He takes Flovent",
        ),
    ]


def _sample_facts() -> list[dict]:
    """Chart fact fixture from T06."""
    return [{"id": "chart:med:896001", "text": "fluticasone propionate [Flovent]"}]


def _sample_draft() -> NoteDraft:
    """Draft exercising statement flags and diagnosis checks."""
    return NoteDraft(
        statements=[
            DraftStatement(
                section="S",
                text="Parent reports he takes Flovent.",
                source_ids=["s02"],
                attributed_to="parent",
                status="supported",
            ),
            DraftStatement(
                section="S",
                text="Clinician statement misattributed to s02.",
                source_ids=["s02"],
                attributed_to="clinician",
                status="supported",
            ),
            DraftStatement(
                section="O",
                text="PEFR 300.",
                source_ids=["s99"],
                attributed_to="clinician",
                status="supported",
            ),
            DraftStatement(
                section="O",
                text="Active Flovent on chart.",
                source_ids=["chart:med:896001"],
                attributed_to="chart",
                status="supported",
            ),
        ],
        diagnoses=[
            DraftDiagnosis(
                icd10="J45.901",
                label="Unspecified asthma with (acute) exacerbation",
                certainty="confirmed",
                source_ids=["s01"],
            ),
            DraftDiagnosis(
                icd10="J18.9",
                label="Pneumonia, unspecified organism",
                certainty="suspected",
                source_ids=["s01"],
            ),
            DraftDiagnosis(
                icd10="E11.9",
                label="Type 2 diabetes mellitus without complications",
                certainty="confirmed",
                source_ids=["s01"],
            ),
            DraftDiagnosis(
                icd10="J45.909",
                label="Unspecified asthma, uncomplicated",
                certainty="confirmed",
                source_ids=["s02"],
            ),
            DraftDiagnosis(
                icd10="J45.901",
                label="Duplicate asthma code",
                certainty="confirmed",
                source_ids=["s01"],
            ),
        ],
    )


def test_build_note_input_structure() -> None:
    """build_note_input returns JSON with service_date, chart_facts, transcript, and allowed_codes."""
    raw = build_note_input(_sample_segments(), _sample_facts(), date(2026, 6, 14))
    data = json.loads(raw)
    assert data["service_date"] == "2026-06-14"
    assert data["chart_facts"] == _sample_facts()
    assert data["transcript"][0] == {
        "id": "s01",
        "speaker": "clinician",
        "text": "Assessment: asthma with an acute exacerbation",
    }
    assert "J45.901" in data["allowed_codes"]


def test_verify_note_statements_and_diagnoses() -> None:
    """verify_note flags invalid/missing sources and speaker mismatches and blocks disallowed diagnoses."""
    note = verify_note(
        _sample_draft(),
        _sample_segments(),
        _sample_facts(),
        note_id="note-1",
        encounter_id=DEMO_FOLLOWUP,
        service_date=date(2026, 6, 14),
        model="fake-model",
    )

    st1, st2, st3, st4 = note.statements
    assert [s.statement_id for s in note.statements] == ["st01", "st02", "st03", "st04"]
    assert st1.flags == []
    assert st1.status == "supported"
    assert st2.flags == ["speaker_mismatch"]
    assert st3.source_ids == []
    assert st3.status == "not_supported"
    assert set(st3.flags) == {"invalid_source", "no_source"}
    assert st4.flags == []

    assert len(note.diagnoses) == 4
    d_j45_901, d_j18_9, d_e11_9, d_j45_909 = note.diagnoses
    assert d_j45_901.icd10 == "J45.901"
    assert d_j45_901.status == "accepted"
    assert d_j45_901.issues == []

    assert d_j18_9.icd10 == "J18.9"
    assert d_j18_9.status == "blocked"
    assert "IV.H" in d_j18_9.issues[0]

    assert d_e11_9.icd10 == "E11.9"
    assert d_e11_9.status == "blocked"
    assert "code table" in d_e11_9.issues[0]

    assert d_j45_909.icd10 == "J45.909"
    assert d_j45_909.status == "blocked"
    assert "no clinician statement" in d_j45_909.issues[0]


def test_verify_note_blocks_pre_valid_from_service_date() -> None:
    """Diagnoses before icd10cm_subset valid_from are blocked."""
    draft = NoteDraft(
        statements=[],
        diagnoses=[
            DraftDiagnosis(
                icd10="J45.901",
                label="Unspecified asthma with (acute) exacerbation",
                certainty="confirmed",
                source_ids=["s01"],
            )
        ],
    )
    note = verify_note(
        draft, _sample_segments(), _sample_facts(),
        note_id="note-early", encounter_id=DEMO_FOLLOWUP,
        service_date=date(2025, 9, 30), model="fake-model",
    )
    assert note.diagnoses[0].status == "blocked"
    assert "date of service" in note.diagnoses[0].issues[0]


class _FakeLLM:
    """Fake LLM returning a fixed NoteDraft."""

    model = "fake-gemini"

    def __init__(self, draft: NoteDraft):
        self._draft = draft

    def generate(self, system: str, user: str, schema, prompt_version: str) -> NoteDraft:
        return self._draft


def test_draft_note_saves_to_sqlite() -> None:
    """draft_note calls llm.generate, verifies the draft, and writes note/note_statement/diagnosis rows."""
    con = connect(":memory:")
    load_ehr(con)
    gaps = find_gaps(con, date(2026, 6, 13))
    demo = next(g for g in gaps if g.patient_id == DEMO_PATIENT)

    llm = _FakeLLM(_sample_draft())
    note = draft_note(con, demo, DEMO_FOLLOWUP, _sample_segments(), llm)

    assert note.note_id == f"note-{DEMO_FOLLOWUP}"
    assert note.status == "DRAFT"

    note_row = con.execute("SELECT * FROM note WHERE note_id = ?", (note.note_id,)).fetchone()
    assert note_row["status"] == "DRAFT"
    assert note_row["model"] == "fake-gemini"

    stmt_rows = con.execute(
        "SELECT * FROM note_statement WHERE note_id = ? ORDER BY statement_id",
        (note.note_id,),
    ).fetchall()
    assert len(stmt_rows) == 4
    assert json.loads(stmt_rows[2]["flags_json"]) == ["invalid_source", "no_source"]

    diag_rows = con.execute(
        "SELECT * FROM diagnosis WHERE note_id = ?",
        (note.note_id,),
    ).fetchall()
    assert len(diag_rows) == 4
    primary = [r for r in diag_rows if r["is_primary"] == 1]
    assert len(primary) == 1
    assert primary[0]["icd10_code"] == "J45.901"
    assert primary[0]["status"] == "accepted"
