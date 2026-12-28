"""Does the ranking depend on our exact weights?

    python -m evaluation.check_weights 3        # the number of a finished scan

Raises and lowers each file weight by a quarter, makes the weights add up to 1
again, and counts how many of the ten least healthy files stay in that list.
"""

import argparse
import copy
import os
from pathlib import Path

from gitpulse.api import DEFAULT_DATABASE
from gitpulse.database import Database
from gitpulse.health import SIGNALS, FileHealth, Settings, health_index, score_files

TOP = 10


def rank(files: list[dict], severities: list[str], high: set[int], values: dict) -> tuple[list[str], float]:
    settings = Settings(values)
    scores = [FileHealth(f["path"], *(f[s] for s in SIGNALS), has_high_finding=f["id"] in high)
              for f in files]
    score_files(scores, set(), settings)
    for score, f in zip(scores, files):
        score.used_by = f["used_by"]
    worst = sorted(scores, key=lambda s: (s.health, s.path))[:TOP]
    return [s.path for s in worst], health_index(scores, severities, settings).value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("scan", type=int)
    scan_id = parser.parse_args().scan
    database = Database(Path(os.environ.get("GITPULSE_DATABASE", DEFAULT_DATABASE)))
    scan = database.get_scan(scan_id)
    files = database.list_files(scan_id)
    if not files:
        raise SystemExit("That scan has no file scores.")
    findings = database.list_findings(scan_id)
    high = {f["file_id"] for f in findings if f["severity"] == "high" and f["file_id"]}
    libraries = [f["severity"] for f in findings if f["library"]]
    values = scan["health"]["settings"]
    normal, index = rank(files, libraries, high, values)
    print(f"{scan['name']}: Health Index {index:.1f} with the normal weights")
    for signal in SIGNALS:
        for factor in (0.75, 1.25):
            changed = copy.deepcopy(values)
            weights = changed["file_weights"]
            weights[signal] *= factor
            total = sum(weights.values())
            changed["file_weights"] = {s: w / total for s, w in weights.items()}
            top, other = rank(files, libraries, high, changed)
            print(f"  {signal:<12} x {factor}: {len(set(top) & set(normal))} of {len(normal)} "
                  f"stay in the list, index {other:.1f}")


if __name__ == "__main__":
    main()
