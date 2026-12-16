"""One visit end to end: Guardian -> Scribe -> approval -> RCM -> Guardian. Tasks T11, T12."""
from pathlib import Path

from .config import VISITS


def load_visit(path: Path) -> dict:
    """Read a visit JSON file and check it has the required keys (tasks/T12.md).
    Returns the dict. The "gold" block must never be passed to any agent."""
    raise NotImplementedError("T12")


def run_visit(visit: dict, llm, db_path: str = ":memory:", interactive: bool = False,
              out_dir: Path | None = None) -> dict:
    """Run the full workflow for one visit and return an artifacts dict (tasks/T11.md):
    {"gap_before", "checklist", "note", "packet", "approval", "claim_result", "outcome",
     "gap_after", "payer_claim_count"}. If out_dir is given, also write each artifact there."""
    raise NotImplementedError("T11")


def demo_visit_path() -> Path:
    """The visit used by `python -m asthma_flow demo`."""
    return VISITS / "v01_demo_37d59dbe.json"
