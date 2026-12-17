"""One visit end to end: Guardian -> Scribe -> approval -> RCM -> Guardian. Tasks T11, T12."""
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from . import approval as approval_mod
from . import guardian, rcm, scribe, store
from .config import VISITS, cfg
from .contracts import ApprovalRecord, ClaimPacket, ClaimResult, PreVisitChecklist, SoapNote
from .payer import MockPayer


def load_visit(path: Path) -> dict:
    """Read a visit JSON file and check it has the required keys (tasks/T12.md).
    Returns the dict. The "gold" block must never be passed to any agent."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("visit file must contain a JSON object")

    required = (
        "visit_id", "title", "difficulty", "patient_id", "episode_encounter_id",
        "followup_encounter_id", "segments", "simulated_clinician", "gold",
    )
    missing = [k for k in required if k not in data]
    if missing:
        raise ValueError(f"visit missing required key(s): {', '.join(missing)}")

    if data["difficulty"] not in ("normal", "hard"):
        raise ValueError(f"invalid difficulty {data['difficulty']!r}: expected 'normal' or 'hard'")

    segments = data["segments"]
    if not isinstance(segments, list):
        raise ValueError("visit segments must be a list")
    seen_ids: set[str] = set()
    for idx, seg in enumerate(segments):
        if not isinstance(seg, list) or len(seg) != 3 or not all(isinstance(x, str) for x in seg):
            raise ValueError(f"segment {idx} must be [id, speaker, text]")
        seg_id, speaker, _ = seg
        if not seg_id:
            raise ValueError(f"segment {idx} has an empty id")
        if speaker not in ("clinician", "parent", "child"):
            raise ValueError(f"invalid speaker {speaker!r} in segment {seg_id!r}")
        if seg_id in seen_ids:
            raise ValueError(f"duplicate segment id {seg_id!r}")
        seen_ids.add(seg_id)

    gold = data["gold"]
    if not isinstance(gold, dict):
        raise ValueError("visit gold must be an object")
    missing_gold = [k for k in ("facts", "codes", "workflow") if k not in gold]
    if missing_gold:
        raise ValueError(f"visit gold missing required key(s): {', '.join(missing_gold)}")

    if data.get("overrides") is None:
        data["overrides"] = {}
    elif not isinstance(data["overrides"], dict):
        raise ValueError("visit overrides must be an object")
    if data.get("payer_scenario") is None:
        data["payer_scenario"] = "default"
    if data.get("hard_reason") is None:
        data["hard_reason"] = ""
    return data


def _episode_date(con: sqlite3.Connection, episode_id: str) -> date:
    """Return the AAF-E episode date (ended_at for inpatient, else started_at)."""
    enc = con.execute(
        "SELECT encounter_type, started_at, ended_at FROM encounter WHERE encounter_id = ?",
        (episode_id,),
    ).fetchone()
    if enc is None:
        raise ValueError(f"Episode encounter not found: {episode_id}")
    raw = enc["ended_at"] if enc["encounter_type"] == "inpatient" and enc["ended_at"] else enc["started_at"]
    return date.fromisoformat(raw[:10])


def _format_note_md(note: SoapNote) -> str:
    """Render a SoapNote to markdown with sources, flags, and diagnosis statuses."""
    lines = [
        f"# SOAP Note: {note.note_id} (v{note.version})",
        "",
        f"- Encounter: `{note.encounter_id}`",
        f"- Status: **{note.status}**",
        f"- Model: `{note.model}` (`{note.prompt_version}`)",
        "",
        "## Statements",
    ]
    for st in note.statements:
        sources = ", ".join(st.source_ids) if st.source_ids else "none"
        flags = f" [flags: {', '.join(st.flags)}]" if st.flags else ""
        lines.append(
            f"- **{st.statement_id}** [{st.section}] ({st.attributed_to}, {st.status}): "
            f"{st.text} [sources: {sources}]{flags}"
        )
    lines.extend(["", "## Diagnoses"])
    if not note.diagnoses:
        lines.append("- None")
    for dx in note.diagnoses:
        sources = ", ".join(dx.source_ids) if dx.source_ids else "none"
        issues = f" — issues: {'; '.join(dx.issues)}" if dx.issues else ""
        lines.append(
            f"- `{dx.icd10}` {dx.label} ({dx.certainty}, **{dx.status}**) "
            f"[sources: {sources}]{issues}"
        )
    return "\n".join(lines) + "\n"


def _format_checklist_md(checklist: PreVisitChecklist) -> str:
    """Render a PreVisitChecklist to markdown."""
    lines = [
        f"# Pre-Visit Checklist: {checklist.gap_id}",
        "",
        f"- Patient: `{checklist.patient_id}`",
        "",
        "## Items",
    ]
    for item in checklist.items:
        sources = ", ".join(item.source_ids) if item.source_ids else "none"
        lines.append(
            f"- **[{item.category} / {item.kind}]** {item.text} [sources: {sources}]"
        )
    return "\n".join(lines) + "\n"


def _approve_note(con: sqlite3.Connection, note: SoapNote, clinician: dict,
                  interactive: bool, simulated: bool) -> bool:
    """Approve the SOAP note interactively or from simulated_clinician config."""
    if interactive:
        print(_format_note_md(note))
        approved = input("Approve note? [y/N] ").strip().lower() in ("y", "yes")
    else:
        approved = bool(clinician.get("approve_note", False))
    if not approved:
        return False

    note.status = "APPROVED"
    con.execute(
        "UPDATE note SET status = ? WHERE note_id = ? AND version = ?",
        ("APPROVED", note.note_id, note.version),
    )
    con.commit()
    store.log_event(
        con, "note", f"{note.note_id}:v{note.version}", "DRAFT", "APPROVED",
        "simulated clinician approval" if simulated else "clinician approval",
    )
    return True


def _approve_claim(con: sqlite3.Connection, packet: ClaimPacket, note_approved: bool,
                   interactive: bool, simulated: bool) -> ApprovalRecord | None:
    """Approve the claim packet if AWAITING_APPROVAL and the note is approved."""
    if packet.status != "AWAITING_APPROVAL" or not note_approved:
        return None

    if interactive:
        print(f"Claim {packet.claim_id} | service_date={packet.service_date} | POS={packet.place_of_service}")
        print("Diagnoses:", ", ".join(f"{d.pointer}:{d.icd10}" for d in packet.diagnoses))
        print("Service lines:", ", ".join(
            f"{l.code}({','.join(l.modifiers)})" if l.modifiers else l.code
            for l in packet.service_lines
        ))
        for iss in packet.issues:
            print(f"  {iss.severity} {iss.rule_id}: {iss.message}")
        if input("Approve claim? [y/N] ").strip().lower() not in ("y", "yes"):
            return None

    approver_id = cfg("clinic")["simulated_approver_id"]
    record = approval_mod.approve(packet, approver_id, packet.service_date, simulated)
    packet.status = "APPROVED"
    con.execute(
        "UPDATE claim SET status = ?, packet_json = ?, content_hash = ? WHERE claim_id = ?",
        ("APPROVED", packet.model_dump_json(), record.content_hash, packet.claim_id),
    )
    con.execute(
        "INSERT INTO note_approval "
        "(claim_id, note_id, note_version, content_hash, approver_id, approved_on, simulated) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            record.claim_id,
            record.note_id,
            record.note_version,
            record.content_hash,
            record.approver_id,
            record.approved_on.isoformat(),
            int(record.simulated),
        ),
    )
    con.commit()
    store.log_event(
        con, "claim", packet.claim_id, "AWAITING_APPROVAL", "APPROVED",
        f"SIMULATED approval {record.content_hash}" if simulated else f"approval {record.content_hash}",
    )
    if simulated:
        print(f"SIMULATED CLINICIAN APPROVAL: {record.content_hash}")
    return record


class _RecordingLLM:
    """Wrap an LLM client to record validated responses without prompt text."""

    def __init__(self, llm) -> None:
        """Store the wrapped client, its model name, and recorded call payloads."""
        self._llm = llm
        self.model = llm.model
        self.calls: list[dict] = []

    def generate(self, system: str, user: str, schema, prompt_version: str):
        """Forward generate() to the wrapped LLM and record prompt_version + response."""
        result = self._llm.generate(system, user, schema, prompt_version)
        self.calls.append({
            "prompt_version": prompt_version,
            "response": result.model_dump(mode="json"),
        })
        return result


def _write_artifacts(out_dir: Path, artifacts: dict) -> None:
    """Write JSON artifacts plus note.md, checklist.md, and trace.json into out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    json_keys = (
        "gap_before", "checklist", "note", "packet",
        "approval", "claim_result", "outcome", "gap_after",
    )
    for key in json_keys:
        val = artifacts[key]
        text = val.model_dump_json(indent=2) if val is not None else "null"
        (out_dir / f"{key}.json").write_text(text, encoding="utf-8")
    (out_dir / "note.md").write_text(_format_note_md(artifacts["note"]), encoding="utf-8")
    (out_dir / "checklist.md").write_text(_format_checklist_md(artifacts["checklist"]), encoding="utf-8")
    (out_dir / "trace.json").write_text(json.dumps(artifacts["trace"], indent=2), encoding="utf-8")


