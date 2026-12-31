"""Measure how well DataTrail finds more rows like the ones that a person corrected.

    uv run python scripts/measure_learning.py --output docs/results/learning.json

Real errors: Seattle weather, where the publisher later corrected 391 of 1,461 labels. Made errors: 24 public tables that
were put aside before anything was tuned. In each, one label inside one region of a column is called something else
(a mistake with a pattern), or 5% of the labels are swapped (no pattern), or both. A "person" who knows the truth goes
through 30, 60 or 100 random rows. Nothing here needs the other applications.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from datatrail.db import Review
from datatrail.evalset import Plan
from datatrail.learn import Learner
from datatrail.table import Table, read_table

PMLB = "https://media.githubusercontent.com/media/EpistasisLab/pmlb/master/datasets/{0}/{0}.tsv.gz"
HELD = (
    "Hill_Valley_without_noise", "allhyper", "analcatdata_dmft", "balance_scale", "calendarDOW", "coil2000", "collins", "dis",
    "ecoli", "ionosphere", "mfeat_karhunen", "optdigits", "phoneme", "profb", "ring", "satimage", "schizo", "segmentation",
    "shuttle", "spectf", "vehicle", "vowel", "waveform_21", "yeast",
)  # fmt: skip
#: The copy that older packages ship, and the publisher's current file.
OLD = "https://raw.githubusercontent.com/altair-viz/vega_datasets/master/vega_datasets/_data/seattle-weather.csv"
CURRENT = "https://raw.githubusercontent.com/vega/vega-datasets/main/data/seattle-weather.csv"
REVIEWS = (30, 60, 100)
ROWS = 1500


def fetch(url: str) -> bytes:
    return httpx.get(url, timeout=120, follow_redirects=True).raise_for_status().content


def one(table: Table, label: str, truth: list[str], reviewed: int, seed: int) -> dict[str, Any]:
    """Review some random rows, learn from them, and look at what is named among the others."""
    given = table.column(label)
    wrong = np.array([a != b for a, b in zip(given, truth, strict=True)])
    rows = np.random.default_rng(seed).permutation(len(given))[:reviewed]
    reviews = {int(r) + 1: Review(row=int(r) + 1, label=given[r], right=truth[r], note="") for r in rows}
    plan = Plan(label=label, inputs=[c for c in table.columns if c != label], key=[])
    found = Learner().look("x", table, plan, reviews)
    rest = wrong.copy()
    rest[rows] = False
    named = sorted(found.rows, key=lambda r: -found.rows[r][1])
    sure = found.sure()
    return {
        "state": found.state, "wrong": int(rest.sum()), "rate": round(float(rest.sum() / (len(given) - reviewed)), 4),
        "named": len(named), "hits": int(sum(wrong[r - 1] for r in named)),
        "first_50": [int(sum(wrong[r - 1] for r in named[:50])), len(named[:50])],
        "suggestion_right": int(sum(wrong[r - 1] and found.rows[r][0] == truth[r - 1] for r in named)),
        "sure": len(sure), "sure_right": int(sum(found.rows[r][0] == truth[r - 1] for r in sure)),
    }  # fmt: skip


def damage(values: np.ndarray, labels: list[str], kind: str, seed: int) -> list[str] | None:
    """``pattern``: 90% of one label in the upper part of one column gets another name. ``chance``: 5% swapped."""
    rng, out = np.random.default_rng(seed), np.array(labels, dtype=object)
    names = sorted(set(labels))
    if kind in {"pattern", "both"}:
        for _ in range(200):
            old = rng.choice([n for n in names if labels.count(n) >= 30] or names)
            new = rng.choice([n for n in names if n != old])
            place = np.flatnonzero(np.array(labels, dtype=object) == old)
            column = values[place, rng.integers(values.shape[1])]
            region = place[column > np.quantile(column, rng.uniform(0.3, 0.7))]
            if 0.04 * len(labels) < len(region) < 0.35 * len(labels):
                break
        else:
            return None
        out[region[rng.random(len(region)) < 0.9]] = new
    if kind in {"chance", "both"}:
        queue = list(rng.permutation(len(out)))
        for _ in range(int(0.025 * len(out))):
            a = queue.pop()
            b = next((q for q in reversed(queue) if out[q] != out[a]), None)
            if b is None:
                break
            queue.remove(b)
            out[a], out[b] = out[b], out[a]
    return [str(v) for v in out]


def total(runs: list[dict[str, Any]]) -> dict[str, Any]:
    spoke = [r for r in runs if r["state"] == "ready"]

    def share(part: float, whole: float) -> float | None:
        return round(part / whole, 3) if whole else None

    def add(name: str) -> int:
        return sum(r[name] for r in spoke)

    return {
        "runs": len(runs), "spoke": len(spoke), "wrong_before": share(sum(r["rate"] for r in spoke), len(spoke)),
        "precision": share(add("hits"), add("named")), "recall": share(add("hits"), add("wrong")),
        "first_50": share(sum(r["first_50"][0] for r in spoke), sum(r["first_50"][1] for r in spoke)),
        "suggestion_right": share(add("suggestion_right"), add("hits")),
        "sure_rows": add("sure"), "sure_right": share(add("sure_right"), add("sure")),
    }  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    old, new = (read_table("w.csv", fetch(u), max_bytes=10**7, max_rows=10**6) for u in (OLD, CURRENT))
    truth = new.column("weather")
    result: dict[str, Any] = {"seattle": {}, "made": {}}
    for count in REVIEWS:
        result["seattle"][count] = total([one(old, "weather", truth, count, seed) for seed in range(20)])
        print("seattle", count, result["seattle"][count], flush=True)
    runs: dict[str, dict[int, list[Any]]] = {k: {n: [] for n in REVIEWS} for k in ("pattern", "both", "chance")}
    for number, name in enumerate(HELD):
        lines = list(csv.reader(io.StringIO(gzip.decompress(fetch(PMLB.format(name))).decode()), delimiter="\t"))
        rows = [r for r in lines[1:] if r]
        rows = [rows[i] for i in np.random.default_rng(0).permutation(len(rows))[:ROWS]]
        place = lines[0].index("target")
        labels = [r[place] for r in rows]
        values = np.array([[float(v or "nan") for i, v in enumerate(r) if i != place] for r in rows])
        for kind, counts in runs.items():
            given = damage(np.nan_to_num(values), labels, kind, 1000 + number)
            if given is None:
                continue
            table = Table(lines[0], [[*r[:place], g, *r[place + 1 :]] for r, g in zip(rows, given, strict=True)])
            for count, found in counts.items():
                found.append(one(table, "target", labels, count, number) | {"dataset": name})
        print(name, flush=True)
    result["made"] = {k: {n: total(r) for n, r in counts.items()} for k, counts in runs.items()}
    result["runs"] = runs
    print(json.dumps(result["made"], indent=1))
    if options.output:
        options.output.write_text(json.dumps(result, indent=1) + "\n")


if __name__ == "__main__":
    main()
