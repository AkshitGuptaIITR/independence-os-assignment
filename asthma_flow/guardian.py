"""Guardian: finds asthma episodes that need follow-up (AAF-E) and updates the care gap.

Task T03 (find_gaps) and T10 (apply_outcome). Rules: config/measure_aaf_e.yaml,
docs/design.md "Guardian rules", ASSUMPTIONS.md B1/B3/B11.
"""
import hashlib
import sqlite3
from datetime import date, timedelta

from . import store
from .config import cfg
from .contracts import CareGapReferral, ClaimResult, Evidence, MeasureState, VisitOutcome


def gap_id_for(patient_id: str, episode_encounter_id: str, measure_id: str) -> str:
    """Deterministic gap id: the same episode always gives the same id (idempotent re-runs)."""
    raw = f"{patient_id}|{episode_encounter_id}|{measure_id}"
    return "gap-" + hashlib.sha256(raw.encode()).hexdigest()[:16]


def _is_asthma_record(code: str | None, *texts: str | None) -> bool:
    """Return True if SNOMED code maps to the asthma value set or text mentions asthma."""
    snomed_map = cfg("snomed_to_icd10")
    asthma_vs = set(cfg("icd10cm_subset")["asthma_value_set"])
    if code and code in snomed_map and snomed_map[code]["icd10"] in asthma_vs:
        return True
    return any(t and "asthma" in t.lower() for t in texts)


