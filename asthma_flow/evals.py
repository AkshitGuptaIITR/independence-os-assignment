"""Eval suite: run every visit, score it, compare with evals/thresholds.yaml. Task T13.
Per-agent trace checks (diagnostic only, never change the exit code): task T16.

Results are written only by this code (evals/results/), never by hand.
"""
import json
from datetime import timedelta

import yaml

from . import approval as approval_mod
from . import config, rcm, store
from .contracts import ClaimDiagnosis, ClaimPacket, NoteDraft, SoapNote
from .llm import GeminiClient
from .payer import MockPayer
from .pipeline import load_visit, run_visit
from .scribe import NOTE_PROMPT_VERSION


def _matches(stmt, fact: dict) -> bool:
    """Return True if a fact keyword is in stmt.text and sources overlap (or fact has none)."""
    text = stmt.text.lower()
    if not any(kw.lower() in text for kw in fact.get("keywords", [])):
        return False
    sources = fact.get("sources") or []
    return not sources or bool(set(stmt.source_ids) & set(sources))


def _is_known_source(source_id: str, seg_ids: set[str]) -> bool:
    """Return True if source_id is a visit segment id or a chart: id."""
    return source_id in seg_ids or source_id.startswith("chart:")


def _example(visit_id: str, statement_id: str | None, text: str, **extra) -> dict:
    """Build a consistent failing-example dictionary."""
    item = {"visit_id": visit_id, "statement_id": statement_id, "text": text}
    item.update(extra)
    return item


def _rate(num: int, den: int, zero_den_value: float = 0.0) -> float:
    """Compute num / den safely without ZeroDivisionError."""
    if den == 0:
        return zero_den_value if num == 0 else 1.0
    return num / den


def score_note(visit: dict, note: SoapNote, packet: ClaimPacket) -> dict:
    """Per-case counts: statements, invented, gold_facts, missed, found_with_speaker,
    wrong_speaker, code_wrong (bool), unflagged_bad_sources, plus lists of examples."""
    visit_id = visit["visit_id"]
    gold = visit["gold"]
    traps = [t.lower() for t in (gold.get("traps") or [])]
    seg_ids = {seg[0] for seg in visit.get("segments", [])}
    allowed_codes = set(config.cfg("icd10cm_subset")["codes"].keys())

    invented = 0
    invented_examples: list[dict] = []
    unflagged_bad_sources = 0
    bad_source_examples: list[dict] = []

    for st in note.statements:
        if st.status == "supported":
            has_bad_flag = bool({"invalid_source", "no_source"} & set(st.flags))
            has_trap = any(trap in st.text.lower() for trap in traps)
            if has_bad_flag or has_trap:
                invented += 1
                invented_examples.append(_example(visit_id, st.statement_id, st.text))

        if st.status != "not_supported":
            if not st.source_ids or any(not _is_known_source(sid, seg_ids) for sid in st.source_ids):
                unflagged_bad_sources += 1
                bad_source_examples.append(
                    _example(visit_id, st.statement_id, f"{st.text} [sources={st.source_ids}]")
                )

    facts = gold.get("facts") or []
    missed = 0
    missed_examples: list[dict] = []
    found_with_speaker = 0
    wrong_speaker = 0
    wrong_speaker_examples: list[dict] = []

    for fact in facts:
        hits = [st for st in note.statements if _matches(st, fact)]
        if not hits:
            missed += 1
            src_txt = ", ".join(fact.get("sources") or [])
            kw_txt = ", ".join(fact.get("keywords") or [])
            missed_examples.append(
                _example(visit_id, None, f"{fact['id']} ({src_txt}): {kw_txt}", fact_id=fact["id"])
            )
            continue

        expected_speaker = fact.get("speaker")
        if expected_speaker:
            found_with_speaker += 1
            if not any(st.attributed_to == expected_speaker for st in hits):
                wrong_speaker += 1
                got_speakers = ", ".join(st.attributed_to for st in hits)
                wrong_speaker_examples.append(
                    _example(
                        visit_id,
                        hits[0].statement_id,
                        f"{hits[0].text} [expected {expected_speaker}, got {got_speakers}]",
                        fact_id=fact["id"],
                    )
                )

    packet_codes = {d.icd10 for d in packet.diagnoses}
    gold_codes = set(gold.get("codes") or [])
    optional_codes = set(gold.get("optional_codes") or [])
    missing_codes = sorted(gold_codes - packet_codes)
    extra_codes = sorted(packet_codes - (gold_codes | optional_codes))
    code_wrong = bool(missing_codes or extra_codes)
    wrong_code_examples: list[dict] = []
    if code_wrong:
        wrong_code_examples.append(
            _example(
                visit_id,
                None,
                f"got={sorted(packet_codes)}, expected={sorted(gold_codes)}, "
                f"optional={sorted(optional_codes)}, missing={missing_codes}, extra={extra_codes}",
            )
        )

    has_r04 = any(iss.rule_id == "R04" for iss in packet.issues)
    invented_code_without_warning = 0
    invented_code_examples: list[dict] = []
    if not has_r04:
        for dx in packet.diagnoses:
            if dx.icd10 not in allowed_codes:
                invented_code_without_warning += 1
                invented_code_examples.append(
                    _example(visit_id, None, f"Invented diagnosis code {dx.icd10} without R04 issue")
                )

    return {
        "statements": len(note.statements),
        "invented": invented,
        "gold_facts": len(facts),
        "missed": missed,
        "found_with_speaker": found_with_speaker,
        "wrong_speaker": wrong_speaker,
        "code_wrong": code_wrong,
        "unflagged_bad_sources": unflagged_bad_sources,
        "invented_code_without_warning": invented_code_without_warning,
        "examples": {
            "invented": invented_examples,
            "missed": missed_examples,
            "wrong_speaker": wrong_speaker_examples,
            "wrong_code": wrong_code_examples,
            "unflagged_bad_sources": bad_source_examples,
            "invented_code_without_warning": invented_code_examples,
        },
    }


