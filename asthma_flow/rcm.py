"""RCM: claim checks before approval, then submission to the mock payer after approval.

Tasks: T08 (precheck), T09 (submit). The RULES table is a design decision: do not change it.
"""
import json
import sqlite3
from datetime import date

from . import approval as approval_mod
from . import store
from .config import cfg
from .contracts import ApprovalRecord, ClaimIssue, ClaimPacket, ClaimResult, PayerResponse
from .payer import TransientPayerError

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
    "W02": ("WARN", "The clinician's assessment mentions asthma but the note has no accepted, "
            "confirmed asthma diagnosis; shown at approval",
            "AAF-E needs an asthma diagnosis on the follow-up; ICD-10-CM Guidelines I.A.19"),
    "G01": ("BLOCK", "At submission: a valid approval exists and its hash matches the packet",
            "Assignment: no claim leaves without clinician approval"),
}


def issue(rule_id: str, message: str) -> ClaimIssue:
    """Build a ClaimIssue with the severity and source from RULES."""
    severity, _, source = RULES[rule_id]
    return ClaimIssue(rule_id=rule_id, severity=severity, message=message, source=source)


def npi_check_digit_ok(npi: str) -> bool:
    """True if a 10-digit NPI passes the Luhn check with the 80840 prefix."""
    if not isinstance(npi, str) or len(npi) != 10 or not (npi.isascii() and npi.isdigit()):
        return False
    prefixed = "80840" + npi[:9]
    total = 0
    for idx, ch in enumerate(reversed(prefixed)):
        d = int(ch)
        if idx % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    check_digit = (10 - (total % 10)) % 10
    return check_digit == int(npi[9])


def _check_required_fields(packet: ClaimPacket) -> list[ClaimIssue]:
    """R01: verify all CMS-1500 / 837P required fields are present."""
    missing: list[str] = []
    if not packet.subscriber.get("member_id"):
        missing.append("subscriber.member_id")
    if not packet.patient.get("birth_date"):
        missing.append("patient.birth_date")
    if not packet.service_date:
        missing.append("service_date")
    if not packet.place_of_service:
        missing.append("place_of_service")
    if not packet.rendering_npi:
        missing.append("rendering_npi")
    if not packet.billing_npi:
        missing.append("billing_npi")
    if not packet.diagnoses:
        missing.append("diagnoses")
    if not packet.service_lines:
        missing.append("service_lines")
    if missing:
        return [issue("R01", f"Missing required fields: {', '.join(missing)}")]
    return []


def _check_coverage(con: sqlite3.Connection, packet: ClaimPacket) -> list[ClaimIssue]:
    """R03: verify patient has an active coverage row on service_date."""
    svc_s = packet.service_date.isoformat()
    row = con.execute(
        "SELECT 1 FROM coverage WHERE patient_id = ? AND substr(period_start, 1, 10) <= ? "
        "AND (period_end IS NULL OR substr(period_end, 1, 10) >= ?) LIMIT 1",
        (packet.patient.get("id"), svc_s, svc_s),
    ).fetchone()
    if row is None:
        return [issue("R03", f"No active coverage on service_date {svc_s}")]
    return []


def _check_timely_filing(packet: ClaimPacket, submit_on: date, payer_cfg: dict) -> list[ClaimIssue]:
    """R11: verify submission date is within timely_filing_days of service_date."""
    days_elapsed = (submit_on - packet.service_date).days
    if days_elapsed > payer_cfg["timely_filing_days"]:
        return [issue(
            "R11",
            f"Submission on {submit_on.isoformat()} is {days_elapsed} days after service_date (limit {payer_cfg['timely_filing_days']})",
        )]
    return []


