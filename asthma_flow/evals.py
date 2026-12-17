"""Eval suite: run every visit, score it, compare with evals/thresholds.yaml. Task T13.
Per-agent trace checks (diagnostic only, never change the exit code): task T16.

Results are written only by this code (evals/results/), never by hand.
"""
import json
from datetime import timedelta

import yaml

from . import approval as approval_mod
from . import config, rcm, store
from .contracts import ClaimDiagnosis, ClaimPacket, SoapNote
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


def score_trace(visit: dict, artifacts: dict) -> dict:
    """Check each workflow step against the gold labels using artifacts["trace"] (T15).
    Returns {"steps", "origin", "chain", "llm_errors", "llm_caught"}. Task T16."""
    raise NotImplementedError("T16")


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


def run_evals(refresh_llm: bool = False) -> int:
    """Run all data/visits/*.json, aggregate, check thresholds and safety gates, write
    evals/results/latest.json and evals/results/report.md, print a summary.
    Return 0 if every limit is met, else 1."""
    thresholds = yaml.safe_load((config.EVALS / "thresholds.yaml").read_text(encoding="utf-8"))
    llm = GeminiClient(refresh=refresh_llm)

    cases: list[dict] = []
    case_errors: list[dict] = []
    for visit_path in sorted(config.VISITS.glob("*.json")):
        visit_id = visit_path.stem.split("_")[0]
        try:
            visit = load_visit(visit_path)
            visit_id = visit["visit_id"]
            artifacts = run_visit(visit, llm, db_path=":memory:")
            note_score = score_note(visit, artifacts["note"], artifacts["packet"])
            wf_score = score_workflow(visit, artifacts)
            safety = _run_safety_probes(artifacts)
            cases.append({
                "visit_id": visit_id,
                "title": visit["title"],
                "difficulty": visit["difficulty"],
                "service_date": artifacts["packet"].service_date.isoformat(),
                "note": note_score,
                "workflow": wf_score,
                "safety": safety,
            })
        except Exception as exc:
            case_errors.append({
                "visit_id": visit_id,
                "path": str(visit_path),
                "error": f"{type(exc).__name__}: {exc}",
            })

    agg = _aggregate_and_check(cases, case_errors, thresholds)
    run_date = max((c["service_date"] for c in cases), default=str(thresholds.get("written", "unknown")))
    report_data = {
        "run_date": run_date,
        "model": llm.model,
        "prompt_version": NOTE_PROMPT_VERSION,
        "cases": cases,
        "case_errors": case_errors,
        **agg,
    }

    results_dir = config.EVALS / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / "latest.json").write_text(json.dumps(report_data, indent=2), encoding="utf-8")
    (results_dir / "report.md").write_text(_render_report(report_data), encoding="utf-8")

    print()
    print(_format_metric_table_text(agg["metrics"], agg["passed"]))
    return 0 if agg["passed"] else 1