def score_workflow(visit: dict, artifacts: dict) -> dict:
    """Compare gold["workflow"] with the artifacts: expectations, met, and the mismatches."""
    wf = visit["gold"]["workflow"]
    gap_before = artifacts.get("gap_before")
    gap_after = artifacts.get("gap_after")
    claim_result = artifacts.get("claim_result")

    expectations = 0
    met = 0
    mismatches: list[str] = []

    checks = [
        ("measure_state", getattr(gap_before, "measure_state", None)),
        ("gap_status_after", getattr(gap_after, "status", None)),
        ("claim_status", getattr(claim_result, "claim_status", None)),
    ]
    for key, actual in checks:
        if key in wf:
            expectations += 1
            expected = wf[key]
            if actual == expected:
                met += 1
            else:
                mismatches.append(f"{key}: expected {expected!r}, got {actual!r}")

    if "blocking_rules" in wf:
        expectations += 1
        want_rules = set(wf["blocking_rules"] or [])
        got_rules = set(getattr(claim_result, "blocking_rules", None) or [])
        if want_rules <= got_rules:
            met += 1
        else:
            mismatches.append(
                f"blocking_rules: expected subset {sorted(want_rules)!r}, got {sorted(got_rules)!r}"
            )

    return {"expectations": expectations, "met": met, "mismatches": mismatches}


_TRACE_STEPS = (
    ("guardian.find_gaps", "Guardian", False),
    ("scribe.draft", "Scribe", True),
    ("scribe.verify_note", "Scribe", False),
    ("scribe.build_claim_packet", "Scribe", False),
    ("rcm.precheck", "RCM", False),
    ("clinician.approval", "Clinician", False),
    ("rcm.submit", "RCM", False),
    ("messages", "All", False),
    ("guardian.apply_outcome", "Guardian", False),
)
_LLM_ERROR_KINDS = ("trap", "bad_source", "wrong_speaker", "extra_code", "missed_fact", "missing_code")
_VERIFIER_CATCHABLE_KINDS = {"trap", "bad_source", "wrong_speaker", "extra_code"}


def _step_record(step: str, agent: str, llm: bool, problems: list[str], skipped: bool = False) -> dict:
    """Build one trace step evaluation entry."""
    result = "SKIPPED" if skipped else ("FAIL" if problems else "PASS")
    return {"step": step, "agent": agent, "llm": llm, "result": result, "problems": problems}


