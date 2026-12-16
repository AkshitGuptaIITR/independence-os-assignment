"""Eval suite: run every visit, score it, compare with evals/thresholds.yaml. Task T13.

Results are written only by this code (evals/results/), never by hand.
"""
from .contracts import ClaimPacket, SoapNote


def score_note(visit: dict, note: SoapNote, packet: ClaimPacket) -> dict:
    """Per-case counts: statements, invented, gold_facts, missed, found_with_speaker,
    wrong_speaker, code_wrong (bool), unflagged_bad_sources, plus lists of examples."""
    raise NotImplementedError("T13")


def score_workflow(visit: dict, artifacts: dict) -> dict:
    """Compare gold["workflow"] with the artifacts: expectations, met, and the mismatches."""
    raise NotImplementedError("T13")


def run_evals(refresh_llm: bool = False) -> int:
    """Run all data/visits/*.json, aggregate, check thresholds and safety gates, write
    evals/results/latest.json and evals/results/report.md, print a summary.
    Return 0 if every limit is met, else 1."""
    raise NotImplementedError("T13")
