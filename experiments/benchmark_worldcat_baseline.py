"""Baseline: the production WorldCat rule, with the experiments' timing and counts.

Same retrieval and output columns as the app's WorldCat search, so its
numbers can be compared directly with the two experiments.

Run:  .venv/bin/python experiments/benchmark_worldcat_baseline.py BOOKS.xlsx
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import worldcat_experiment as ex  # noqa: E402

if __name__ == "__main__":
    ex.run(ex.BASELINE)