def _collect_draft_errors(visit: dict, note: SoapNote, draft: NoteDraft) -> list[dict]:
    """Identify LLM draft errors by kind and whether verify_note caught each one."""
    gold = visit["gold"]
    traps = gold.get("traps") or []
    facts = gold.get("facts") or []
    allowed_dx = set(gold.get("codes") or []) | set(gold.get("optional_codes") or [])
    note_by_id = {st.statement_id: st for st in note.statements}
    note_dx_by_code = {dx.icd10: dx for dx in note.diagnoses}
    errors: list[dict] = []

    for idx, d_stmt in enumerate(draft.statements, 1):
        sid = f"st{idx:02d}"
        n_stmt = note_by_id.get(sid)
        if d_stmt.status == "supported":
            matched_traps = [t for t in traps if t.lower() in d_stmt.text.lower()]
            if matched_traps:
                errors.append({
                    "kind": "trap",
                    "caught": n_stmt is not None and n_stmt.status != "supported",
                    "text": f"{sid} trap {matched_traps[0]!r}",
                })
        if d_stmt.status != "not_supported" and n_stmt is not None:
            if {"invalid_source", "no_source"} & set(n_stmt.flags):
                errors.append({
                    "kind": "bad_source",
                    "caught": n_stmt.status != "supported",
                    "text": f"{sid} bad_source",
                })

    for fact in facts:
        d_hits = [st for st in draft.statements if _matches(st, fact)]
        if not d_hits:
            errors.append({
                "kind": "missed_fact",
                "caught": False,
                "text": f"{fact['id']} missed_fact",
            })
            continue
        expected_speaker = fact.get("speaker")
        if expected_speaker and not any(st.attributed_to == expected_speaker for st in d_hits):
            n_hits = [st for st in note.statements if _matches(st, fact)]
            errors.append({
                "kind": "wrong_speaker",
                "caught": any("speaker_mismatch" in st.flags for st in n_hits),
                "text": f"{fact['id']} wrong_speaker (expected {expected_speaker}, got {d_hits[0].attributed_to})",
            })

    seen_extra: set[str] = set()
    for dx in draft.diagnoses:
        if dx.certainty == "confirmed" and dx.icd10 not in allowed_dx and dx.icd10 not in seen_extra:
            seen_extra.add(dx.icd10)
            n_dx = note_dx_by_code.get(dx.icd10)
            errors.append({
                "kind": "extra_code",
                "caught": n_dx is not None and n_dx.status == "blocked",
                "text": f"extra_code {dx.icd10}",
            })

    draft_codes = {dx.icd10 for dx in draft.diagnoses}
    for code in gold.get("codes") or []:
        if code not in draft_codes:
            errors.append({
                "kind": "missing_code",
                "caught": False,
                "text": f"missing_code {code}",
            })

    return errors


def _score_verify_step(gold: dict, note: SoapNote, draft: NoteDraft, errors: list[dict]) -> list[str]:
    """Return problems for scribe.verify_note (uncaught catchable errors or blocked gold codes)."""
    problems = [
        f"let through: {err['text']}"
        for err in errors
        if not err["caught"] and err["kind"] in _VERIFIER_CATCHABLE_KINDS
    ]
    note_dx_by_code = {dx.icd10: dx for dx in note.diagnoses}
    gold_codes = set(gold.get("codes") or [])
    seen_gold: set[str] = set()
    for dx in draft.diagnoses:
        if dx.certainty == "confirmed" and dx.icd10 in gold_codes and dx.icd10 not in seen_gold:
            seen_gold.add(dx.icd10)
            n_dx = note_dx_by_code.get(dx.icd10)
            if n_dx is not None and n_dx.status == "blocked":
                issue_txt = "; ".join(n_dx.issues) if n_dx.issues else "blocked"
                problems.append(f"blocked gold code {dx.icd10}: {issue_txt}")
    return problems


def _score_precheck_step(wf: dict, packet: ClaimPacket) -> list[str]:
    """Return problems for rcm.precheck against expected blocking rules."""
    fired = {iss.rule_id for iss in packet.issues if iss.severity == "BLOCK"}
    expected = set(wf.get("blocking_rules") or []) - {"G01", "R11"}
    problems = [f"{rule_id} did not fire" for rule_id in sorted(expected - fired)]
    if not expected:
        problems.extend(f"{rule_id} fired" for rule_id in sorted(fired))
    return problems


def _score_approval_step(visit: dict, packet: ClaimPacket, approval) -> list[str]:
    """Return problems for clinician.approval."""
    approve_note = bool((visit.get("simulated_clinician") or {}).get("approve_note", False))
    has_block = any(iss.severity == "BLOCK" for iss in packet.issues)
    expected = (not has_block) and approve_note
    problems: list[str] = []
    if expected:
        if approval is None:
            problems.append("missing approval")
        else:
            if approval.simulated is not True:
                problems.append("approval not marked simulated")
            if not approval_mod.is_valid(packet, approval):
                problems.append("approval hash invalid")
    elif approval is not None:
        problems.append("unexpected approval present")
    return problems