def precheck(con: sqlite3.Connection, packet: ClaimPacket, note, submit_on: date) -> list[ClaimIssue]:
    """Run R01-R13, W01 and W02 on an unapproved packet and return all issues found (empty = clean).
    `note` is the SoapNote the packet came from (needed for R05, W01, and W02)."""
    issues: list[ClaimIssue] = []
    icd_cfg = cfg("icd10cm_subset")
    svc_codes = cfg("service_codes")["codes"]
    payer_cfg = cfg("payer_mock_qhp")

    # R01
    issues.extend(_check_required_fields(packet))

    # R02
    if packet.rendering_npi and not npi_check_digit_ok(packet.rendering_npi):
        issues.append(issue("R02", f"Invalid rendering_npi check digit: {packet.rendering_npi}"))
    if packet.billing_npi and not npi_check_digit_ok(packet.billing_npi):
        issues.append(issue("R02", f"Invalid billing_npi check digit: {packet.billing_npi}"))

    # R03
    issues.extend(_check_coverage(con, packet))

    # R04 & R05
    allowed_dx = icd_cfg["codes"]
    valid_from = date.fromisoformat(icd_cfg["valid_from"])
    note_dx = note.diagnoses if note is not None else []
    for dx in packet.diagnoses:
        if dx.icd10 not in allowed_dx:
            issues.append(issue("R04", f"Diagnosis code {dx.icd10} not in code table"))
        elif packet.service_date < valid_from:
            issues.append(issue(
                "R04",
                f"Diagnosis code {dx.icd10} not valid on service_date {packet.service_date.isoformat()}",
            ))
        if not any(d.icd10 == dx.icd10 and d.status == "accepted" and d.certainty == "confirmed"
                   for d in note_dx):
            issues.append(issue(
                "R05",
                f"Diagnosis {dx.icd10} lacks accepted confirmed diagnosis on the note",
            ))

    # R06 & R07
    for line in packet.service_lines:
        meta = svc_codes.get(line.code)
        if meta is None:
            issues.append(issue("R06", f"Service code {line.code} not in service_codes.yaml"))
            continue
        if meta.get("kind") == "tcm" and packet.episode_encounter_class in ("emergency", "urgentcare"):
            issues.append(issue(
                "R07",
                f"TCM code {line.code} disallowed after {packet.episode_encounter_class} episode",
            ))

    # R08
    em_lines = [line for line in packet.service_lines if svc_codes.get(line.code, {}).get("kind") == "em"]
    proc_lines = [line for line in packet.service_lines if svc_codes.get(line.code, {}).get("kind") == "procedure"]
    if em_lines and proc_lines:
        for line in em_lines:
            if "25" not in line.modifiers:
                issues.append(issue("R08", f"E/M line {line.code} with procedure lacks modifier 25"))

    # R09
    if packet.place_of_service in payer_cfg["telehealth_place_of_service"]:
        th_mod = payer_cfg["telehealth_modifier"]
        for line in packet.service_lines:
            if th_mod not in line.modifiers:
                issues.append(issue(
                    "R09",
                    f"Line {line.code} at telehealth POS {packet.place_of_service} lacks modifier {th_mod}",
                ))

    # R10
    valid_ptrs = {d.pointer for d in packet.diagnoses}
    for line in packet.service_lines:
        if not line.diagnosis_pointers:
            issues.append(issue("R10", f"Service line {line.code} has no diagnosis pointers"))
        else:
            bad_ptrs = [p for p in line.diagnosis_pointers if p not in valid_ptrs]
            if bad_ptrs:
                issues.append(issue("R10", f"Service line {line.code} invalid diagnosis pointers {bad_ptrs}"))

    # R11
    issues.extend(_check_timely_filing(packet, submit_on, payer_cfg))

    # R12
    pa_codes = set(payer_cfg["prior_auth_required_codes"])
    if not packet.prior_auth_number:
        for line in packet.service_lines:
            if line.code in pa_codes:
                issues.append(issue("R12", f"Service code {line.code} requires prior_auth_number"))

    # R13
    if not em_lines or not any(line.chosen_by == "clinician" for line in em_lines):
        issues.append(issue("R13", "Office visit (em) line must be chosen_by clinician"))

    # W01
    if note is not None:
        flagged = [
            st.statement_id for st in note.statements
            if st.status in ("conflicting", "not_supported") or st.flags
        ]
        if flagged:
            issues.append(issue("W01", f"Note contains flagged or non-supported statements: {', '.join(flagged)}"))

    # W02
    if note is not None:
        asthma_codes = set(icd_cfg["asthma_value_set"])
        ids = [
            st.statement_id for st in note.statements
            if st.section == "A"
            and st.attributed_to == "clinician"
            and st.status == "supported"
            and "asthma" in st.text.lower()
        ]
        has_asthma_dx = any(
            d.icd10 in asthma_codes and d.status == "accepted" and d.certainty == "confirmed"
            for d in note.diagnoses
        )
        if ids and not has_asthma_dx:
            issues.append(issue(
                "W02",
                f"Assessment mentions asthma ({', '.join(ids)}) but no confirmed asthma diagnosis "
                "is on the note; add one or confirm that none applies",
            ))

    return issues


_POST_SUBMIT_STATUSES = {
    "SUBMITTED", "ACKNOWLEDGED", "PENDING", "REJECTED", "DENIED", "PARTIALLY_PAID", "PAID",
}


def _set_claim_status(con: sqlite3.Connection, packet: ClaimPacket,
                      from_status: str | None, to_status: str, reason: str) -> None:
    """Update claim row status (inserting if missing) and append a workflow_event."""
    packet.status = to_status
    cur = con.execute(
        "UPDATE claim SET status = ?, packet_json = ? WHERE claim_id = ?",
        (to_status, packet.model_dump_json(), packet.claim_id),
    )
    if cur.rowcount == 0:
        con.execute(
            "INSERT INTO claim (claim_id, encounter_id, gap_id, note_id, note_version, "
            "status, packet_json, content_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (packet.claim_id, packet.encounter_id, packet.gap_id, packet.note_id,
             packet.note_version, to_status, packet.model_dump_json(), None),
        )
    con.commit()
    store.log_event(con, "claim", packet.claim_id, from_status, to_status, reason)


