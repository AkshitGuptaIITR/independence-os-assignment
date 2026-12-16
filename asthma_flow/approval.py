"""Clinician approval bound to the exact clinical content of a claim packet.

Task T07. ASSUMPTIONS.md A3.
"""
from datetime import date

from .contracts import ApprovalRecord, ClaimPacket


def clinical_content(packet: ClaimPacket) -> dict:
    """The part of the packet the clinician approves: note_id, note_version, service_date,
    diagnoses (icd10 + pointer) and service lines (code, modifiers, units, pointers).
    Administrative fields (payer, NPIs, claim_id, status, issues) are NOT included."""
    raise NotImplementedError("T07")


def content_hash(packet: ClaimPacket) -> str:
    """SHA-256 hex of json.dumps(clinical_content(packet), sort_keys=True, default=str)."""
    raise NotImplementedError("T07")


def approve(packet: ClaimPacket, approver_id: str, on: date, simulated: bool) -> ApprovalRecord:
    """Return an ApprovalRecord for this packet's current content.
    Refuse (raise ValueError) if any issue has severity BLOCK."""
    raise NotImplementedError("T07")


def is_valid(packet: ClaimPacket, approval: ApprovalRecord | None) -> bool:
    """True only if an approval exists for this claim_id and its hash matches content_hash(packet)."""
    raise NotImplementedError("T07")