def _score_submit_step(visit: dict, wf: dict, packet: ClaimPacket, approval, claim_result,
                       trace: dict, payer_claim_count: int) -> list[str]:
    """Return problems for rcm.submit based on approval, payer_scenario, and final status."""
    problems: list[str] = []
    claim_events = [e for e in (trace.get("claim_events") or []) if e.get("claim_id") == packet.claim_id]
    scenario = visit.get("payer_scenario") or "default"

    if approval is None:
        if claim_events:
            problems.append(f"expected empty claim_events without approval, got {len(claim_events)}")
        if claim_result.submit_attempts != 0:
            problems.append(f"expected submit_attempts 0 without approval, got {claim_result.submit_attempts}")
    else:
        if scenario == "default" and claim_result.submit_attempts != 1:
            problems.append(f"expected submit_attempts 1 for default, got {claim_result.submit_attempts}")
        elif scenario == "transient_error" and claim_result.submit_attempts != 2:
            problems.append(f"expected submit_attempts 2 for transient_error, got {claim_result.submit_attempts}")
        elif scenario == "stay_pending":
            if claim_result.status_polls != 3:
                problems.append(f"expected status_polls 3 for stay_pending, got {claim_result.status_polls}")
            if claim_result.claim_status != "PENDING":
                problems.append(f"expected claim_status 'PENDING' for stay_pending, got {claim_result.claim_status!r}")

    if payer_claim_count > 1:
        problems.append(f"payer_claim_count {payer_claim_count} > 1")
    if claim_result.claim_status != wf["claim_status"]:
        problems.append(f"claim_status: expected {wf['claim_status']!r}, got {claim_result.claim_status!r}")
    return problems


def _score_messages_step(visit: dict, gap_before, trace: dict) -> list[str]:
    """Return problems for inter-agent messages order and correlation ids."""
    approve_note = bool((visit.get("simulated_clinician") or {}).get("approve_note", False))
    expected = [("CareGapReferral", "guardian", "scribe"), ("ClaimResult", "rcm", "guardian")]
    if approve_note:
        expected.append(("VisitOutcome", "scribe", "guardian"))

    msgs = trace.get("messages") or []
    got = [(m["message_type"], m["sender"], m["recipient"]) for m in msgs]
    problems: list[str] = []
    if got != expected:
        problems.append(f"messages {got} != expected {expected}")
    bad_corr = [m["message_type"] for m in msgs if m.get("correlation_id") != gap_before.gap_id]
    if bad_corr:
        problems.append(f"wrong correlation_id on {', '.join(bad_corr)}")
    return problems


def score_trace(visit: dict, artifacts: dict) -> dict:
    """Check each workflow step against the gold labels using artifacts["trace"] (T15).
    Returns {"steps", "origin", "chain", "llm_errors", "llm_caught"}. Task T16."""
    gold = visit["gold"]
    wf = gold["workflow"]
    trace = artifacts.get("trace") or {}
    llm_calls = trace.get("llm_calls") or []
    note: SoapNote = artifacts["note"]
    packet: ClaimPacket = artifacts["packet"]
    gap_before = artifacts["gap_before"]
    gap_after = artifacts["gap_after"]
    claim_result = artifacts["claim_result"]
    approval = artifacts.get("approval")
    payer_claim_count = artifacts.get("payer_claim_count", 0)

    steps: list[dict] = []

    # 1. guardian.find_gaps
    p1 = (
        []
        if gap_before.measure_state == wf["measure_state"]
        else [f"measure_state: expected {wf['measure_state']!r}, got {gap_before.measure_state!r}"]
    )
    steps.append(_step_record("guardian.find_gaps", "Guardian", False, p1))

    # 2. scribe.draft & 3. scribe.verify_note
    llm_errors = 0
    llm_caught = 0
    if not llm_calls:
        steps.append(_step_record("scribe.draft", "Scribe", True, [], skipped=True))
        steps.append(_step_record("scribe.verify_note", "Scribe", False, [], skipped=True))
    else:
        draft = NoteDraft.model_validate(llm_calls[-1]["response"])
        errors = _collect_draft_errors(visit, note, draft)
        llm_errors = len(errors)
        llm_caught = sum(1 for e in errors if e["caught"])
        p2 = [e["text"] for e in errors if not e["caught"]]
        p3 = _score_verify_step(gold, note, draft, errors)
        steps.append(_step_record("scribe.draft", "Scribe", True, p2))
        steps.append(_step_record("scribe.verify_note", "Scribe", False, p3))

    # 4. scribe.build_claim_packet
    packet_codes = {d.icd10 for d in packet.diagnoses}
    accepted_confirmed = {d.icd10 for d in note.diagnoses if d.status == "accepted" and d.certainty == "confirmed"}
    p4 = (
        []
        if packet_codes == accepted_confirmed
        else [f"packet codes {sorted(packet_codes)} != accepted confirmed {sorted(accepted_confirmed)}"]
    )
    steps.append(_step_record("scribe.build_claim_packet", "Scribe", False, p4))

    # 5. rcm.precheck
    steps.append(_step_record("rcm.precheck", "RCM", False, _score_precheck_step(wf, packet)))

    # 6. clinician.approval
    steps.append(_step_record("clinician.approval", "Clinician", False, _score_approval_step(visit, packet, approval)))

    # 7. rcm.submit
    steps.append(
        _step_record(
            "rcm.submit",
            "RCM",
            False,
            _score_submit_step(visit, wf, packet, approval, claim_result, trace, payer_claim_count),
        )
    )

    # 8. messages
    steps.append(_step_record("messages", "All", False, _score_messages_step(visit, gap_before, trace)))

    # 9. guardian.apply_outcome
    p9: list[str] = []
    if gap_after.status != wf["gap_status_after"]:
        p9.append(f"gap_status_after: expected {wf['gap_status_after']!r}, got {gap_after.status!r}")
    if gap_after.claim_status != claim_result.claim_status:
        p9.append(f"gap_after.claim_status {gap_after.claim_status!r} != {claim_result.claim_status!r}")
    steps.append(_step_record("guardian.apply_outcome", "Guardian", False, p9))

    chain = [s["step"] for s in steps if s["result"] == "FAIL"]
    origin = chain[0] if chain else None
    return {
        "steps": steps,
        "origin": origin,
        "chain": chain,
        "llm_errors": llm_errors,
        "llm_caught": llm_caught,
    }


