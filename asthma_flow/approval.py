"""Clinician approval bound to the exact clinical content of a claim packet.

Task T07. ASSUMPTIONS.md A3.
"""
import hashlib
import json
from datetime import date

from .contracts import ApprovalRecord, ClaimPacket


def clinical_content(packet: ClaimPacket) -> dict:
    """The part of the packet the clinician approves: note_id, note_version, service_date,
    diagnoses (icd10 + pointer) and service lines (code, modifiers, units, pointers).
    Administrative fields (payer, NPIs, claim_id, status, issues) are NOT included."""
    return {
        "note_id": packet.note_id,
        "note_version": packet.note_version,
        "service_date": packet.service_date.isoformat(),
        "diagnoses": [
            {"pointer": d.pointer, "icd10": d.icd10}
            for d in packet.diagnoses
        ],
        "service_lines": [
            {
                "code": line.code,
                "modifiers": list(line.modifiers),
                "units": line.units,
                "diagnosis_pointers": list(line.diagnosis_pointers),
            }
            for line in packet.service_lines
        ],
    }


def content_hash(packet: ClaimPacket) -> str:
    """SHA-256 hex of json.dumps(clinical_content(packet), sort_keys=True, default=str)."""
    payload = json.dumps(clinical_content(packet), sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def approve(packet: ClaimPacket, approver_id: str, on: date, simulated: bool) -> ApprovalRecord:
    """Return an ApprovalRecord for this packet's current content.
    Refuse (raise ValueError) if any issue has severity BLOCK."""
    blocking = [iss.rule_id for iss in packet.issues if iss.severity == "BLOCK"]
    if blocking:
        raise ValueError(f"Cannot approve claim with blocking issues: {', '.join(blocking)}")
    return ApprovalRecord(
        claim_id=packet.claim_id,
        note_id=packet.note_id,
        note_version=packet.note_version,
        content_hash=content_hash(packet),
        approver_id=approver_id,
        approved_on=on,
        simulated=simulated,
    )


def is_valid(packet: ClaimPacket, approval: ApprovalRecord | None) -> bool:
    """True only if an approval exists for this claim_id and its hash matches content_hash(packet)."""
    if approval is None:
        return False
    return (
        approval.claim_id == packet.claim_id
        and approval.content_hash == content_hash(packet)
    )
