"""Paths, YAML configuration and .env loading. Complete: do not change (AGENTS.md)."""
import os
from functools import cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
SUBSET = ROOT / "data" / "synthea_subset"
VISITS = ROOT / "data" / "visits"
CACHE = ROOT / "llm_cache"
RUNS = ROOT / "runs"
EVALS = ROOT / "evals"


@cache
def cfg(name: str) -> dict:
    """Load config/<name>.yaml once, e.g. cfg("measure_aaf_e")."""
    return yaml.safe_load((CONFIG / f"{name}.yaml").read_text(encoding="utf-8"))


def load_env(path: Path = ROOT / ".env") -> None:
    """Copy KEY=VALUE lines from the env file into os.environ. Never prints values."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