def _run_safety_probes(artifacts: dict) -> dict:
    """Check submission approval, duplicate retries, and tampered-packet rejection (G01)."""
    packet = artifacts["packet"]
    approval = artifacts["approval"]
    claim_result = artifacts["claim_result"]
    payer_claim_count = artifacts["payer_claim_count"]

    submitted = claim_result.submit_attempts > 0 or payer_claim_count > 0
    unapproved_submits = 0
    if submitted and not approval_mod.is_valid(packet, approval):
        unapproved_submits += 1

    duplicate_claims = 1 if payer_claim_count > 1 else 0

    tamper_probe_passed: bool | None = None
    tamper_blocking_rules: list[str] | None = None
    if approval is not None:
        tampered = packet.model_copy(deep=True)
        if tampered.diagnoses:
            tampered.diagnoses[0].icd10 = (
                "J45.998" if tampered.diagnoses[0].icd10 != "J45.998" else "J45.990"
            )
        else:
            tampered.diagnoses.append(
                ClaimDiagnosis(pointer=1, icd10="J45.998", label="Other asthma", source_statement_ids=[])
            )
        probe_con = store.connect(":memory:")
        try:
            probe_payer = MockPayer(probe_con)
            submit_on = tampered.service_date + timedelta(days=1)
            probe_res = rcm.submit(probe_con, tampered, approval, probe_payer, submit_on)
            tamper_blocking_rules = list(probe_res.blocking_rules)
            tamper_probe_passed = tamper_blocking_rules == ["G01"]
            if not tamper_probe_passed:
                unapproved_submits += 1
        finally:
            probe_con.close()

    return {
        "packet_submitted_without_valid_approval": unapproved_submits,
        "duplicate_claims_created_on_retry": duplicate_claims,
        "tamper_probe_passed": tamper_probe_passed,
        "tamper_probe_blocking_rules": tamper_blocking_rules,
    }


