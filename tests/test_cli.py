"""CLI parser and entrypoint tests (T01)."""
from asthma_flow.__main__ import build_parser, main


def test_demo_interactive_flag() -> None:
    """Parsing demo with --interactive sets interactive to True."""
    args = build_parser().parse_args(["demo", "--interactive"])
    assert args.command == "demo"
    assert args.interactive is True
    assert args.refresh_llm is False


def test_eval_default_refresh_llm() -> None:
    """Parsing eval without flags sets refresh_llm to False."""
    args = build_parser().parse_args(["eval"])
    assert args.command == "eval"
    assert args.refresh_llm is False


def test_visit_defaults_to_manual_visit() -> None:
    """Parsing visit without arguments uses the manual test visit and the cache."""
    args = build_parser().parse_args(["visit"])
    assert args.command == "visit"
    assert args.path == "data/manual/m01_manual_37d59dbe.json"
    assert args.live is False


def test_main_no_subcommand_returns_two() -> None:
    """Calling main with no subcommand prints help and returns 2."""
    assert main([]) == 2
