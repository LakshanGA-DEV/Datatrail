"""Agent, or data? Decides for each failed case, and only as far as the evidence goes.

proven     A person or a corrected version settled what the right label is. Then the answer is `data`, `agent` or
           `both`, and it does not depend on how the agent was built.
suspected  Something points at the row: it breaks a rule, or the label check doubts it. That is a reason to look, not a
           verdict, so it is counted apart. That several agents give the same other answer is mentioned but does not
           count: agents share blind spots, and on the Seattle weather data that hint was right in 18 of 102 cases,
           less often than no hint at all. See docs/ACCURACY.md.
open       Nothing speaks against the row and nobody has confirmed it. Calling that the agent's fault would be a
           guess, because silent label errors look exactly like this.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

Cause = Literal["data", "agent", "both", "data_suspected", "open"]
CAUSES: tuple[Cause, ...] = ("data", "agent", "both", "data_suspected", "open")
#: So many different agents have to agree before it is mentioned.
AGREEING = 3


def normal(value: Any) -> str:
    """Text exactly as the evaluator of AgentOps compares it, so that both always agree on what is equal."""
    text = (
        value
        if isinstance(value, str)
        else ""
        if value is None
        else json.dumps(value, sort_keys=True, ensure_ascii=False)
    )
    return re.sub(r"\s+", " ", text).strip().rstrip(".!").casefold()


def inside(answer: str, choices: set[str]) -> str:
    """The one label that an answer mentions among other words, such as "It will rain today". Empty when it mentions
    none or several, or when it is nothing but the label."""
    text = normal(answer)
    if not text or text in choices:
        return ""
    found = {c for c in choices if len(c) > 1 and re.search(rf"(?<!\w){re.escape(c)}(?!\w)", text)}
    # "heavy rain" also mentions "rain". Only the longest one is meant.
    found = {c for c in found if not any(c != o and c in o for o in found)}
    return found.pop() if len(found) == 1 else ""


@dataclass
class Known:
    """What is known about the labels of one version, by row number."""

    #: Labels settled by a corrected version or a person: row -> (right label, who says so).
    settled: dict[int, tuple[str, str]] = field(default_factory=dict)
    #: Rows that break a rule of the gate: row -> rule descriptions.
    broken: dict[int, list[str]] = field(default_factory=dict)
    #: Rows whose label the check doubts: row -> (suggested label, probability).
    doubted: dict[int, tuple[str, float]] = field(default_factory=dict)
    #: Rows that look like rows a person corrected: row -> (suggested label, probability).
    similar: dict[int, tuple[str, float]] = field(default_factory=dict)


@dataclass
class Finding:
    cause: Cause
    evidence: list[str]
    right_label: str | None = None


def explain(
    row: int, label: str, answer: Any, known: Known, others: Iterable[Any] = (), failed: bool = True
) -> Finding:
    """``others`` are the answers of different agents to the same case."""
    hints = []
    for text in known.broken.get(row, []):
        hints.append(f"The row breaks a rule: {text}")
    if row in known.doubted:
        suggested, chance = known.doubted[row]
        hints.append(f"The label check puts the chance of a wrong label at {chance:.0%} and suggests '{suggested}'.")
    if row in known.similar:
        suggested, chance = known.similar[row]
        hints.append(
            f"It looks like rows that a person corrected: {chance:.0%} chance of a wrong label, '{suggested}' fits."
        )
    notes = []
    votes = Counter(normal(o) for o in others if o not in (None, ""))
    if votes:
        top, count = votes.most_common(1)[0]
        if count >= AGREEING and count == votes.total() and top != normal(label):
            notes.append(f"All {count} agents answer '{top}', which alone does not say who is right.")

    if row in known.settled:
        right, who = known.settled[row]
        if normal(right) == normal(label):
            return Finding("agent", [f"The label '{label}' is right: {who}.", *hints], right)
        if failed and normal(answer) == normal(right):
            cause: Cause = "data"
            text = f"The label says '{label}', but '{right}' is right: {who}. The agent answered '{right}'."
        elif failed:
            cause = "both"
            text = f"The label says '{label}', but '{right}' is right: {who}. The agent gave neither."
        else:
            cause = "both"
            text = f"The agent matched the label '{label}', but '{right}' is right: {who}."
        return Finding(cause, [text, *hints], right)
    if hints:
        return Finding("data_suspected", [*hints, *notes])
    return Finding(
        "open", ["No rule and no check speaks against this row, and nobody has confirmed its label.", *notes]
    )


def wilson(passed: int, total: int) -> tuple[float, float] | None:
    """The 95% range for a share. Wide on few cases, which is the honest answer."""
    if not total:
        return None
    z = 1.959964
    p, d = passed / total, 1 + z * z / total
    centre = (p + z * z / (2 * total)) / d
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def headline(counts: Mapping[Cause, int]) -> str:
    """The answer in one sentence, never stronger than the evidence."""
    failed = sum(counts.get(c, 0) for c in CAUSES)
    if not failed:
        return "No case failed."
    data, agent, both = counts.get("data", 0), counts.get("agent", 0), counts.get("both", 0)
    unsettled = counts.get("data_suspected", 0) + counts.get("open", 0)
    if unsettled == failed:
        if counts.get("data_suspected"):
            return (
                f"Not settled yet. The data is suspected in {counts['data_suspected']} of {failed} failures. "
                "Review those rows first."
            )
        return f"Not settled yet. Nothing speaks against the data in {failed} failures, and nobody has confirmed it."
    settled = failed - unsettled
    if unsettled > settled:  # a small part must not sound like the whole answer
        both_too = f", {both} from both" if both else ""
        return (
            f"{unsettled} of {failed} failures are not settled yet. Of the {settled} others, {data} came from the data, "
            f"{agent} from the agent{both_too}."
        )
    parts = [f"{data} of {failed} failures came from the data", f"{agent} from the agent"]
    if both:
        parts.append(f"{both} from both")
    text = ", ".join(parts[:-1]) + f" and {parts[-1]}" if len(parts) > 1 else parts[0]
    return text + (f". {unsettled} are not settled yet." if unsettled else ".")
