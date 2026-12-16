"""SQLite store: the mock EHR (loaded from the Synthea subset) plus workflow tables.

Task T02 (connect, load_ehr, age_on, log_event, send_message) and T12 (apply_overrides,
load_transcript). Schema: asthma_flow/schema.sql (do not change).
"""
import hashlib
import json
import sqlite3
from datetime import date
from pathlib import Path

from pydantic import BaseModel

from .config import SUBSET, cfg
from .contracts import TranscriptSegment

SCHEMA_FILE = Path(__file__).with_name("schema.sql")


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    """Open SQLite at `path`, set row_factory = sqlite3.Row, and create all tables from schema.sql."""
    raise NotImplementedError("T02")


def load_ehr(con: sqlite3.Connection, subset_dir: Path = SUBSET) -> dict[str, int]:
    """Load the Synthea CSV subset into the EHR tables and return row counts per table.

    Mapping (CSV -> table): patients -> patient, organizations -> organization,
    providers -> provider, encounters -> encounter, conditions -> condition,
    medications -> medication, allergies -> allergy, payer_transitions -> coverage.
    - Dates are stored as ISO strings; keep the full timestamp for encounters.
    - encounter.place_of_service comes from cfg("service_codes")["encounter_class_to_pos"].
    - coverage: payer_id, payer_name and subscriber_relationship come from cfg("payer_mock_qhp")
      (every Synthea plan becomes the mock plan, ASSUMPTIONS.md A1); member_id = MEMBERID;
      subscriber_name = "Synthetic guardian of <given> <family>"; source_note records the
      original Synthea payer id. coverage_id = "<patient_id>:<START_DATE>".
    """
    raise NotImplementedError("T02")


def age_on(birth_date: date, on: date) -> int:
    """Whole years of age on `on` (birthday not yet reached that year -> one less)."""
    raise NotImplementedError("T02")


def log_event(con: sqlite3.Connection, entity: str, entity_id: str,
              from_status: str | None, to_status: str, reason: str) -> None:
    """Append one row to workflow_event (the audit trail)."""
    raise NotImplementedError("T02")


def message_id_for(message_type: str, payload: BaseModel) -> str:
    """Idempotency key: SHA-256 of the message type and the payload JSON (sorted keys)."""
    body = json.dumps(payload.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(f"{message_type}|{body}".encode()).hexdigest()[:32]


def send_message(con: sqlite3.Connection, message_type: str, sender: str, recipient: str,
                 correlation_id: str, payload: BaseModel) -> tuple[str, bool]:
    """Record a message between agents. Returns (message_id, is_new).

    Uses message_id_for(); if that id already exists, insert nothing and return is_new=False.
    This is how duplicate deliveries are ignored.
    """
    raise NotImplementedError("T02")


def apply_overrides(con: sqlite3.Connection, visit: dict) -> None:
    """Apply a visit file's "overrides" to the loaded EHR (eval cases only).

    Supported keys (all optional):
    - followup_date "YYYY-MM-DD": move the follow-up encounter to that date (keep the time).
    - followup_class: set the follow-up encounter_type and its place_of_service from config.
    - coverage_end "YYYY-MM-DD": end the patient's coverage on that date and delete later periods.
    - no_coverage true: delete all coverage rows for the patient.
    """
    raise NotImplementedError("T12")


def load_transcript(con: sqlite3.Connection, visit: dict) -> list[TranscriptSegment]:
    """Insert the visit's segments into transcript_segment and return them.

    Visit segments are [segment_id, speaker, text]; encounter_id = visit["followup_encounter_id"];
    start_ms = index * 8000, end_ms = start_ms + 7000.
    """
    raise NotImplementedError("T12")
