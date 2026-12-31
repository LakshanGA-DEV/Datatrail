"""Look at the data itself, with or without agents: which rows to check, how many labels are wrong, what changed."""

from __future__ import annotations

import random
from collections import Counter
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .blame import normal, wilson
from .db import Review, Trail, Version
from .errors import TrailError, conflict
from .learn import IN_BULK

if TYPE_CHECKING:
    from .pipeline import Pipeline

Queue = Literal["suspects", "similar", "sample", "settled"]
#: Rows of the random sample that estimates how many labels are wrong.
SAMPLE = 100


def sample_rows(labels: list[str], size: int = SAMPLE, number: int = 1) -> list[int]:
    """The same random rows every time. A longer sample begins with the shorter one. Each version draws its own,
    because the rows that somebody drew and put right say nothing about the rows that nobody looked at."""
    usable = [i for i, v in enumerate(labels, 1) if v.strip()]
    order = random.Random(20_26 + number).sample(usable, len(usable))  # noqa: S311  (sampling, not security)
    return order[:size]


def queue(
    line: Pipeline, session: Session, trail: Trail, version: Version, kind: Queue,
    skip: int, limit: int, unsettled: bool = False,
) -> Any:  # fmt: skip
    """Rows for a person to look at, the most doubtful first. With ``unsettled`` it goes on to the next row that nobody
    has decided, and starts again from the first one after the last."""
    plan, table = line.plan(trail), line.table(version)
    if plan.label not in table.columns:
        raise TrailError(f"This version has no column '{plan.label}'.")
    labels, known = table.column(plan.label), line.known(session, trail, version)
    judged = line.judged(session, trail, version, table)
    reviewed = {row: r.right for row, r in judged.items() if r.note != IN_BULK}
    learned = line.learner.look(version.sha256, table, plan, judged)
    if kind == "sample":
        rows = sample_rows(labels, number=version.number)
    elif kind == "settled":
        rows = sorted(judged)
    elif kind == "similar":
        rows = sorted(learned.rows, key=lambda r: (-learned.rows[r][1], r))
    else:
        doubt = {row: known.doubted.get(row, ("", 0.0))[1] for row in {*known.doubted, *known.broken}}
        # Two independent signs weigh more than one, and a broken rule more than a middling chance.
        weight = {row: chance + (0.6 if row in known.broken else 0) for row, chance in doubt.items()}
        rows = sorted((r for r in weight if labels[r - 1].strip()), key=lambda r: (-weight[r], r))
    done = set(reviewed) if kind == "sample" else set(known.settled)
    todo = [i for i, r in enumerate(rows) if r not in done]
    if unsettled and kind != "settled":
        skip = next((i for i in todo if i >= skip), todo[0] if todo else skip)
    skip = max(0, min(skip, len(rows) - 1))
    items = []
    for row in rows[skip : skip + limit]:
        suggested, chance = known.doubted.get(row, ("", 0.0))
        if learned.rows.get(row, ("", 0.0))[1] > chance:
            suggested, chance = learned.rows[row]
        settled = known.settled.get(row)
        items.append(
            {
                "row": row, "label": labels[row - 1], "suggested": suggested, "chance": chance,
                "rules": known.broken.get(row, []),
                "right": settled[0] if settled else None, "who": settled[1] if settled else None,
                "reviewed": row in judged, "like": row in learned.rows,
                "record": dict(zip(table.columns, table.rows[row - 1], strict=True)),
            }
        )  # fmt: skip
    return {
        "kind": kind, "total": len(rows), "skip": skip, "items": items, "open": len(todo) if kind != "settled" else 0,
        "estimate": estimate(labels, reviewed, version.number), "learned": learned.summary(),
    }  # fmt: skip


def accept(line: Pipeline, session: Session, trail: Trail, version: Version) -> int:
    """Settle every row that looks very much like corrected ones, with the label that fits. Marked as done at once."""
    if version.trail_id != trail.id:
        raise TrailError("This version belongs to another dataset.")
    table = line.table(version)
    learned = line.learner.look(version.sha256, table, line.plan(trail), line.judged(session, trail, version, table))
    labels = table.column(line.plan(trail).label)
    rows = {r: learned.rows[r][0] for r in learned.sure()}
    if not rows:
        raise conflict("No more suggestions can be accepted without a look. Go through some of them first.")
    session.add_all(
        Review(trail_id=trail.id, version_id=version.id, row=row, label=labels[row - 1], right=right, note=IN_BULK)
        for row, right in rows.items()
    )
    return len(rows)


def estimate(labels: list[str], reviewed: dict[int, str], number: int = 1) -> dict[str, Any]:
    """How many labels are wrong in the whole dataset. Only rows that were drawn at random can say that, in the order
    in which they were drawn and up to the first one that nobody has looked at."""
    done, wrong, drawn = 0, 0, sample_rows(labels, number=number)
    for row in drawn:
        if row not in reviewed:
            break
        done += 1
        wrong += normal(reviewed[row]) != normal(labels[row - 1])
    return {"reviewed": done, "wrong": wrong, "of": len(drawn), "range": wilson(wrong, done)}


def compare(line: Pipeline, trail: Trail, old: Version, new: Version, limit: int = 200) -> dict[str, Any]:
    """What is different between two versions, record by record."""
    from .pipeline import _measured, match_rows

    plan, before, after = line.plan(trail), line.table(old), line.table(new)
    places = match_rows(before, after, plan)
    shared = [c for c in before.columns if c in after.columns]
    changed: Counter[str] = Counter()
    moves: Counter[tuple[str, str]] = Counter()
    rows: list[dict[str, Any]] = []
    touched = 0
    for row, place in places.items():
        then, now = before.rows[row - 1], after.rows[place - 1]
        cells = {
            c: [a, b]
            for c in shared
            if (a := then[before.columns.index(c)]) != (b := now[after.columns.index(c)])
            and _measured(a) != _measured(b)
        }
        if not cells:
            continue
        touched += 1
        changed.update(cells.keys())
        if plan.label in cells:
            moves[cells[plan.label][0], cells[plan.label][1]] += 1
        if len(rows) < limit:
            rows.append({"row": place, "was": row, "cells": cells})
    return {
        "old": old.number, "new": new.number, "label": plan.label,
        "same": len(places) - touched, "changed": touched,
        "added": len(after.rows) - len(places), "removed": len(before.rows) - len(places),
        "columns": [{"name": c, "rows": n} for c, n in changed.most_common()],
        "gone": [c for c in before.columns if c not in after.columns],
        "fresh": [c for c in after.columns if c not in before.columns],
        "labels": [{"old": a, "new": b, "rows": n} for (a, b), n in moves.most_common(30)],
        "rows": rows,
    }  # fmt: skip


def reviews(session: Session, trail: Trail) -> list[Review]:
    return list(session.scalars(select(Review).where(Review.trail_id == trail.id).order_by(Review.id)))
