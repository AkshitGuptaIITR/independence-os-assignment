"""Command line: `uv run python -m asthma_flow demo` and `uv run python -m asthma_flow eval`.

Task T01 (argparse wiring); the commands call pipeline.run_visit (T11) and evals.run_evals (T13).
"""
import argparse
import shutil

from .config import RUNS
from .llm import GeminiClient
from .pipeline import demo_visit_path, load_visit, run_visit


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for demo and eval commands."""
    parser = argparse.ArgumentParser(
        prog="asthma_flow",
        description="Asthma follow-up prototype: Guardian, Scribe, and RCM.",
    )
    subparsers = parser.add_subparsers(dest="command")

    demo_parser = subparsers.add_parser("demo", help="Run the demo visit end to end.")
    demo_parser.add_argument(
        "--interactive",
        action="store_true",
        help="Prompt for clinician approval interactively.",
    )
    demo_parser.add_argument(
        "--refresh-llm",
        action="store_true",
        help="Ignore cached LLM responses and call Gemini.",
    )

    visit_parser = subparsers.add_parser(
        "visit", help="Manual test: run one visit file and check it against its gold labels."
    )
    visit_parser.add_argument(
        "path", nargs="?", default="data/manual/m01_manual_37d59dbe.json",
        help="Visit JSON, relative to the repo root (default: the manual test visit m01).",
    )
    visit_parser.add_argument(
        "--live",
        action="store_true",
        help="Ignore cached LLM responses and call Gemini.",
    )

    eval_parser = subparsers.add_parser("eval", help="Run the evaluation suite.")
    eval_parser.add_argument(
        "--refresh-llm",
        action="store_true",
        help="Ignore cached LLM responses and call Gemini.",
    )
    return parser


def print_summary(artifacts: dict) -> None:
    """Print the 6 short summary sections for a completed demo run."""
    gap_before = artifacts["gap_before"]
    checklist = artifacts["checklist"]
    note = artifacts["note"]
    packet = artifacts["packet"]
    approval = artifacts["approval"]
    claim_result = artifacts["claim_result"]
    gap_after = artifacts["gap_after"]

    supported = sum(1 for st in note.statements if st.status == "supported")
    conflicting = sum(1 for st in note.statements if st.status == "conflicting")
    not_supported = sum(1 for st in note.statements if st.status == "not_supported")
    dx_codes = [d.icd10 for d in packet.diagnoses] or ["none"]
    svc_lines = [
        f"{line.code}({','.join(line.modifiers)})" if line.modifiers else line.code
        for line in packet.service_lines
    ] or ["none"]
    issues = [f"{iss.rule_id}:{iss.severity}" for iss in packet.issues] or ["none"]

    if approval is None:
        approval_str = "none (not approved)"
    elif approval.simulated:
        approval_str = f"SIMULATED ({approval.approver_id}, hash={approval.content_hash[:12]}...)"
    else:
        approval_str = f"real ({approval.approver_id}, hash={approval.content_hash[:12]}...)"

    print(f"1. Gap before: {gap_before.status} / {gap_before.measure_state} (episode {gap_before.episode_date})")
    print(f"2. Checklist: {len(checklist.items)} items")
    print(
        f"3. Note ({note.status}): {len(note.statements)} statements "
        f"({supported} supported, {conflicting} conflicting, {not_supported} not_supported)"
    )
    print(
        f"4. Claim packet ({packet.status}): codes={', '.join(dx_codes)} | "
        f"lines={', '.join(svc_lines)} | issues={', '.join(issues)}"
    )
    print(f"5. Approval: {approval_str}")
    print(
        f"6. Claim result & gap after: claim={claim_result.claim_status} "
        f"(payer_claims={artifacts['payer_claim_count']}) | "
        f"gap={gap_after.status} / {gap_after.measure_state} "
        f"(numerator_met={gap_after.numerator_met}, claim_status={gap_after.claim_status})"
    )


def run_demo(interactive: bool, refresh_llm: bool) -> int:
    """Run the demo visit and print a summary."""
    out_dir = RUNS / "demo"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    db_path = out_dir / "demo.sqlite"
    llm = GeminiClient(refresh=refresh_llm)
    artifacts = run_visit(load_visit(demo_visit_path()), llm, db_path, interactive, out_dir)
    print_summary(artifacts)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run a command. Returns the process exit code.

    demo [--interactive] [--refresh-llm]  -> run the demo visit, write runs/demo/, print a summary
    visit [path] [--live]                 -> manual test of one visit file against its gold labels
    eval [--refresh-llm]                  -> run evals.run_evals() and return its exit code
    """
    from . import config

    config.load_env()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "demo":
        return run_demo(args.interactive, args.refresh_llm)
    if args.command == "visit":
        from .manual import run_manual

        return run_manual(args.path, args.live, print_summary)
    if args.command == "eval":
        from .evals import run_evals

        return run_evals(refresh_llm=args.refresh_llm)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
