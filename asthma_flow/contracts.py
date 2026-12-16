"""Data contracts between the agents. Complete: do not change (AGENTS.md).

Guardian -> Scribe    : CareGapReferral
Scribe   -> clinician : PreVisitChecklist, SoapNote, ClaimPacket (for approval)
clinician-> RCM       : ClaimPacket + ApprovalRecord
RCM      -> Guardian  : ClaimResult
Scribe   -> Guardian  : VisitOutcome  (the clinical result, kept separate from claim status)
"""
from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field

SCHEMA_VERSION = "1.0"

GapStatus = Literal["OPEN", "FOLLOWUP_COMPLETED", "NEEDS_REVIEW", "CLOSED"]
MeasureState = Literal["ELIGIBLE", "NOT_ELIGIBLE", "EXCLUDED", "NEEDS_REVIEW"]
ClaimStatus = Literal["DRAFT", "VALIDATION_FAILED", "AWAITING_APPROVAL", "APPROVED", "SUBMITTED",
                      "ACKNOWLEDGED", "PENDING", "REJECTED", "DENIED", "PARTIALLY_PAID", "PAID"]
Speaker = Literal["clinician", "parent", "child"]


class Evidence(BaseModel):
    kind: str            # encounter | condition | coverage | note | rule
    ref: str             # id of the record it points to
    detail: str


class CareGapReferral(BaseModel):
    """Guardian -> Scribe. One asthma episode that needs follow-up."""
    schema_version: str = SCHEMA_VERSION
    gap_id: str                         # deterministic: same episode -> same id (idempotent)
    patient_id: str
    gap_type: Literal["ASTHMA_ACUTE_FOLLOWUP"] = "ASTHMA_ACUTE_FOLLOWUP"
    status: GapStatus                   # clinical follow-up status
    source_encounter_id: str
    episode_date: date
    episode_class: str
    age_at_episode: int
    measure_id: str
    measure_year: int
    product_line: str
    spec_source: str
    qrs_status: str
    measure_state: MeasureState         # quality-measure status, separate from `status`
    age_stratum: Optional[str]          # e.g. "5-11"; None when outside the measure ages
    measure_deadline: date              # episode + 30 days (measure window)
    clinical_target: Optional[date]     # clinic protocol date, separate from the measure window
    numerator_met: bool = False
    claim_status: Optional[str] = None  # copied from RCM; never changes `status`
    reasons: list[str] = []
    evidence: list[Evidence] = []
    version: int = 1


class ChecklistItem(BaseModel):
    category: str        # episode | medications | triggers | history | coverage | measure | ask
    kind: Literal["chart_fact", "missing", "conflict", "to_ask"]
    text: str
    source_ids: list[str] = []


class PreVisitChecklist(BaseModel):
    """Scribe -> clinician, before the visit. Data gathering only, no treatment advice."""
    schema_version: str = SCHEMA_VERSION
    gap_id: str
    patient_id: str
    items: list[ChecklistItem]


class TranscriptSegment(BaseModel):
    segment_id: str
    encounter_id: str
    speaker: Speaker
    start_ms: int
    end_ms: int
    text: str


# ---- what the LLM is asked to return (validated, then verified in code) ----
class DraftStatement(BaseModel):
    section: Literal["S", "O", "A", "P"]
    text: str
    source_ids: list[str] = Field(description="transcript segment ids (s01) or chart ids (chart:...)")
    attributed_to: Literal["clinician", "parent", "child", "chart", "none"]
    status: Literal["supported", "conflicting", "not_supported"]


class DraftDiagnosis(BaseModel):
    icd10: str
    label: str
    certainty: Literal["confirmed", "suspected"]
    source_ids: list[str]


class NoteDraft(BaseModel):
    statements: list[DraftStatement]
    diagnoses: list[DraftDiagnosis]


# ---- verified note ----
class NoteStatement(DraftStatement):
    statement_id: str          # e.g. "st01"
    flags: list[str] = []      # invalid_source | no_source | speaker_mismatch


class DiagnosisCandidate(DraftDiagnosis):
    status: Literal["accepted", "blocked"] = "accepted"
    issues: list[str] = []     # why it was blocked


class SoapNote(BaseModel):
    schema_version: str = SCHEMA_VERSION
    note_id: str
    encounter_id: str
    version: int
    status: Literal["DRAFT", "APPROVED"] = "DRAFT"
    model: str
    prompt_version: str
    statements: list[NoteStatement]
    diagnoses: list[DiagnosisCandidate]


# ---- claim ----
class ClaimIssue(BaseModel):
    rule_id: str               # R01..R13, W01, G01 (see rcm.RULES)
    severity: Literal["BLOCK", "WARN"]
    message: str
    source: str                # where the rule comes from


class ClaimDiagnosis(BaseModel):
    pointer: int               # 1-based, referenced by service lines
    icd10: str
    label: str
    source_statement_ids: list[str]


class ServiceLine(BaseModel):
    code: str
    modifiers: list[str] = []
    units: int = 1
    diagnosis_pointers: list[int]
    chosen_by: Literal["clinician", "scribe_proposal"]
    source_statement_ids: list[str] = []


class ClaimPacket(BaseModel):
    """Internal normalized claim representation. NOT an X12 837P transaction (ASSUMPTIONS.md A5).
    Field -> CMS-1500 / 837P mapping is in docs/design.md."""
    schema_version: str = SCHEMA_VERSION
    format_note: str = "Internal normalized claim representation; not an X12 837P transaction."
    claim_id: str                      # idempotency key: patient + encounter + note version
    gap_id: str
    encounter_id: str
    note_id: str
    note_version: int
    patient: dict                      # id, given_name, family_name, birth_date, sex
    subscriber: dict                   # member_id, relationship, name
    payer_id: str
    product_line: str
    billing_npi: str
    rendering_npi: str
    place_of_service: str
    service_date: date
    episode_encounter_class: str
    diagnoses: list[ClaimDiagnosis]
    service_lines: list[ServiceLine]
    prior_auth_number: Optional[str] = None
    issues: list[ClaimIssue] = []
    status: ClaimStatus = "DRAFT"


class ApprovalRecord(BaseModel):
    claim_id: str
    note_id: str
    note_version: int
    content_hash: str          # SHA-256 of the clinical content that was approved
    approver_id: str
    approved_on: date
    simulated: bool            # True in the one-command demo and evals; shown in all output


class PayerResponse(BaseModel):
    payer_claim_id: Optional[str]
    status: Literal["ACKNOWLEDGED", "REJECTED", "PENDING", "DENIED", "PARTIALLY_PAID", "PAID"]
    carc_codes: list[str] = []         # Claim Adjustment Reason Codes (public list)
    message: str = ""
    paid_amount: float = 0.0


class ClaimResult(BaseModel):
    """RCM -> Guardian."""
    schema_version: str = SCHEMA_VERSION
    gap_id: str
    claim_id: str
    encounter_id: str
    claim_status: ClaimStatus
    reason_codes: list[str] = []
    submit_attempts: int = 0
    status_polls: int = 0
    blocking_rules: list[str] = []


class VisitOutcome(BaseModel):
    """Scribe -> Guardian, after the clinician approves the note."""
    schema_version: str = SCHEMA_VERSION
    gap_id: str
    encounter_id: str
    visit_date: date
    encounter_class: str
    place_of_service: str
    note_id: str
    note_version: int
    note_approved: bool
    confirmed_icd10: list[str]          # accepted, confirmed diagnoses on the approved note
    evidence_statement_ids: list[str]
