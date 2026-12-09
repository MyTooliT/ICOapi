"""Measure the footprint of ICOapi for an edge device

Phase 0 of ``ICOtronic-Suite/docs/redesign/plans/REMOTE-TARGET.md``: run it
before and after a change that adds code or dependencies, and compare the
numbers. Run it on the device (for example the RevPi), the numbers of another
machine only compare with themselves.

    uv run python scripts/edge_baseline.py [--runs 5]

Prints one JSON object: the size of the installed packages, their number, the
time to import ``icoapi.api`` (median of the runs, in a fresh interpreter) and
the resident memory after the import.
"""

# -- Imports ------------------------------------------------------------------

import argparse
import json
import statistics
import subprocess
import sys
import sysconfig
import time
from importlib.metadata import distributions
from pathlib import Path

# -- Functions ----------------------------------------------------------------

IMPORT_AND_REPORT = """
import json, psutil
import icoapi.api
print(json.dumps(psutil.Process().memory_info().rss))
"""


def directory_size(path: Path) -> int:
    """Size of all files below ``path`` in bytes"""

    return sum(
        file.stat().st_size for file in path.rglob("*") if file.is_file()
    )


def measure_import(runs: int) -> tuple[float, int]:
    """Median import time in seconds and the memory after the import"""

    times = []
    rss = 0
    for _ in range(runs):
        start = time.perf_counter()
        result = subprocess.run(
            [sys.executable, "-c", IMPORT_AND_REPORT],
            capture_output=True,
            text=True,
            check=True,
        )
        times.append(time.perf_counter() - start)
        rss = int(result.stdout.strip().splitlines()[-1])
    return statistics.median(times), rss


def main() -> None:
    """Print the measurements"""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=5)
    runs = parser.parse_args().runs

    packages = Path(sysconfig.get_paths()["purelib"])
    seconds, rss = measure_import(runs)
    print(
        json.dumps(
            {
                "python": sys.version.split()[0],
                "installed_packages": len(list(distributions())),
                "site_packages_mib": round(
                    directory_size(packages) / 2**20, 1
                ),
                "import_seconds_median": round(seconds, 2),
                "rss_after_import_mib": round(rss / 2**20, 1),
                "runs": runs,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
