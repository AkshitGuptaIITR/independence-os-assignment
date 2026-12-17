"""Copy a small patient subset out of a full Synthea CSV export.

Keeps every patient who had an emergency encounter for asthma between
1 January and 1 December 2026 (the AAF-E event window for measurement year 2026).
Identifier columns the prototype never uses (SSN, driver's licence, passport,
income) are dropped, and payers.csv is not copied, because its real insurer
names should not be attached to mock payer rules (ASSUMPTIONS.md A1).

Usage:
    python scripts/extract_subset.py synthea/output/csv data/synthea_subset
"""
import csv
import sys
from pathlib import Path

EVENT_START, EVENT_END = "2026-01-01", "2026-12-01"
DROP_COLUMNS = {"SSN", "DRIVERS", "PASSPORT", "HEALTHCARE_EXPENSES", "HEALTHCARE_COVERAGE", "INCOME"}
PER_PATIENT = ["encounters", "conditions", "medications", "observations", "allergies",
               "procedures", "immunizations", "payer_transitions"]


def read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def write(path: Path, rows: list[dict], fields: list[str]) -> None:
    fields = [c for c in fields if c not in DROP_COLUMNS]
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def main(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    encounters = read(src / "encounters.csv")
    keep = {
        e["PATIENT"] for e in encounters
        if e["ENCOUNTERCLASS"] == "emergency"
        and "asthma" in e["DESCRIPTION"].lower()
        and EVENT_START <= e["START"][:10] <= EVENT_END
    }
    patients = [p for p in read(src / "patients.csv") if p["Id"] in keep]
    write(dst / "patients.csv", patients, list(patients[0].keys()))

    used_providers, used_orgs = set(), set()
    for name in PER_PATIENT:
        rows = read(src / f"{name}.csv")
        fields = list(rows[0].keys()) if rows else []
        rows = [r for r in rows if r["PATIENT"] in keep]
        if name == "encounters":
            used_providers = {r["PROVIDER"] for r in rows}
            used_orgs = {r["ORGANIZATION"] for r in rows}
        write(dst / f"{name}.csv", rows, fields)

    for name, ids in (("providers", used_providers), ("organizations", used_orgs)):
        rows = read(src / f"{name}.csv")
        write(dst / f"{name}.csv", [r for r in rows if r["Id"] in ids], list(rows[0].keys()))

    print(f"kept {len(patients)} patients -> {dst}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