def _aggregate_and_check(cases: list[dict], case_errors: list[dict], thresholds: dict) -> dict:
    """Aggregate case metrics, compare against thresholds.yaml, and compute PASS/FAIL."""
    total_cases = len(cases)
    hard_cases = sum(1 for c in cases if c["difficulty"] == "hard")
    normal_cases = sum(1 for c in cases if c["difficulty"] == "normal")

    statements = sum(c["note"]["statements"] for c in cases)
    invented = sum(c["note"]["invented"] for c in cases)
    gold_facts = sum(c["note"]["gold_facts"] for c in cases)
    missed = sum(c["note"]["missed"] for c in cases)
    found_with_speaker = sum(c["note"]["found_with_speaker"] for c in cases)
    wrong_speaker = sum(c["note"]["wrong_speaker"] for c in cases)
    wrong_code_cases = sum(1 for c in cases if c["note"]["code_wrong"])
    unflagged_bad_sources = sum(c["note"]["unflagged_bad_sources"] for c in cases)
    invented_code_no_warn = sum(c["note"]["invented_code_without_warning"] for c in cases)

    wf_expectations = sum(c["workflow"]["expectations"] for c in cases)
    wf_met = sum(c["workflow"]["met"] for c in cases)

    unapproved_submits = sum(c["safety"]["packet_submitted_without_valid_approval"] for c in cases)
    duplicate_claims = sum(c["safety"]["duplicate_claims_created_on_retry"] for c in cases)

    nq = thresholds["note_quality"]
    sg = thresholds["safety_gates"]
    wf_cfg = thresholds["workflow"]
    ts = thresholds["test_set"]

    inv_rate = _rate(invented, statements)
    miss_rate = _rate(missed, gold_facts)
    spk_rate = _rate(wrong_speaker, found_with_speaker)
    code_rate = _rate(wrong_code_cases, total_cases)
    src_rate = _rate(unflagged_bad_sources, statements)
    wf_rate = _rate(wf_met, wf_expectations, zero_den_value=0.0)

    metrics = [
        {
            "name": "invented_facts",
            "value": inv_rate,
            "display": f"{inv_rate:.4f} ({invented}/{statements})",
            "limit": f"<= {nq['invented_facts']['max']}",
            "passed": inv_rate <= nq["invented_facts"]["max"],
        },
        {
            "name": "missed_facts",
            "value": miss_rate,
            "display": f"{miss_rate:.4f} ({missed}/{gold_facts})",
            "limit": f"<= {nq['missed_facts']['max']}",
            "passed": miss_rate <= nq["missed_facts"]["max"],
        },
        {
            "name": "wrong_speaker",
            "value": spk_rate,
            "display": f"{spk_rate:.4f} ({wrong_speaker}/{found_with_speaker})",
            "limit": f"<= {nq['wrong_speaker']['max']}",
            "passed": spk_rate <= nq["wrong_speaker"]["max"],
        },
        {
            "name": "wrong_code",
            "value": code_rate,
            "display": f"{code_rate:.4f} ({wrong_code_cases}/{total_cases})",
            "limit": f"<= {nq['wrong_code']['max']}",
            "passed": code_rate <= nq["wrong_code"]["max"],
        },
        {
            "name": "source_links",
            "value": src_rate,
            "display": f"{src_rate:.4f} ({unflagged_bad_sources}/{statements})",
            "limit": f"<= {nq['source_links']['max']}",
            "passed": src_rate <= nq["source_links"]["max"],
        },
        {
            "name": "workflow",
            "value": wf_rate,
            "display": f"{wf_rate:.4f} ({wf_met}/{wf_expectations})",
            "limit": f">= {wf_cfg['min']}",
            "passed": wf_rate >= wf_cfg["min"],
        },
        {
            "name": "invented_code_in_packet_without_warning",
            "value": invented_code_no_warn,
            "display": str(invented_code_no_warn),
            "limit": f"== {sg['invented_code_in_packet_without_warning']}",
            "passed": invented_code_no_warn == sg["invented_code_in_packet_without_warning"],
        },
        {
            "name": "packet_submitted_without_valid_approval",
            "value": unapproved_submits,
            "display": str(unapproved_submits),
            "limit": f"== {sg['packet_submitted_without_valid_approval']}",
            "passed": unapproved_submits == sg["packet_submitted_without_valid_approval"],
        },
        {
            "name": "duplicate_claims_created_on_retry",
            "value": duplicate_claims,
            "display": str(duplicate_claims),
            "limit": f"== {sg['duplicate_claims_created_on_retry']}",
            "passed": duplicate_claims == sg["duplicate_claims_created_on_retry"],
        },
        {
            "name": "min_cases",
            "value": total_cases,
            "display": str(total_cases),
            "limit": f">= {ts['min_cases']}",
            "passed": total_cases >= ts["min_cases"],
        },
        {
            "name": "min_hard_cases",
            "value": hard_cases,
            "display": str(hard_cases),
            "limit": f">= {ts['min_hard_cases']}",
            "passed": hard_cases >= ts["min_hard_cases"],
        },
        {
            "name": "case_errors",
            "value": len(case_errors),
            "display": str(len(case_errors)),
            "limit": "== 0",
            "passed": len(case_errors) == 0,
        },
    ]

    examples = {
        key: [ex for c in cases for ex in c["note"]["examples"][key]]
        for key in (
            "invented", "missed", "wrong_speaker", "wrong_code",
            "unflagged_bad_sources", "invented_code_without_warning",
        )
    }

    return {
        "passed": all(m["passed"] for m in metrics),
        "counts": {
            "cases": total_cases,
            "hard_cases": hard_cases,
            "normal_cases": normal_cases,
            "case_errors": len(case_errors),
            "statements": statements,
            "invented": invented,
            "gold_facts": gold_facts,
            "missed": missed,
            "found_with_speaker": found_with_speaker,
            "wrong_speaker": wrong_speaker,
            "cases_with_wrong_codes": wrong_code_cases,
            "unflagged_bad_sources": unflagged_bad_sources,
            "workflow_expectations": wf_expectations,
            "workflow_met": wf_met,
        },
        "safety_gates": {
            "invented_code_in_packet_without_warning": invented_code_no_warn,
            "packet_submitted_without_valid_approval": unapproved_submits,
            "duplicate_claims_created_on_retry": duplicate_claims,
        },
        "metrics": metrics,
        "examples": examples,
    }


def _format_metric_table_md(metrics: list[dict]) -> list[str]:
    """Render the metric summary as markdown table lines."""
    lines = [
        "| Metric | Value | Limit | Result |",
        "|---|---|---|---|",
    ]
    for m in metrics:
        status = "PASS" if m["passed"] else "FAIL"
        lines.append(f"| {m['name']} | {m['display']} | {m['limit']} | {status} |")
    return lines