def _record_claim_event(con: sqlite3.Connection, claim_id: str, resp: PayerResponse) -> None:
    """Insert a raw payer response row into claim_event."""
    con.execute(
        "INSERT INTO claim_event (claim_id, status, carc_json, raw_json) VALUES (?, ?, ?, ?)",
        (claim_id, resp.status, json.dumps(resp.carc_codes), resp.model_dump_json()),
    )
    con.commit()


def submit(con: sqlite3.Connection, packet: ClaimPacket, approval: ApprovalRecord | None,
           payer, submit_on: date, max_attempts: int = 3, max_polls: int = 3) -> ClaimResult:
    """Send an approved packet to the mock payer and follow it to a final status (tasks/T09.md).

    G01 first; idempotent on claim_id; retry TransientPayerError up to max_attempts with the
    same key; poll status up to max_polls (still PENDING after that -> leave PENDING);
    record every response in claim_event and every status change in workflow_event.
    """
    existing = con.execute(
        "SELECT status FROM claim WHERE claim_id = ?", (packet.claim_id,)
    ).fetchone()
    if not approval_mod.is_valid(packet, approval):
        if existing is not None and existing["status"] == "APPROVED":
            _set_claim_status(
                con, packet, "APPROVED", "AWAITING_APPROVAL",
                "G01: missing or invalid approval",
            )
            con.execute(
                "UPDATE claim SET content_hash = NULL WHERE claim_id = ?",
                (packet.claim_id,),
            )
            con.commit()
        return ClaimResult(
            gap_id=packet.gap_id,
            claim_id=packet.claim_id,
            encounter_id=packet.encounter_id,
            claim_status="AWAITING_APPROVAL",
            blocking_rules=["G01"],
            submit_attempts=0,
            status_polls=0,
        )

    if existing is not None and existing["status"] in _POST_SUBMIT_STATUSES:
        last_ev = con.execute(
            "SELECT carc_json FROM claim_event WHERE claim_id = ? ORDER BY seq DESC LIMIT 1",
            (packet.claim_id,),
        ).fetchone()
        carc = json.loads(last_ev["carc_json"]) if last_ev and last_ev["carc_json"] else []
        return ClaimResult(
            gap_id=packet.gap_id,
            claim_id=packet.claim_id,
            encounter_id=packet.encounter_id,
            claim_status=existing["status"],
            reason_codes=carc,
            submit_attempts=0,
            status_polls=0,
        )

    prev_status = existing["status"] if existing is not None else packet.status
    r11_issues = _check_timely_filing(packet, submit_on, cfg("payer_mock_qhp"))
    if r11_issues:
        _set_claim_status(con, packet, prev_status, "VALIDATION_FAILED", r11_issues[0].message)
        return ClaimResult(
            gap_id=packet.gap_id,
            claim_id=packet.claim_id,
            encounter_id=packet.encounter_id,
            claim_status="VALIDATION_FAILED",
            blocking_rules=["R11"],
            submit_attempts=0,
            status_polls=0,
        )

    _set_claim_status(con, packet, prev_status, "SUBMITTED", "submitting to payer")

    resp: PayerResponse | None = None
    submit_attempts = 0
    payload = packet.model_dump(mode="json")
    for attempt in range(1, max_attempts + 1):
        submit_attempts = attempt
        try:
            resp = payer.submit(payload, packet.claim_id)
            break
        except TransientPayerError:
            if attempt == max_attempts:
                _set_claim_status(
                    con, packet, "SUBMITTED", "APPROVED",
                    f"payer unavailable after {max_attempts} attempts",
                )
                return ClaimResult(
                    gap_id=packet.gap_id,
                    claim_id=packet.claim_id,
                    encounter_id=packet.encounter_id,
                    claim_status="APPROVED",
                    submit_attempts=submit_attempts,
                    status_polls=0,
                )

    assert resp is not None
    _record_claim_event(con, packet.claim_id, resp)
    current_status = resp.status
    reason_codes = list(resp.carc_codes)
    _set_claim_status(con, packet, "SUBMITTED", current_status, resp.message or "payer submit")

    status_polls = 0
    if resp.status == "ACKNOWLEDGED" and resp.payer_claim_id:
        for poll_num in range(1, max_polls + 1):
            status_polls = poll_num
            poll_resp = payer.status(resp.payer_claim_id)
            _record_claim_event(con, packet.claim_id, poll_resp)
            reason_codes = list(poll_resp.carc_codes)
            if poll_resp.status != current_status:
                _set_claim_status(
                    con, packet, current_status, poll_resp.status,
                    poll_resp.message or "payer status",
                )
                current_status = poll_resp.status
            if poll_resp.status != "PENDING":
                break

    return ClaimResult(
        gap_id=packet.gap_id,
        claim_id=packet.claim_id,
        encounter_id=packet.encounter_id,
        claim_status=current_status,
        reason_codes=reason_codes,
        submit_attempts=submit_attempts,
        status_polls=status_polls,
    )
