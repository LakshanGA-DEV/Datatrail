"""Turns a checked table into test cases. The bridge between the gate and the agent.

An agent does not consume a dataset, it answers questions. Each chosen row becomes one question whose expected
answer is the row's label, and the key of the case is the row number, so a failure leads straight back to the row.
"""

from __future__ import annotations

import random
import re
from collections import Counter
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

from .blame import normal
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
        if self.label in self.key:
            raise TrailError("The column with the right answer cannot name a row, because a correction changes it.")
        if not 1 <= self.cases <= MAX_CASES:
            raise TrailError(f"Choose between 1 and {MAX_CASES:,} cases.")


#: Names of columns that name rows: id, customer_id, "Order No", orderKey, uuid.
_NAMING = re.compile(r"(?i:(^|[^a-z])(ids?|key|no|nr|num|number|index|idx|uuid|guid|row))$|[a-z](Id|ID|Key|No|Nr)$")
_MOMENT = re.compile(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}([ T].*)?|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}([ T].*)?")


def guess_key(table: Table, skip: str) -> list[str]:
    """A column that names rows. Never missing and never repeated is not enough: a price or a headline can be
    unique by chance, and as a key it would be hidden from the agent. None is better than a wrong one."""
    for name in table.columns:
        values = table.column(name)
        if name == skip or not all(values) or len(set(values)) != len(values):
            continue
        if _NAMING.search(name.strip()) or all(_MOMENT.fullmatch(v.strip()) for v in values):
            return [name]
        try:
            numbers = [float(v) for v in values]
        except ValueError:
            if all(len(v) <= 64 and not re.search(r"\s", v.strip()) for v in values):
                return [name]  # codes such as d17 or 4f2a-88
            continue
        if all(b - a == 1 for a, b in pairwise(numbers)):
            return [name]  # it counts the rows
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


def answers(table: Table, column: str) -> list[str]:
    """The labels to choose from. "rain" and "Rain " are the same answer to the evaluator, so only one is listed."""
    found: dict[str, str] = {}
    for label, _ in sorted(labels(table, column).items(), key=lambda p: (-p[1], p[0])):
        found.setdefault(normal(label), label.strip())
    return sorted(found.values())


def question(plan: Plan, row: dict[str, str], choices: list[str]) -> str:
    lines = [plan.instruction.strip() or f"Give the {plan.label.replace('_', ' ')} for this record."]
    if len(choices) <= LISTED:
        lines.append(f"Answer with exactly one of these and nothing else: {', '.join(choices)}")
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
    table: Table, plan: Plan, rows: list[int] | None = None, choices: list[str] | None = None
) -> list[dict[str, Any]]:
    """``rows`` and ``choices`` are given to ask exactly the same questions about a corrected version."""
    plan.check(table)
    rows = rows if rows is not None else choose_rows(table, plan)
    known = choices or answers(table, plan.label)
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