def run_visit(visit: dict, llm, db_path: str = ":memory:", interactive: bool = False,
              out_dir: Path | None = None) -> dict:
    """Run the full workflow for one visit and return an artifacts dict (tasks/T11.md):
    {"gap_before", "checklist", "note", "packet", "approval", "claim_result", "outcome",
     "gap_after", "payer_claim_count", "trace"} (trace: tasks/T15.md).
    If out_dir is given, also write each artifact there."""
    rec = _RecordingLLM(llm)
    if out_dir is not None:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)

    con = store.connect(db_path)
    try:
        store.load_ehr(con)
        store.apply_overrides(con, visit)
        segments = store.load_transcript(con, visit)

        episode_id = visit["episode_encounter_id"]
        followup_id = visit["followup_encounter_id"]
        clinician_cfg = visit["simulated_clinician"]
        as_of = _episode_date(con, episode_id)

        gaps = guardian.find_gaps(con, as_of)
        referral = next((g for g in gaps if g.source_encounter_id == episode_id), None)
        if referral is None:
            raise ValueError(f"No care gap found for episode encounter: {episode_id}")
        store.send_message(con, "CareGapReferral", "guardian", "scribe", referral.gap_id, referral)

        checklist = scribe.build_checklist(con, referral)
        note = scribe.draft_note(con, referral, followup_id, segments, rec)

        packet = scribe.build_claim_packet(con, referral, note, followup_id, clinician_cfg)
        submit_on = packet.service_date + timedelta(days=1)
        packet.issues = rcm.precheck(con, packet, note, submit_on)
        has_block = any(iss.severity == "BLOCK" for iss in packet.issues)
        packet.status = "VALIDATION_FAILED" if has_block else "AWAITING_APPROVAL"
        con.execute(
            "UPDATE claim SET status = ?, packet_json = ? WHERE claim_id = ?",
            (packet.status, packet.model_dump_json(), packet.claim_id),
        )
        con.commit()
        store.log_event(
            con, "claim", packet.claim_id, "DRAFT", packet.status,
            ", ".join(i.rule_id for i in packet.issues if i.severity == "BLOCK") or "precheck passed",
        )

        simulated = not interactive
        note_approved = _approve_note(con, note, clinician_cfg, interactive, simulated)
        claim_approval = _approve_claim(con, packet, note_approved, interactive, simulated)

        payer = MockPayer(con, visit.get("payer_scenario", "default"))
        if claim_approval is not None:
            claim_result = rcm.submit(con, packet, claim_approval, payer, submit_on)
        else:
            blocking = [iss.rule_id for iss in packet.issues if iss.severity == "BLOCK"]
            claim_result = ClaimResult(
                gap_id=referral.gap_id,
                claim_id=packet.claim_id,
                encounter_id=followup_id,
                claim_status=packet.status,
                blocking_rules=blocking,
            )
        store.send_message(con, "ClaimResult", "rcm", "guardian", referral.gap_id, claim_result)

        if note_approved:
            outcome = scribe.visit_outcome(con, referral, note, followup_id)
            store.send_message(con, "VisitOutcome", "scribe", "guardian", referral.gap_id, outcome)
        else:
            outcome = None

        gap_after = guardian.apply_outcome(con, referral.gap_id, outcome, claim_result)
        trace = {
            "llm_calls": rec.calls,
            "messages": [
                dict(r) for r in con.execute(
                    "SELECT message_type, sender, recipient, correlation_id "
                    "FROM agent_message ORDER BY rowid"
                )
            ],
            "events": [
                dict(r) for r in con.execute(
                    "SELECT entity, entity_id, from_status, to_status, reason "
                    "FROM workflow_event ORDER BY seq"
                )
            ],
            "claim_events": [
                dict(r) for r in con.execute(
                    "SELECT claim_id, status, carc_json FROM claim_event ORDER BY seq"
                )
            ],
        }
        artifacts = {
            "gap_before": referral,
            "checklist": checklist,
            "note": note,
            "packet": packet,
            "approval": claim_approval,
            "claim_result": claim_result,
            "outcome": outcome,
            "gap_after": gap_after,
            "payer_claim_count": payer.claim_count(packet.claim_id),
            "trace": trace,
        }
    finally:
        con.close()

    if out_dir is not None:
        _write_artifacts(Path(out_dir), artifacts)
    return artifacts


def demo_visit_path() -> Path:
    """The visit used by `python -m asthma_flow demo`."""
    return VISITS / "v01_demo_37d59dbe.json"
