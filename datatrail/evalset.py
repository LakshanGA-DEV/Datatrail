"""Turns a checked table into test cases. The bridge between the gate and the agent.

An agent does not consume a dataset, it answers questions. Each chosen row becomes one question whose expected
answer is the row's label, and the key of the case is the row number, so a failure leads straight back to the row.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from .errors import TrailError
from .table import Table

MAX_CASES = 5_000
#: Up to this many different answers are listed in the question.
LISTED = 60


@dataclass
class Plan:
    """How rows become questions. The same plan on the same version always gives the same cases."""

    label: str
    inputs: list[str]
    key: list[str] = field(default_factory=list)
    cases: int = 200
    seed: int = 0
    instruction: str = ""

    def check(self, table: Table) -> None:
        for name in [self.label, *self.inputs, *self.key]:
            if name not in table.columns:
                raise TrailError(f"There is no column '{name}'.")
        if not self.inputs:
            raise TrailError("Choose at least one column that the agent may see.")
        if self.label in self.inputs:
            raise TrailError("The expected answer cannot be part of the question.")
        if not 1 <= self.cases <= MAX_CASES:
            raise TrailError(f"Choose between 1 and {MAX_CASES:,} cases.")


def guess_key(table: Table, skip: str) -> list[str]:
    """A column whose values are never missing and never repeat. None is better than a wrong one."""
    for name in table.columns:
        values = table.column(name)
        if name != skip and all(values) and len(set(values)) == len(values):
            try:  # A measurement can be unique by chance; it does not name a row.
                numbers = [float(v) for v in values]
            except ValueError:
                return [name]
            if all(n.is_integer() for n in numbers):
                return [name]
    return []


def guess_plan(table: Table, target: str | None) -> Plan:
    """A first proposal: the label that DataFindr found, or the last column that repeats a few values."""
    label = target if target in table.columns else None
    if label is None:
        few = [
            c for c in table.columns if 2 <= len({v for v in table.column(c) if v}) <= max(20, len(table.rows) // 20)
        ]
        label = few[-1] if few else table.columns[-1]
    key = guess_key(table, label)
    inputs = [c for c in table.columns if c != label and c not in key and any(table.column(c))]
    return Plan(label=label, inputs=inputs or [c for c in table.columns if c != label], key=key)


def labels(table: Table, column: str) -> Counter[str]:
    return Counter(v for v in table.column(column) if v.strip())


def question(plan: Plan, row: dict[str, str], answers: list[str]) -> str:
    lines = [plan.instruction.strip() or f"Give the {plan.label.replace('_', ' ')} for this record."]
    if len(answers) <= LISTED:
        lines.append(f"Answer with exactly one of these and nothing else: {', '.join(answers)}")
    else:
        lines.append("Answer with the value only.")
    lines.append("")
    lines += [f"{name}: {row[name] or '(missing)'}" for name in plan.inputs]
    return "\n".join(lines)


def choose_rows(table: Table, plan: Plan) -> list[int]:
    """Row numbers from 1. A plain random sample, so that rates on it say something about the whole table."""
    usable = [i for i, value in enumerate(table.column(plan.label), 1) if value.strip()]
    if not usable:
        raise TrailError(f"No row has a value in '{plan.label}'.")
    if len(usable) <= plan.cases:
        return usable
    return sorted(random.Random(plan.seed).sample(usable, plan.cases))  # noqa: S311  (sampling, not security)


def build_cases(
    table: Table, plan: Plan, rows: list[int] | None = None, answers: list[str] | None = None
) -> list[dict[str, Any]]:
    """``rows`` and ``answers`` are given to ask exactly the same questions about a corrected version."""
    plan.check(table)
    rows = rows if rows is not None else choose_rows(table, plan)
    known = answers or sorted(labels(table, plan.label))
    cases = []
    for number in rows:
        row = dict(zip(table.columns, table.rows[number - 1], strict=True))
        cases.append(
            {
                "key": f"r-{number}",
                "input": question(plan, row, known),
                "expected": row[plan.label],
                "category": plan.label[:80],
                "tags": [f"row:{number}"],
            }
        )
    return cases


def row_of(case_key: str) -> int:
    return int(case_key.removeprefix("r-"))
