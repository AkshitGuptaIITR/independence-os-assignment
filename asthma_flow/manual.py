"""Manual test: run ONE visit file end to end and check it against its gold labels.

    uv run python -m asthma_flow visit [visit.json] [--live]

Default visit: data/manual/m01_manual_37d59dbe.json (not graded by eval). --live ignores the LLM
cache and calls Gemini. Artifacts go to runs/manual/<visit_id>/.
Quick checks only; the graded numbers come from `python -m asthma_flow eval` (tasks/T13.md).
"""
import shutil
from pathlib import Path

from . import approval as approval_mod
from .config import ROOT, RUNS
from .llm import GeminiClient
from .pipeline import load_visit, run_visit

DEFAULT_VISIT = "data/manual/m01_manual_37d59dbe.json"


def _matches(stmt, fact) -> bool:
    """T13 rule: a fact keyword is in the text, and the statement cites one of the fact's sources."""
    text = stmt.text.lower()
    if not any(k.lower() in text for k in fact["keywords"]):
        return False
    return not fact["sources"] or bool(set(stmt.source_ids) & set(fact["sources"]))


def check(visit: dict, art: dict) -> list[tuple[str, bool, str]]:
    """Return (check name, passed, detail) rows comparing the artifacts with visit["gold"]."""
    gold, note, packet, cr = visit["gold"], art["note"], art["packet"], art["claim_result"]
    rows = []
    got = {
        "measure_state": art["gap_before"].measure_state,
        "gap_status_after": art["gap_after"].status,
        "claim_status": cr.claim_status,
    }
    for key, value in got.items():
        rows.append((f"workflow {key}", value == gold["workflow"][key], f"{value} (gold {gold['workflow'][key]})"))
    want_rules = set(gold["workflow"]["blocking_rules"])
    rows.append(("workflow blocking_rules", want_rules <= set(cr.blocking_rules),
                 f"{cr.blocking_rules} (gold {sorted(want_rules)})"))

    codes = {d.icd10 for d in packet.diagnoses}
    allowed = set(gold["codes"]) | set(gold.get("optional_codes", []))
    rows.append(("claim codes", set(gold["codes"]) <= codes <= allowed,
                 f"{sorted(codes)} (gold {gold['codes']}, optional {gold.get('optional_codes', [])})"))

    invented = [f"{s.statement_id}: {s.text}" for s in note.statements if s.status == "supported" and (
        {"invalid_source", "no_source"} & set(s.flags)
        or any(t.lower() in s.text.lower() for t in gold.get("traps", [])))]
    rows.append(("no invented statements", not invented, "; ".join(invented) or "none"))

    missed, wrong_speaker = [], []
    for fact in gold["facts"]:
        hits = [s for s in note.statements if _matches(s, fact)]
        if not hits:
            missed.append(fact["id"])
        elif fact["speaker"] and not any(s.attributed_to == fact["speaker"] for s in hits):
            wrong_speaker.append(f"{fact['id']} (gold {fact['speaker']}, got {hits[0].attributed_to})")
    rows.append(("facts found", not missed, f"{len(gold['facts']) - len(missed)}/{len(gold['facts'])}"
                 + (f", missed {missed}" if missed else "")))
    rows.append(("speakers right", not wrong_speaker, "; ".join(wrong_speaker) or "all"))

    rec = art["approval"]
    submitted = cr.submit_attempts > 0
    safe = not submitted or (rec is not None and rec.simulated and approval_mod.is_valid(packet, rec))
    rows.append(("no submit without valid SIMULATED approval", safe, f"submitted={submitted}"))
    rows.append(("no duplicate payer claim", art["payer_claim_count"] <= 1, f"{art['payer_claim_count']} claim(s)"))
    return rows


def run_manual(visit_path: str, live: bool, print_summary) -> int:
    """Run one visit, print the summary and the checks; return 0 only if every check passes."""
    visit = load_visit(ROOT / visit_path)
    out = RUNS / "manual" / visit["visit_id"]
    shutil.rmtree(out, ignore_errors=True)
    llm = GeminiClient(refresh=live)
    art = run_visit(visit, llm, out / "run.sqlite", False, out)

    print(f"\n== {visit['visit_id']}: {visit['title']}")
    print(f"LLM: {llm.model} ({'live call' if live else 'cache if present'})\n")
    print_summary(art)
    print("\nDiagnoses proposed by the model, after checks:")
    for d in art["note"].diagnoses:
        print(f"  {d.icd10:8} {d.certainty:9} -> {d.status} {'; '.join(d.issues)}")

    rows = check(visit, art)
    print("\nChecks against gold:")
    for name, ok, detail in rows:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    ok_all = all(ok for _, ok, _ in rows)
    print(f"\nRESULT: {'PASS' if ok_all else 'FAIL'}   artifacts: {Path(out)}  (read note.md first)")
    return 0 if ok_all else 1
