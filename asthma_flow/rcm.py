"""RCM: claim checks before approval, then submission to the mock payer after approval.

Tasks: T08 (precheck), T09 (submit). The RULES table is a design decision: do not change it.
"""
import sqlite3
from datetime import date

from .contracts import ApprovalRecord, ClaimIssue, ClaimPacket, ClaimResult

# rule_id: (severity, what it checks, source)
RULES: dict[str, tuple[str, str, str]] = {
    "R01": ("BLOCK", "Required fields present: member_id, patient birth_date, service_date, "
            "place_of_service, rendering and billing NPI, >=1 diagnosis, >=1 service line",
            "CMS-1500 / 837P required data elements"),
    "R02": ("BLOCK", "Rendering and billing NPI pass the NPI check digit (Luhn with prefix 80840)",
            "CMS NPI standard"),
    "R03": ("BLOCK", "Coverage active on the date of service (mock 270/271 eligibility check)",
            "Payer eligibility"),
    "R04": ("BLOCK", "Every diagnosis code is in config/icd10cm_subset.yaml and the service date "
            "is on or after its valid_from (otherwise: possible invented code)",
            "ICD-10-CM code set by date of service; assignment auto-fail rule"),
    "R05": ("BLOCK", "Every diagnosis is confirmed (not suspected) and cites a supported "
            "statement attributed to the clinician",
            "ICD-10-CM Official Guidelines, Section IV.H (uncertain diagnoses, outpatient)"),
    "R06": ("BLOCK", "Every service code is in config/service_codes.yaml",
            "Mock payer accepted codes"),
    "R07": ("BLOCK", "No transitional care management code (kind tcm) when the episode was "
            "ED-only (episode_encounter_class emergency or urgentcare)",
            "CMS TCM requires discharge from an inpatient/observation-type setting"),
    "R08": ("BLOCK", "An office visit (kind em) billed with a procedure on the same claim "
            "carries modifier 25", "CPT modifier 25 / NCCI policy"),
    "R09": ("BLOCK", "Telehealth place of service (payer telehealth_place_of_service) carries "
            "the payer's telehealth_modifier on every line", "Mock payer telehealth policy"),
    "R10": ("BLOCK", "Every service line points to at least one listed diagnosis",
            "CMS-1500 box 24E / 837P SV107"),
    "R11": ("BLOCK", "Submission date within timely_filing_days of the service date",
            "Mock payer timely filing limit"),
    "R12": ("BLOCK", "Codes in prior_auth_required_codes have a prior_auth_number",
            "Mock payer authorization policy"),
    "R13": ("BLOCK", "The office-visit level was chosen by the clinician "
            "(service line chosen_by == clinician)", "ASSUMPTIONS.md B5"),
    "W01": ("WARN", "The note has conflicting or not_supported statements; shown at approval",
            "Provenance review"),
    "G01": ("BLOCK", "At submission: a valid approval exists and its hash matches the packet",
            "Assignment: no claim leaves without clinician approval"),
}


def issue(rule_id: str, message: str) -> ClaimIssue:
    """Build a ClaimIssue with the severity and source from RULES."""
    severity, _, source = RULES[rule_id]
    return ClaimIssue(rule_id=rule_id, severity=severity, message=message, source=source)


def npi_check_digit_ok(npi: str) -> bool:
    """True if a 10-digit NPI passes the Luhn check with the 80840 prefix."""
    raise NotImplementedError("T08")


def precheck(con: sqlite3.Connection, packet: ClaimPacket, note, submit_on: date) -> list[ClaimIssue]:
    """Run R01-R13 and W01 on an unapproved packet and return all issues found (empty = clean).
    `note` is the SoapNote the packet came from (needed for R05 and W01)."""
    raise NotImplementedError("T08")


def submit(con: sqlite3.Connection, packet: ClaimPacket, approval: ApprovalRecord | None,
           payer, submit_on: date, max_attempts: int = 3, max_polls: int = 3) -> ClaimResult:
    """Send an approved packet to the mock payer and follow it to a final status (tasks/T09.md).

    G01 first; idempotent on claim_id; retry TransientPayerError up to max_attempts with the
    same key; poll status up to max_polls (still PENDING after that -> leave PENDING);
    record every response in claim_event and every status change in workflow_event.
    """
    raise NotImplementedError("T09")
