"""Command line: `uv run python -m asthma_flow demo` and `uv run python -m asthma_flow eval`.

Task T01 (argparse wiring); the commands call pipeline.run_visit (T11) and evals.run_evals (T13).
"""


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run a command. Returns the process exit code.

    demo [--interactive] [--refresh-llm]  -> run the demo visit, write runs/demo/, print a summary
    eval [--refresh-llm]                  -> run evals.run_evals() and return its exit code
    """
    raise NotImplementedError("T01")


if __name__ == "__main__":
    raise SystemExit(main())
