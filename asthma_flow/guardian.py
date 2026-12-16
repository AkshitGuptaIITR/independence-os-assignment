"""Guardian: finds asthma episodes that need follow-up (AAF-E) and updates the care gap.

Task T03 (find_gaps) and T10 (apply_outcome). Rules: config/measure_aaf_e.yaml,
docs/design.md "Guardian rules", ASSUMPTIONS.md B1/B3/B11.
"""
import hashlib
import sqlite3
from datetime import date

from .contracts import CareGapReferral, ClaimResult, VisitOutcome


def gap_id_for(patient_id: str, episode_encounter_id: str, measure_id: str) -> str:
    """Deterministic gap id: the same episode always gives the same id (idempotent re-runs)."""
    raw = f"{patient_id}|{episode_encounter_id}|{measure_id}"
    return "gap-" + hashlib.sha256(raw.encode()).hexdigest()[:16]


def find_gaps(con: sqlite3.Connection, as_of: date) -> list[CareGapReferral]:
    """Find every asthma episode in the measurement year up to `as_of` and save its care gap.

    Steps (numbered rules are spelled out in tasks/T03.md):
    1. Episodes: encounters whose type is in episode_classes, whose reason or description
       is asthma, dated inside event_window and on or before `as_of`.
    2. Keep only the first episode in each 30-day period per patient.
    3. measure_state: EXCLUDED (death in year / hospice / cystic fibrosis) > NOT_ELIGIBLE
       (age outside 5-64, or no single merged coverage period covering episode..episode+30)
       > NEEDS_REVIEW (no coverage rows at all) > ELIGIBLE.
    4. status: CLOSED if EXCLUDED; NEEDS_REVIEW if measure_state is NEEDS_REVIEW;
       FOLLOWUP_COMPLETED if a qualifying follow-up already happened on or before `as_of`;
       otherwise OPEN.
    5. Save with an upsert keyed on gap_id_for(); if the gap already exists, return the stored
       one unchanged. Log a workflow_event for new gaps.
    """
    raise NotImplementedError("T03")


def apply_outcome(con: sqlite3.Connection, gap_id: str,
                  outcome: VisitOutcome | None = None,
                  claim: ClaimResult | None = None) -> CareGapReferral:
    """Update a gap from Scribe's VisitOutcome and/or RCM's ClaimResult; return the new gap.

    - A visit closes the follow-up (status FOLLOWUP_COMPLETED, numerator_met True) only if:
      note approved; 1..30 days after the episode; encounter_class in followup_classes and
      place_of_service != "20"; at least one confirmed code in the asthma value set.
      Otherwise status stays as it was and a reason is added (one reason per failed check).
    - A ClaimResult only sets claim_status. It never changes status or numerator_met.
    - Every change bumps version, saves referral_json and logs a workflow_event.
    """
    raise NotImplementedError("T10")