def _merge(periods: list[tuple[date, date | None]]) -> list[tuple[date, date | None]]:
    """Merge sorted coverage periods separated by at most 1 calendar day."""
    if not periods:
        return []
    ordered = sorted(periods, key=lambda p: (p[0], date.max if p[1] is None else p[1]))
    merged: list[tuple[date, date | None]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if prev_end is None:
            continue
        if (start - prev_end).days <= 1:
            new_end = None if end is None else max(prev_end, end)
            merged[-1] = (prev_start, new_end)
        else:
            merged.append((start, end))
    return merged


def _episode_date(enc: sqlite3.Row) -> date:
    """Episode date: ended_at for inpatient (if present), else started_at."""
    raw = enc["ended_at"] if enc["encounter_type"] == "inpatient" and enc["ended_at"] else enc["started_at"]
    return date.fromisoformat(raw[:10])


def _age_stratum(age: int, strata: list[list[int]]) -> str | None:
    """Return the 'lo-hi' age stratum containing `age`, or None."""
    for lo, hi in strata:
        if lo <= age <= hi:
            return f"{lo}-{hi}"
    return None


def _exclusion_reason(con: sqlite3.Connection, patient: sqlite3.Row, measure: dict) -> str | None:
    """Return the first AAF-E exclusion reason for the patient, or None."""
    myear = str(measure["measurement_year"])
    excl = measure["exclusions"]
    if excl["death_in_year"] and patient["death_date"] and patient["death_date"][:4] == myear:
        return "excluded: death in measurement year"

    hospice = con.execute(
        "SELECT 1 FROM encounter WHERE patient_id = ? AND encounter_type = ? AND substr(started_at, 1, 4) = ?",
        (patient["patient_id"], excl["hospice_class"], myear),
    ).fetchone()
    if hospice is not None:
        return "excluded: hospice encounter in measurement year"

    cf_codes = set(excl["cystic_fibrosis_snomed"])
    for cond in con.execute(
        "SELECT code, description FROM condition WHERE patient_id = ?",
        (patient["patient_id"],),
    ):
        desc = (cond["description"] or "").lower()
        if cond["code"] in cf_codes or "cystic fibrosis" in desc:
            return "excluded: cystic fibrosis"
    return None


def _evaluate_measure_state(
    con: sqlite3.Connection, patient: sqlite3.Row, age: int,
    ep_date: date, measure: dict,
) -> tuple[MeasureState, list[str], list[Evidence]]:
    """Determine AAF-E measure_state, reasons, and covering coverage evidence."""
    excl = _exclusion_reason(con, patient, measure)
    if excl is not None:
        return "EXCLUDED", [excl], []

    if age < measure["age_min"] or age > measure["age_max"]:
        return (
            "NOT_ELIGIBLE",
            [f"age {age} at episode: outside AAF-E {measure['age_min']}-{measure['age_max']}; clinical follow-up still tracked"],
            [],
        )

    cov_rows = con.execute(
        "SELECT coverage_id, period_start, period_end FROM coverage WHERE patient_id = ?",
        (patient["patient_id"],),
    ).fetchall()
    if not cov_rows:
        return "NEEDS_REVIEW", ["no coverage data"], []

    parsed = [
        (r["coverage_id"], date.fromisoformat(r["period_start"][:10]),
         date.fromisoformat(r["period_end"][:10]) if r["period_end"] else None)
        for r in cov_rows
    ]
    merged = _merge([(s, e) for _, s, e in parsed])
    window_end = ep_date + timedelta(days=measure["followup_days"])
    for m_start, m_end in merged:
        if m_start <= ep_date and (m_end is None or m_end >= window_end):
            ev = [
                Evidence(
                    kind="coverage",
                    ref=cid,
                    detail=f"{s.isoformat()}..{e.isoformat() if e else 'open'}",
                )
                for cid, s, e in parsed
                if s <= window_end and (e is None or e >= ep_date)
            ]
            return "ELIGIBLE", [], ev

    return "NOT_ELIGIBLE", ["enrollment gap in the 31-day window"], []


def _find_existing_followup(
    con: sqlite3.Connection, patient_id: str, ep_date: date, as_of: date, measure: dict,
) -> sqlite3.Row | None:
    """Return the earliest qualifying asthma follow-up encounter on days 1..30 up to `as_of`."""
    asthma_vs = set(cfg("icd10cm_subset")["asthma_value_set"])
    followup_classes = set(measure["followup_classes"])
    encounters = con.execute(
        "SELECT * FROM encounter WHERE patient_id = ? ORDER BY started_at, encounter_id",
        (patient_id,),
    ).fetchall()
    for enc in encounters:
        if enc["encounter_type"] not in followup_classes or enc["place_of_service"] == "20":
            continue
        fu_date = date.fromisoformat(enc["started_at"][:10])
        days = (fu_date - ep_date).days
        if not (1 <= days <= measure["followup_days"]) or fu_date > as_of:
            continue
        has_note = con.execute(
            "SELECT 1 FROM note WHERE encounter_id = ? LIMIT 1",
            (enc["encounter_id"],),
        ).fetchone() is not None
        if has_note:
            approved_note = con.execute(
                "SELECT note_id, version FROM note "
                "WHERE encounter_id = ? AND status = 'APPROVED' ORDER BY version DESC LIMIT 1",
                (enc["encounter_id"],),
            ).fetchone()
            if approved_note is None:
                continue
            approved_dx = con.execute(
                "SELECT icd10_code FROM diagnosis "
                "WHERE note_id = ? AND note_version = ? AND status = 'accepted' AND certainty = 'confirmed'",
                (approved_note["note_id"], approved_note["version"]),
            ).fetchall()
            if any(d["icd10_code"] in asthma_vs for d in approved_dx):
                return enc
        else:
            accepted = con.execute(
                "SELECT icd10_code FROM diagnosis "
                "WHERE encounter_id = ? AND status = 'accepted' AND certainty = 'confirmed'",
                (enc["encounter_id"],),
            ).fetchall()
            if accepted:
                if any(d["icd10_code"] in asthma_vs for d in accepted):
                    return enc
            elif _is_asthma_record(enc["reason_code"], enc["reason_text"], enc["description"]):
                return enc
    return None


def find_gaps(con: sqlite3.Connection, as_of: date) -> list[CareGapReferral]:
    """Find every asthma episode in the measurement year up to `as_of` and save its care gap.

    Steps (numbered rules are spelled out in tasks/T03.md):
    1. Episodes: encounters whose type is in episode_classes, whose reason or description
       is asthma, with episode date inside event_window and on or before `as_of`.
    2. Keep only the first episode in each 31-day period (episode day + 30 days) per patient.
    3. measure_state: EXCLUDED (death in year / hospice / cystic fibrosis) > NOT_ELIGIBLE
       (age outside 5-64, or no single merged coverage period covering episode..episode+30)
       > NEEDS_REVIEW (no coverage rows at all) > ELIGIBLE.
    4. status: CLOSED if EXCLUDED; NEEDS_REVIEW if measure_state is NEEDS_REVIEW;
       FOLLOWUP_COMPLETED if a qualifying follow-up already happened on or before `as_of`;
       otherwise OPEN.
    5. Save with an upsert keyed on gap_id_for(); if the gap already exists, return the stored
       one unchanged. Log a workflow_event for new gaps.
    """
    m = cfg("measure_aaf_e")
    win_start = date.fromisoformat(m["event_window"][0])
    win_end = date.fromisoformat(m["event_window"][1])
    ep_classes = set(m["episode_classes"])

    rows = con.execute("SELECT * FROM encounter ORDER BY patient_id, started_at, encounter_id").fetchall()
    by_patient: dict[str, list[tuple[date, sqlite3.Row]]] = {}
    for enc in rows:
        if enc["encounter_type"] not in ep_classes:
            continue
        if not _is_asthma_record(enc["reason_code"], enc["reason_text"], enc["description"]):
            continue
        ep_date = _episode_date(enc)
        if win_start <= ep_date <= win_end and ep_date <= as_of:
            by_patient.setdefault(enc["patient_id"], []).append((ep_date, enc))

    referrals: list[CareGapReferral] = []
    for patient_id, eps in by_patient.items():
        eps.sort(key=lambda item: (item[0], item[1]["started_at"], item[1]["encounter_id"]))
        patient = con.execute("SELECT * FROM patient WHERE patient_id = ?", (patient_id,)).fetchone()
        birth_date = date.fromisoformat(patient["birth_date"][:10])

        last_kept: date | None = None
        for ep_date, enc in eps:
            if last_kept is not None and (ep_date - last_kept).days <= m["followup_days"]:
                continue
            last_kept = ep_date

            gap_id = gap_id_for(patient_id, enc["encounter_id"], m["measure_id"])
            existing = con.execute(
                "SELECT referral_json FROM care_gap WHERE gap_id = ?", (gap_id,)
            ).fetchone()
            if existing is not None:
                referrals.append(CareGapReferral.model_validate_json(existing["referral_json"]))
                continue

            age = store.age_on(birth_date, ep_date)
            stratum = _age_stratum(age, m["age_strata"])
            measure_state, reasons, cov_ev = _evaluate_measure_state(con, patient, age, ep_date, m)
            followup = _find_existing_followup(con, patient_id, ep_date, as_of, m)

            if measure_state == "EXCLUDED":
                status = "CLOSED"
            elif measure_state == "NEEDS_REVIEW":
                status = "NEEDS_REVIEW"
            elif followup is not None:
                status = "FOLLOWUP_COMPLETED"
            else:
                status = "OPEN"

            numerator_met = (status == "FOLLOWUP_COMPLETED") and (measure_state == "ELIGIBLE")
            evidence = [
                Evidence(
                    kind="encounter",
                    ref=enc["encounter_id"],
                    detail=f"{enc['encounter_type']} on {ep_date.isoformat()}",
                ),
                *cov_ev,
            ]
            if followup is not None:
                fu_date = followup["started_at"][:10]
                evidence.append(
                    Evidence(
                        kind="encounter",
                        ref=followup["encounter_id"],
                        detail=f"follow-up {followup['encounter_type']} on {fu_date}",
                    )
                )

            referral = CareGapReferral(
                gap_id=gap_id,
                patient_id=patient_id,
                status=status,
                source_encounter_id=enc["encounter_id"],
                episode_date=ep_date,
                episode_class=enc["encounter_type"],
                age_at_episode=age,
                measure_id=m["measure_id"],
                measure_year=m["measurement_year"],
                product_line=m["product_line"],
                spec_source=m["spec_source"],
                qrs_status=m["qrs_status"],
                measure_state=measure_state,
                age_stratum=stratum,
                measure_deadline=ep_date + timedelta(days=m["followup_days"]),
                clinical_target=ep_date + timedelta(days=m["clinical_target_days"]),
                numerator_met=numerator_met,
                reasons=reasons,
                evidence=evidence,
            )
            con.execute(
                "INSERT INTO care_gap (gap_id, patient_id, gap_type, status, measure_state, "
                "numerator_met, claim_status, source_encounter_id, episode_date, measure_id, "
                "measure_year, product_line, measure_deadline, clinical_target, referral_json, version) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    referral.gap_id,
                    referral.patient_id,
                    referral.gap_type,
                    referral.status,
                    referral.measure_state,
                    int(referral.numerator_met),
                    referral.claim_status,
                    referral.source_encounter_id,
                    referral.episode_date.isoformat(),
                    referral.measure_id,
                    referral.measure_year,
                    referral.product_line,
                    referral.measure_deadline.isoformat(),
                    referral.clinical_target.isoformat() if referral.clinical_target else None,
                    referral.model_dump_json(),
                    referral.version,
                ),
            )
            con.commit()
            store.log_event(con, "care_gap", gap_id, None, referral.status, "created")
            referrals.append(referral)

    referrals.sort(key=lambda r: (r.episode_date, r.patient_id, r.gap_id))
    return referrals


