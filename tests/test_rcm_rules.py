"""RCM NPI check-digit and precheck rules R01-R13, W01 tests (T08)."""
from datetime import date

import pytest

from asthma_flow.config import cfg
from asthma_flow.contracts import ClaimDiagnosis, DiagnosisCandidate, NoteStatement, ServiceLine, SoapNote
from asthma_flow.guardian import find_gaps
from asthma_flow.rcm import npi_check_digit_ok, precheck
from asthma_flow.scribe import build_claim_packet
from asthma_flow.store import connect, load_ehr

DEMO_PATIENT = "37d59dbe-6090-c49b-2bc8-f203b73951dd"
DEMO_FOLLOWUP = "37d59dbe-6090-c49b-699c-d545a6ccc4bb"
SUBMIT_ON = date(2026, 6, 15)


def _clean_fixture():
    """Return (con, packet, note) for a clean demo-child claim."""
    con = connect(":memory:")
    load_ehr(con)
    demo = next(
        g for g in find_gaps(con, date(2026, 6, 13)) if g.patient_id == DEMO_PATIENT
    )
    note = SoapNote(
        note_id=f"note-{DEMO_FOLLOWUP}",
        encounter_id=DEMO_FOLLOWUP,
        version=1,
        status="DRAFT",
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
    return con, packet, note


def _block_rules(issues) -> set[str]:
    """Return rule_ids of BLOCK issues."""
    return {i.rule_id for i in issues if i.severity == "BLOCK"}


def test_npi_check_digit_ok() -> None:
    """Valid and invalid NPIs match CMS Luhn check with 80840 prefix."""
    assert npi_check_digit_ok("1234567893") is True
    assert npi_check_digit_ok("9999900019") is True
    assert npi_check_digit_ok("9999996496") is True
    assert npi_check_digit_ok("9999900018") is False
    assert npi_check_digit_ok("12345") is False


def test_clean_packet_has_no_blocks() -> None:
    """Clean demo packet produces no BLOCK issues."""
    con, packet, note = _clean_fixture()
    issues = precheck(con, packet, note, SUBMIT_ON)
    assert _block_rules(issues) == set()
    assert issues == []


def test_r01_missing_member_id() -> None:
    con, packet, note = _clean_fixture()
    packet.subscriber["member_id"] = None
    assert "R01" in _block_rules(precheck(con, packet, note, SUBMIT_ON))


def test_r02_invalid_billing_npi() -> None:
    con, packet, note = _clean_fixture()
    packet.billing_npi = "9999900018"
    assert "R02" in _block_rules(precheck(con, packet, note, SUBMIT_ON))


def test_r03_no_coverage_on_service_date() -> None:
    con, packet, note = _clean_fixture()
    con.execute("DELETE FROM coverage WHERE patient_id = ?", (DEMO_PATIENT,))
    con.commit()
    assert "R03" in _block_rules(precheck(con, packet, note, SUBMIT_ON))


def test_r04_unknown_diagnosis_code() -> None:
    con, packet, note = _clean_fixture()
    packet.diagnoses[0] = ClaimDiagnosis(
        pointer=1, icd10="E11.9", label="Type 2 diabetes", source_statement_ids=["st01"],
    )
    assert "R04" in _block_rules(precheck(con, packet, note, SUBMIT_ON))


def test_r05_suspected_diagnosis() -> None:
    con, packet, note = _clean_fixture()
    note.diagnoses[0].certainty = "suspected"
    assert "R05" in _block_rules(precheck(con, packet, note, SUBMIT_ON))


def test_r06_unknown_service_code() -> None:
    con, packet, note = _clean_fixture()
    packet.service_lines.append(ServiceLine(code="99999", diagnosis_pointers=[1], chosen_by="clinician"))
    assert "R06" in _block_rules(precheck(con, packet, note, SUBMIT_ON))


def test_r07_tcm_after_ed_episode() -> None:
    con, packet, note = _clean_fixture()
    packet.service_lines.append(ServiceLine(code="99495", diagnosis_pointers=[1], chosen_by="clinician"))
    assert "R07" in _block_rules(precheck(con, packet, note, SUBMIT_ON))


def test_r08_em_with_procedure_missing_mod_25() -> None:
    con, packet, note = _clean_fixture()
    packet.service_lines[0].modifiers = []
    assert "R08" in _block_rules(precheck(con, packet, note, SUBMIT_ON))


def test_r09_telehealth_pos_without_mod_95() -> None:
    con, packet, note = _clean_fixture()
    packet.place_of_service = "10"
    assert "R09" in _block_rules(precheck(con, packet, note, SUBMIT_ON))


def test_r10_invalid_diagnosis_pointer() -> None:
    con, packet, note = _clean_fixture()
    packet.service_lines[0].diagnosis_pointers = [5]
    assert "R10" in _block_rules(precheck(con, packet, note, SUBMIT_ON))


def test_r11_timely_filing_exceeded() -> None:
    con, packet, note = _clean_fixture()
    assert "R11" in _block_rules(precheck(con, packet, note, date(2027, 1, 15)))


def test_r12_prior_auth_required(monkeypatch: pytest.MonkeyPatch) -> None:
    con, packet, note = _clean_fixture()
    payer_cfg = cfg("payer_mock_qhp")
    monkeypatch.setitem(payer_cfg, "prior_auth_required_codes", ["99214"])
    assert "R12" in _block_rules(precheck(con, packet, note, SUBMIT_ON))


def test_r13_em_not_chosen_by_clinician() -> None:
    con, packet, note = _clean_fixture()
    packet.service_lines[0].chosen_by = "scribe_proposal"
    assert "R13" in _block_rules(precheck(con, packet, note, SUBMIT_ON))


def test_w01_not_supported_statement_warns_only() -> None:
    con, packet, note = _clean_fixture()
    note.statements.append(
        NoteStatement(
            statement_id="st03",
            section="O",
            text="Peak flow not documented.",
            source_ids=[],
            attributed_to="none",
            status="not_supported",
        )
    )
    issues = precheck(con, packet, note, SUBMIT_ON)
    assert _block_rules(issues) == set()
    w01 = [i for i in issues if i.rule_id == "W01"]
    assert len(w01) == 1
    assert w01[0].severity == "WARN"


def test_w01_flagged_supported_statement_warns() -> None:
    """A supported statement with non-empty flags also triggers W01 warning (P3-5)."""
    con, packet, note = _clean_fixture()
    note.statements[0].flags = ["speaker_mismatch"]
    issues = precheck(con, packet, note, SUBMIT_ON)
    assert _block_rules(issues) == set()
    w01 = [i for i in issues if i.rule_id == "W01"]
    assert len(w01) == 1
    assert "st01" in w01[0].message


def test_w02_assessment_mentions_asthma_without_diagnoses_warns() -> None:
    """W02 warns when A-section clinician supported statement mentions asthma with no diagnoses."""
    con, packet, note = _clean_fixture()
    note.statements[0].text = "Asthma with a recent exacerbation, now resolved."
    note.diagnoses = []
    issues = precheck(con, packet, note, SUBMIT_ON)
    w02 = [i for i in issues if i.rule_id == "W02"]
    assert len(w02) == 1
    assert w02[0].severity == "WARN"
    assert "st01" in w02[0].message


def test_w02_not_triggered_when_accepted_confirmed_asthma_dx_present() -> None:
    """Accepted confirmed J45.909 satisfies W02 so no W02 warning is emitted."""
    con, packet, note = _clean_fixture()
    note.statements[0].text = "Asthma with a recent exacerbation, now resolved."
    note.diagnoses = [
        DiagnosisCandidate(
            icd10="J45.909",
            label="Unspecified asthma, uncomplicated",
            certainty="confirmed",
            source_ids=["s01"],
            status="accepted",
        )
    ]
    issues = precheck(con, packet, note, SUBMIT_ON)
    assert [i for i in issues if i.rule_id == "W02"] == []


def test_w02_triggered_when_asthma_dx_is_blocked() -> None:
    """A blocked asthma diagnosis does not satisfy W02."""
    con, packet, note = _clean_fixture()
    note.statements[0].text = "Asthma with a recent exacerbation, now resolved."
    note.diagnoses = [
        DiagnosisCandidate(
            icd10="J45.909",
            label="Unspecified asthma, uncomplicated",
            certainty="confirmed",
            source_ids=["s01"],
            status="blocked",
            issues=["no clinician statement supports this diagnosis"],
        )
    ]
    issues = precheck(con, packet, note, SUBMIT_ON)
    w02 = [i for i in issues if i.rule_id == "W02"]
    assert len(w02) == 1
    assert w02[0].severity == "WARN"
    assert "st01" in w02[0].message