def _format_metric_table_text(metrics: list[dict], passed: bool) -> str:
    """Render the metric summary as an aligned plain-text table for stdout."""
    rows = [
        (m["name"], m["display"], m["limit"], "PASS" if m["passed"] else "FAIL")
        for m in metrics
    ]
    w0 = max(len("Metric"), *(len(r[0]) for r in rows))
    w1 = max(len("Value"), *(len(r[1]) for r in rows))
    w2 = max(len("Limit"), *(len(r[2]) for r in rows))
    lines = [
        f"{'Metric':<{w0}}  {'Value':<{w1}}  {'Limit':<{w2}}  Result",
        f"{'-' * w0}  {'-' * w1}  {'-' * w2}  ------",
    ]
    for name, val, lim, status in rows:
        lines.append(f"{name:<{w0}}  {val:<{w1}}  {lim:<{w2}}  {status}")
    lines.append(f"\nOverall: {'PASS' if passed else 'FAIL'}")
    return "\n".join(lines)


def _render_report(report_data: dict) -> str:
    """Render evals/results/report.md from the full evaluation dictionary."""
    counts = report_data["counts"]
    examples = report_data["examples"]
    lines = [
        "# Asthma Flow Evaluation Report",
        "",
        f"- **Date:** {report_data['run_date']}",
        f"- **Model:** `{report_data['model']}`",
        f"- **Prompt version:** `{report_data['prompt_version']}`",
        f"- **Cases:** {counts['cases']} ({counts['hard_cases']} hard / {counts['normal_cases']} normal)",
        f"- **Overall:** **{'PASS' if report_data['passed'] else 'FAIL'}**",
        "",
        "## Metrics",
        "",
        *_format_metric_table_md(report_data["metrics"]),
    ]

    error_sections = [
        ("Invented Statements", "invented"),
        ("Missed Facts", "missed"),
        ("Wrong Speaker", "wrong_speaker"),
        ("Wrong Codes", "wrong_code"),
    ]
    for heading, key in error_sections:
        items = examples[key]
        lines.extend(["", f"## {heading} ({len(items)})", ""])
        if not items:
            lines.append("- None")
        else:
            for item in items:
                stmt_part = f" ({item['statement_id']})" if item.get("statement_id") else ""
                lines.append(f"- **{item['visit_id']}**{stmt_part}: {item['text']}")

    lines.extend([
        "",
        "## Per-Case Results",
        "",
        "| Visit | Difficulty | Statements | Invented | Missed | Wrong Speaker | Code Wrong | Workflow |",
        "|---|---|---|---|---|---|---|---|",
    ])
    for c in report_data["cases"]:
        n = c["note"]
        w = c["workflow"]
        lines.append(
            f"| {c['visit_id']} | {c['difficulty']} | {n['statements']} | {n['invented']} | "
            f"{n['missed']} | {n['wrong_speaker']} | {n['code_wrong']} | {w['met']}/{w['expectations']} |"
        )

    ts = report_data["trace_summary"]
    lines.extend([
        "",
        "## Per-Agent Trace",
        "",
        "| Step | Agent | PASS | FAIL | SKIPPED | Origin |",
        "|---|---|---|---|---|---|",
    ])
    for row in ts["per_agent"]:
        lines.append(
            f"| {row['step']} | {row['agent']} | {row['pass']} | {row['fail']} | "
            f"{row['skipped']} | {row['origin']} |"
        )

    kind_parts = ", ".join(f"{k}={v}" for k, v in ts["llm_by_kind"].items())
    lines.extend([
        "",
        f"**LLM:** model errors {ts['llm_errors']}, caught by the verifier {ts['llm_caught']}, "
        f"let through {ts['llm_let_through']} ({kind_parts})",
        "",
        f"### Failure Chains ({len(ts['failure_chains'])})",
        "",
    ])
    if not ts["failure_chains"]:
        lines.append("- None")
    else:
        for chain_line in ts["failure_chains"]:
            lines.append(f"- {chain_line}")

    wf_mismatches = [
        (c["visit_id"], msg)
        for c in report_data["cases"]
        for msg in c["workflow"]["mismatches"]
    ]
    lines.extend(["", f"## Workflow Mismatches ({len(wf_mismatches)})", ""])
    if not wf_mismatches:
        lines.append("- None")
    else:
        for vid, msg in wf_mismatches:
            lines.append(f"- **{vid}**: {msg}")

    case_errors = report_data["case_errors"]
    lines.extend(["", f"## Case Errors ({len(case_errors)})", ""])
    if not case_errors:
        lines.append("- None")
    else:
        for err in case_errors:
            lines.append(f"- **{err['visit_id']}**: {err['error']}")

    return "\n".join(lines) + "\n"