_CLAIM_STATUS_RANK = {
    "DRAFT": 0,
    "VALIDATION_FAILED": 1,
    "AWAITING_APPROVAL": 1,
    "APPROVED": 2,
    "SUBMITTED": 3,
    "ACKNOWLEDGED": 4,
    "PENDING": 5,
    "REJECTED": 6,
    "DENIED": 6,
    "PARTIALLY_PAID": 6,
    "PAID": 6,
}

_OUTCOME_FAILURE_REASONS = {
    "note not approved",
    "follow-up on the same day as the episode does not count",
    "follow-up outside the 30-day window",
    "urgent care or non-qualifying visit type does not count",
    "no confirmed asthma diagnosis on the approved note",
}


def _outcome_failures(gap: CareGapReferral, outcome: VisitOutcome,
                      measure: dict, asthma_vs: set[str]) -> tuple[list[str], list[str]]:
    """Return (failure_reasons, matching_asthma_codes) for a VisitOutcome."""
    failures: list[str] = []
    if not outcome.note_approved:
        failures.append("note not approved")
    days = (outcome.visit_date - gap.episode_date).days
    if days == 0:
        failures.append("follow-up on the same day as the episode does not count")
    elif days > measure["followup_days"] or days < 0:
        failures.append("follow-up outside the 30-day window")
    if outcome.encounter_class not in set(measure["followup_classes"]) or outcome.place_of_service == "20":
        failures.append("urgent care or non-qualifying visit type does not count")
    matching_asthma = [c for c in outcome.confirmed_icd10 if c in asthma_vs]
    if not matching_asthma:
        failures.append("no confirmed asthma diagnosis on the approved note")
    return failures, matching_asthma


