"""SQLite store: the mock EHR (loaded from the Synthea subset) plus workflow tables.

Task T02 (connect, load_ehr, age_on, log_event, send_message) and T12 (apply_overrides,
load_transcript). Schema: asthma_flow/schema.sql (do not change).
"""
import csv
import hashlib
import json
import sqlite3
from datetime import date
from pathlib import Path

from pydantic import BaseModel

from .config import SUBSET, cfg
from .contracts import TranscriptSegment

SCHEMA_FILE = Path(__file__).with_name("schema.sql")


def _null(value: str) -> str | None:
    """Convert an empty CSV field to None."""
    return value if value != "" else None


def _read_csv(path: Path) -> list[dict[str, str]]:
    """Read a UTF-8 CSV file into a list of row dicts."""
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    """Open SQLite at `path`, set row_factory = sqlite3.Row, and create all tables from schema.sql."""
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))
    return con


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
    pos_map = cfg("service_codes")["encounter_class_to_pos"]
    payer = cfg("payer_mock_qhp")

    patients = _read_csv(subset_dir / "patients.csv")
    patient_names = {r["Id"]: (r["FIRST"], r["LAST"]) for r in patients}
    con.executemany(
        "INSERT INTO patient (patient_id, given_name, family_name, birth_date, sex, death_date) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [(r["Id"], _null(r["FIRST"]), _null(r["LAST"]), r["BIRTHDATE"],
          _null(r["GENDER"]), _null(r["DEATHDATE"])) for r in patients],
    )

    organizations = _read_csv(subset_dir / "organizations.csv")
    con.executemany(
        "INSERT INTO organization (organization_id, name, npi) VALUES (?, ?, ?)",
        [(r["Id"], _null(r["NAME"]), _null(r["NPI"])) for r in organizations],
    )

    providers = _read_csv(subset_dir / "providers.csv")
    con.executemany(
        "INSERT INTO provider (provider_id, name, npi, specialty, organization_id) "
        "VALUES (?, ?, ?, ?, ?)",
        [(r["Id"], _null(r["NAME"]), _null(r["NPI"]), _null(r["SPECIALITY"]),
          _null(r["ORGANIZATION"])) for r in providers],
    )

    encounters = _read_csv(subset_dir / "encounters.csv")
    con.executemany(
        "INSERT INTO encounter (encounter_id, patient_id, encounter_type, started_at, ended_at, "
        "provider_id, organization_id, reason_system, reason_code, reason_text, description, "
        "place_of_service) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(r["Id"], r["PATIENT"], r["ENCOUNTERCLASS"], r["START"], _null(r["STOP"]),
          _null(r["PROVIDER"]), _null(r["ORGANIZATION"]),
          "SNOMED" if r["REASONCODE"] else None, _null(r["REASONCODE"]),
          _null(r["REASONDESCRIPTION"]), _null(r["DESCRIPTION"]),
          pos_map.get(r["ENCOUNTERCLASS"])) for r in encounters],
    )

    conditions = _read_csv(subset_dir / "conditions.csv")
    con.executemany(
        "INSERT INTO condition (patient_id, encounter_id, code_system, code, description, "
        "onset, abatement) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(r["PATIENT"], _null(r["ENCOUNTER"]), _null(r["SYSTEM"]), _null(r["CODE"]),
          _null(r["DESCRIPTION"]), _null(r["START"]), _null(r["STOP"])) for r in conditions],
    )

    medications = _read_csv(subset_dir / "medications.csv")
    con.executemany(
        "INSERT INTO medication (patient_id, encounter_id, code_system, code, description, "
        "start, stop) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(r["PATIENT"], _null(r["ENCOUNTER"]), "RxNorm", _null(r["CODE"]),
          _null(r["DESCRIPTION"]), _null(r["START"]), _null(r["STOP"])) for r in medications],
    )

    allergies = _read_csv(subset_dir / "allergies.csv")
    con.executemany(
        "INSERT INTO allergy (patient_id, code, description, start, stop) VALUES (?, ?, ?, ?, ?)",
        [(r["PATIENT"], _null(r["CODE"]), _null(r["DESCRIPTION"]),
          _null(r["START"]), _null(r["STOP"])) for r in allergies],
    )

    transitions = _read_csv(subset_dir / "payer_transitions.csv")
    coverage_rows = []
    for r in transitions:
        pid = r["PATIENT"]
        given, family = patient_names.get(pid, ("", ""))
        sub_name = f"Synthetic guardian of {given} {family}".strip()
        period_start = r["START_DATE"][:10]
        period_end = r["END_DATE"][:10] if r["END_DATE"] else None
        source_note = f"synthea_payer:{r['PAYER']}" if r["PAYER"] else None
        coverage_rows.append((
            f"{pid}:{r['START_DATE']}", pid, payer["payer_id"], payer["name"],
            _null(r["MEMBERID"]), payer["subscriber_relationship"], sub_name,
            period_start, period_end, source_note,
        ))
    con.executemany(
        "INSERT INTO coverage (coverage_id, patient_id, payer_id, payer_name, member_id, "
        "subscriber_relationship, subscriber_name, period_start, period_end, source_note) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        coverage_rows,
    )

    con.commit()
    return {
        "patient": len(patients),
        "organization": len(organizations),
        "provider": len(providers),
        "encounter": len(encounters),
        "condition": len(conditions),
        "medication": len(medications),
        "allergy": len(allergies),
        "coverage": len(transitions),
    }