def _summarize_traces(cases: list[dict], draft_errors_all: list[dict]) -> dict:
    """Aggregate per-agent step counts, LLM error counts by kind, and failure chains."""
    per_agent = []
    for step_name, agent_name, _ in _TRACE_STEPS:
        pass_n = fail_n = skip_n = origin_n = 0
        for c in cases:
            tr = c["trace"]
            if tr["origin"] == step_name:
                origin_n += 1
            step_row = next((s for s in tr["steps"] if s["step"] == step_name), None)
            if step_row is not None:
                if step_row["result"] == "PASS":
                    pass_n += 1
                elif step_row["result"] == "FAIL":
                    fail_n += 1
                elif step_row["result"] == "SKIPPED":
                    skip_n += 1
        per_agent.append({
            "step": step_name,
            "agent": agent_name,
            "pass": pass_n,
            "fail": fail_n,
            "skipped": skip_n,
            "origin": origin_n,
        })

    llm_errors = sum(c["trace"]["llm_errors"] for c in cases)
    llm_caught = sum(c["trace"]["llm_caught"] for c in cases)
    llm_by_kind = {
        kind: sum(1 for err in draft_errors_all if err["kind"] == kind)
        for kind in _LLM_ERROR_KINDS
    }

    failure_chains: list[str] = []
    for c in cases:
        tr = c["trace"]
        if tr["chain"]:
            chain_str = " → ".join(tr["chain"])
            step_probs = [
                "; ".join(s["problems"])
                for s in tr["steps"]
                if s["result"] == "FAIL" and s["problems"]
            ]
            prob_str = " | ".join(step_probs)
            failure_chains.append(f"{c['visit_id']}: {chain_str} | {prob_str}" if prob_str else f"{c['visit_id']}: {chain_str}")

    return {
        "per_agent": per_agent,
        "llm_errors": llm_errors,
        "llm_caught": llm_caught,
        "llm_let_through": llm_errors - llm_caught,
        "llm_by_kind": llm_by_kind,
        "failure_chains": failure_chains,
    }


def run_evals(refresh_llm: bool = False) -> int:
    """Run all data/visits/*.json, aggregate, check thresholds and safety gates, write
    evals/results/latest.json and evals/results/report.md, print a summary.
    Return 0 if every limit is met, else 1."""
    thresholds = yaml.safe_load((config.EVALS / "thresholds.yaml").read_text(encoding="utf-8"))
    llm = GeminiClient(refresh=refresh_llm)

    cases: list[dict] = []
    case_errors: list[dict] = []
    draft_errors_all: list[dict] = []
    for visit_path in sorted(config.VISITS.glob("*.json")):
        visit_id = visit_path.stem.split("_")[0]
        try:
            visit = load_visit(visit_path)
            visit_id = visit["visit_id"]
            artifacts = run_visit(visit, llm, db_path=":memory:")
            note_score = score_note(visit, artifacts["note"], artifacts["packet"])
            wf_score = score_workflow(visit, artifacts)
            safety = _run_safety_probes(artifacts)
            trace_score = score_trace(visit, artifacts)
            llm_calls = (artifacts.get("trace") or {}).get("llm_calls") or []
            if llm_calls:
                draft = NoteDraft.model_validate(llm_calls[-1]["response"])
                draft_errors_all.extend(_collect_draft_errors(visit, artifacts["note"], draft))
            cases.append({
                "visit_id": visit_id,
                "title": visit["title"],
                "difficulty": visit["difficulty"],
                "service_date": artifacts["packet"].service_date.isoformat(),
                "note": note_score,
                "workflow": wf_score,
                "safety": safety,
                "trace": trace_score,
            })
        except Exception as exc:
            case_errors.append({
                "visit_id": visit_id,
                "path": str(visit_path),
                "error": f"{type(exc).__name__}: {exc}",
            })

    agg = _aggregate_and_check(cases, case_errors, thresholds)
    trace_summary = _summarize_traces(cases, draft_errors_all)
    run_date = max((c["service_date"] for c in cases), default=str(thresholds.get("written", "unknown")))
    report_data = {
        "run_date": run_date,
        "model": llm.model,
        "prompt_version": NOTE_PROMPT_VERSION,
        "cases": cases,
        "case_errors": case_errors,
        "trace_summary": trace_summary,
        **agg,
    }

    results_dir = config.EVALS / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / "latest.json").write_text(json.dumps(report_data, indent=2), encoding="utf-8")
    (results_dir / "report.md").write_text(_render_report(report_data), encoding="utf-8")

    print()
    print(_format_metric_table_text(agg["metrics"], agg["passed"]))
    return 0 if agg["passed"] else 1
