"""Command line: `uv run python -m asthma_flow demo` and `uv run python -m asthma_flow eval`.

Task T01 (argparse wiring); the commands call pipeline.run_visit (T11) and evals.run_evals (T13).
"""
import argparse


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

    eval_parser = subparsers.add_parser("eval", help="Run the evaluation suite.")
    eval_parser.add_argument(
        "--refresh-llm",
        action="store_true",
        help="Ignore cached LLM responses and call Gemini.",
    )
    return parser


def run_demo(interactive: bool, refresh_llm: bool) -> int:
    """Run the demo visit and print a summary."""
    raise NotImplementedError("T11")


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run a command. Returns the process exit code.

    demo [--interactive] [--refresh-llm]  -> run the demo visit, write runs/demo/, print a summary
    eval [--refresh-llm]                  -> run evals.run_evals() and return its exit code
    """
    from . import config

    config.load_env()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "demo":
        return run_demo(args.interactive, args.refresh_llm)
    if args.command == "eval":
        from .evals import run_evals

        return run_evals(refresh_llm=args.refresh_llm)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