def age_on(birth_date: date, on: date) -> int:
    """Whole years of age on `on` (birthday not yet reached that year -> one less)."""
    return on.year - birth_date.year - ((on.month, on.day) < (birth_date.month, birth_date.day))


def log_event(con: sqlite3.Connection, entity: str, entity_id: str,
              from_status: str | None, to_status: str, reason: str) -> None:
    """Append one row to workflow_event (the audit trail)."""
    con.execute(
        "INSERT INTO workflow_event (entity, entity_id, from_status, to_status, reason) "
        "VALUES (?, ?, ?, ?, ?)",
        (entity, entity_id, from_status, to_status, reason),
    )
    con.commit()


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
    msg_id = message_id_for(message_type, payload)
    cur = con.execute(
        "INSERT OR IGNORE INTO agent_message "
        "(message_id, message_type, sender, recipient, correlation_id, payload_json) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (msg_id, message_type, sender, recipient, correlation_id, payload.model_dump_json()),
    )
    con.commit()
    return msg_id, cur.rowcount == 1


def apply_overrides(con: sqlite3.Connection, visit: dict) -> None:
    """Apply a visit file's "overrides" to the loaded EHR (eval cases only).

    Supported keys (all optional):
    - followup_date "YYYY-MM-DD": move the follow-up encounter to that date (keep the time).
    - followup_class: set the follow-up encounter_type and its place_of_service from config.
    - coverage_end "YYYY-MM-DD": end the patient's coverage on that date and delete later periods.
    - no_coverage true: delete all coverage rows for the patient.
    """
    overrides = visit.get("overrides") or {}
    followup_id = visit["followup_encounter_id"]
    patient_id = visit["patient_id"]

    followup_date = overrides.get("followup_date")
    if followup_date:
        target_date = date.fromisoformat(followup_date)
        enc = con.execute(
            "SELECT started_at, ended_at FROM encounter WHERE encounter_id = ?",
            (followup_id,),
        ).fetchone()
        if enc is None:
            raise ValueError(f"Encounter not found: {followup_id}")
        delta = target_date - date.fromisoformat(enc["started_at"][:10])
        new_started = f"{followup_date}{enc['started_at'][10:]}"
        new_ended = (
            f"{(date.fromisoformat(enc['ended_at'][:10]) + delta).isoformat()}{enc['ended_at'][10:]}"
            if enc["ended_at"] else None
        )
        con.execute(
            "UPDATE encounter SET started_at = ?, ended_at = ? WHERE encounter_id = ?",
            (new_started, new_ended, followup_id),
        )
        log_event(con, "ehr_override", followup_id, None, "followup_date", str(followup_date))

    followup_class = overrides.get("followup_class")
    if followup_class:
        pos = cfg("service_codes")["encounter_class_to_pos"].get(followup_class)
        cur = con.execute(
            "UPDATE encounter SET encounter_type = ?, place_of_service = ? WHERE encounter_id = ?",
            (followup_class, pos, followup_id),
        )
        if cur.rowcount == 0:
            raise ValueError(f"Encounter not found: {followup_id}")
        log_event(con, "ehr_override", followup_id, None, "followup_class", str(followup_class))

    coverage_end = overrides.get("coverage_end")
    if coverage_end:
        date.fromisoformat(coverage_end)
        con.execute(
            "DELETE FROM coverage WHERE patient_id = ? AND substr(period_start, 1, 10) > ?",
            (patient_id, coverage_end),
        )
        con.execute(
            "UPDATE coverage SET period_end = ? "
            "WHERE patient_id = ? AND substr(period_start, 1, 10) <= ? "
            "AND (period_end IS NULL OR substr(period_end, 1, 10) > ?)",
            (coverage_end, patient_id, coverage_end, coverage_end),
        )
        log_event(con, "ehr_override", patient_id, None, "coverage_end", str(coverage_end))

    if overrides.get("no_coverage"):
        con.execute("DELETE FROM coverage WHERE patient_id = ?", (patient_id,))
        log_event(con, "ehr_override", patient_id, None, "no_coverage", "true")


def load_transcript(con: sqlite3.Connection, visit: dict) -> list[TranscriptSegment]:
    """Insert the visit's segments into transcript_segment and return them.

    Visit segments are [segment_id, speaker, text]; encounter_id = visit["followup_encounter_id"];
    start_ms = index * 8000, end_ms = start_ms + 7000.
    """
    encounter_id = visit["followup_encounter_id"]
    segments = [
        TranscriptSegment(
            segment_id=seg_id,
            encounter_id=encounter_id,
            speaker=speaker,
            start_ms=idx * 8000,
            end_ms=idx * 8000 + 7000,
            text=text,
        )
        for idx, (seg_id, speaker, text) in enumerate(visit["segments"])
    ]
    con.executemany(
        "INSERT INTO transcript_segment (segment_id, encounter_id, speaker, start_ms, end_ms, text) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [(s.segment_id, s.encounter_id, s.speaker, s.start_ms, s.end_ms, s.text) for s in segments],
    )
    con.commit()
    return segments