def apply_outcome(con: sqlite3.Connection, gap_id: str,
                  outcome: VisitOutcome | None = None,
                  claim: ClaimResult | None = None) -> CareGapReferral:
    """Update a gap from Scribe's VisitOutcome and/or RCM's ClaimResult; return the new gap.

    - A visit closes the follow-up (status FOLLOWUP_COMPLETED, numerator_met True) only if:
      note approved; 1..30 days after the episode; encounter_class in followup_classes and
      place_of_service != "20"; at least one confirmed code in the asthma value set.
      Otherwise status stays as it was and a reason is added (one reason per failed check).
      A CLOSED (excluded) gap never moves to FOLLOWUP_COMPLETED.
    - A ClaimResult only sets claim_status (ignoring stale lower-ranked statuses). It never
      changes status or numerator_met.
    - Every change bumps version, saves referral_json and logs a workflow_event.
    """
    row = con.execute("SELECT referral_json FROM care_gap WHERE gap_id = ?", (gap_id,)).fetchone()
    if row is None:
        raise ValueError(f"Care gap not found: {gap_id}")
    stored = CareGapReferral.model_validate_json(row["referral_json"])
    updated = stored.model_copy(deep=True)

    fail_reasons: list[str] = []
    if outcome is not None:
        m = cfg("measure_aaf_e")
        asthma_vs = set(cfg("icd10cm_subset")["asthma_value_set"])
        fail_reasons, matching_asthma = _outcome_failures(updated, outcome, m, asthma_vs)
        if fail_reasons:
            for r in fail_reasons:
                if r not in updated.reasons:
                    updated.reasons.append(r)
        else:
            updated.reasons = [r for r in updated.reasons if r not in _OUTCOME_FAILURE_REASONS]
            if updated.status != "CLOSED":
                updated.status = "FOLLOWUP_COMPLETED"
                updated.numerator_met = (updated.measure_state == "ELIGIBLE")
            note_ref = f"{outcome.note_id} v{outcome.note_version}"
            detail = "confirmed " + ", ".join(matching_asthma)
            if not any(e.kind == "note" and e.ref == note_ref and e.detail == detail
                       for e in updated.evidence):
                updated.evidence.append(Evidence(kind="note", ref=note_ref, detail=detail))

    stale_claim = False
    if claim is not None:
        cur_rank = _CLAIM_STATUS_RANK.get(updated.claim_status, -1) if updated.claim_status else -1
        new_rank = _CLAIM_STATUS_RANK.get(claim.claim_status, -1)
        if new_rank < cur_rank:
            stale_claim = True
        else:
            updated.claim_status = claim.claim_status

    if updated == stored:
        if stale_claim:
            store.log_event(con, "care_gap", gap_id, stored.status, stored.status, "stale claim status ignored")
        return stored

    updated.version = stored.version + 1
    con.execute(
        "UPDATE care_gap SET status = ?, measure_state = ?, numerator_met = ?, "
        "claim_status = ?, referral_json = ?, version = ? WHERE gap_id = ?",
        (
            updated.status,
            updated.measure_state,
            int(updated.numerator_met),
            updated.claim_status,
            updated.model_dump_json(),
            updated.version,
            gap_id,
        ),
    )
    con.commit()

    if fail_reasons:
        reason = "; ".join(fail_reasons)
    elif outcome is not None and updated.status != stored.status:
        reason = "follow-up completed"
    elif outcome is not None and stale_claim:
        reason = "outcome updated; stale claim status ignored"
    elif outcome is not None:
        reason = "outcome updated"
    else:
        reason = "claim status"
    store.log_event(con, "care_gap", gap_id, stored.status, updated.status, reason)
    return updated
