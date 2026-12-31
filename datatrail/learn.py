"""Finds more rows like the ones that a person corrected.

The label check of DataSentinel sees labels that are wrong here and there. It cannot see a mistake that runs through the
data, because that looks like the truth to anything that learns from it. A person sees it at once, and after a few
corrected rows it can be learned: which rows are called something else than they should be, and what they should be
called. Two forests learn from the reviewed rows, one whether the label is wrong and one what the right label is. How
often they are right is measured on reviewed rows that they have not seen, and below a level they say nothing.
See docs/ACCURACY.md for how well that works, also when the errors follow no pattern at all.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from threading import Lock
from typing import TYPE_CHECKING, Any

from .blame import normal
from .evalset import Plan
from .table import Table

if TYPE_CHECKING:
    from .db import Review

#: Fewer reviewed rows than this say nothing, nor do fewer wrong or right ones among them.
MIN_REVIEWED, MIN_EACH = 20, 4
#: Measured on reviewed rows: so many of the named ones have to be really wrong, as a number and as a share.
MIN_HITS, MIN_PRECISION = 4, 0.6
#: Suggestions may be accepted all at once from this chance on, but only so many for each wrong label that a person has
#: confirmed. A few answers make the forests surer than they should be.
SURE, FOR_EACH_HIT = 0.9, 4
#: Accepted all at once. Nobody has looked at these rows one by one, so nothing is learned or estimated from them.
IN_BULK = "accepted in bulk"
TREES, FOLDS, MAX_ROWS = 100, 4, 200_000


@dataclass
class Learned:
    """What was learned from the reviews of one version. ``rows`` is empty unless ``state`` is "ready"."""

    state: str  # ready | early | unclear | missing
    reviewed: int = 0
    wrong: int = 0
    #: On reviewed rows that the forests had not seen: how many they named, and how many of those were wrong.
    named: int = 0
    hits: int = 0
    #: Rows that were accepted all at once before.
    accepted: int = 0
    #: row -> (right label, chance that the label there is wrong)
    rows: dict[int, tuple[str, float]] = field(default_factory=dict)

    def sure(self) -> list[int]:
        """Rows whose suggestion may be accepted without a look, the surest first."""
        best = sorted((r for r, (_, p) in self.rows.items() if p >= SURE), key=lambda r: (-self.rows[r][1], r))
        return best[: max(0, FOR_EACH_HIT * self.hits - self.accepted)]

    def summary(self) -> dict[str, Any]:
        return {
            "state": self.state, "reviewed": self.reviewed, "wrong": self.wrong, "named": self.named, "hits": self.hits,
            "rows": len(self.rows), "sure": len(self.sure()), "needs": {"reviewed": MIN_REVIEWED, "each": MIN_EACH},
        }  # fmt: skip


class Learner:
    def __init__(self) -> None:
        self.lock = Lock()
        self.known: OrderedDict[tuple[Any, ...], Learned] = OrderedDict()

    def look(self, sha256: str, table: Table, plan: Plan, reviews: dict[int, Review]) -> Learned:
        """``reviews`` are by row number of this table. The same reviews are never learned twice."""
        seen = {r: v for r, v in reviews.items() if v.note != IN_BULK}
        wrong = sum(normal(v.label) != normal(v.right) for v in seen.values())
        if len(seen) < MIN_REVIEWED or min(wrong, len(seen) - wrong) < MIN_EACH:
            return Learned("early", len(seen), wrong)
        key = (sha256, plan.label, tuple(plan.key), tuple(sorted((r, v.label, v.right) for r, v in reviews.items())))
        with self.lock:
            if key not in self.known:
                try:
                    self.known[key] = _learn(table, plan, seen, set(reviews), wrong)
                    self.known[key].accepted = len(reviews) - len(seen)
                except ImportError:
                    self.known[key] = Learned("missing", len(seen), wrong)
                while len(self.known) > 8:
                    self.known.popitem(last=False)
            self.known.move_to_end(key)
            return self.known[key]


def _columns(table: Table, plan: Plan) -> Any:
    """Every column but the label and the key as numbers. Words get one number for each spelling, texts a few topics."""
    import numpy as np
    from sklearn.decomposition import TruncatedSVD
    from sklearn.feature_extraction.text import TfidfVectorizer

    made: list[Any] = []
    for name in table.columns:
        if name == plan.label or name in plan.key:
            continue
        values = table.column(name)
        there = [v for v in values if v.strip()]
        if not there:
            continue
        numbers = np.array([_number(v) for v in values])
        if np.isfinite(numbers).sum() >= 0.9 * len(there):
            made.append(np.nan_to_num(numbers, nan=-1e9, posinf=1e12, neginf=-1e12)[:, None])
        elif sum(len(v.split()) for v in there[:200]) >= 3 * len(there[:200]):
            try:
                words = TfidfVectorizer(sublinear_tf=True, min_df=2, max_features=20_000).fit_transform(values)
            except ValueError:  # no word occurs twice
                continue
            if words.shape[1] > 2:
                size = min(30, words.shape[1] - 1)
                made.append(TruncatedSVD(size, random_state=0).fit_transform(words))
        elif len(set(there)) <= max(20, len(there) // 2):  # names that hardly repeat say nothing
            order = {v: float(i) for i, v in enumerate(sorted(set(there)))}
            made.append(np.array([order.get(v, -1.0) for v in values])[:, None])
    return np.hstack(made) if made else np.zeros((len(table.rows), 0))


def _number(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return float("nan")


def _learn(table: Table, plan: Plan, seen: dict[int, Review], settled: set[int], wrong: int) -> Learned:
    import numpy as np
    from sklearn.ensemble import ExtraTreesClassifier
    from sklearn.model_selection import StratifiedKFold

    spelling: dict[str, str] = {}
    labels = table.column(plan.label)
    for text in [*labels, *(v.right for v in seen.values())]:
        if text.strip():
            spelling.setdefault(normal(text), text)
    code = {name: i for i, name in enumerate(sorted(spelling))}
    names = [spelling[n] for n in sorted(spelling)]
    others = _columns(table, plan)

    def with_label(rows: Any, given: Any) -> Any:
        shown = np.zeros((len(rows), min(len(code), 200)))
        inside = given < shown.shape[1]
        shown[np.flatnonzero(inside), given[inside]] = 1
        return np.hstack([others[rows], shown])

    order = sorted(seen)
    rows = np.array(order) - 1
    given = np.array([code.get(normal(seen[r].label), -1) for r in order])
    right = np.array([code[normal(seen[r].right)] for r in order])
    bad, known = given != right, with_label(rows, np.maximum(given, 0))

    def judge(learn: Any, ask: Any, asked: Any) -> tuple[Any, Any]:
        shared: dict[str, Any] = {"min_samples_leaf": 2, "random_state": 0, "n_jobs": -1}
        whether = ExtraTreesClassifier(TREES, class_weight="balanced", **shared).fit(known[learn], bad[learn])
        which = ExtraTreesClassifier(TREES, **shared).fit(known[learn], right[learn])
        votes = which.predict_proba(ask)
        place = {c: i for i, c in enumerate(which.classes_)}
        same = np.array([votes[i, place[g]] if g in place else 0.0 for i, g in enumerate(asked)])
        for i, g in enumerate(asked):  # the best label that is not the given one
            if g in place:
                votes[i, place[g]] = -1
        return (whether.predict_proba(ask)[:, 1] + 1 - same) / 2, which.classes_[votes.argmax(axis=1)]

    tested = np.zeros(len(rows))
    folds = min(FOLDS, int(bad.sum()), int((~bad).sum()))
    for learn, ask in StratifiedKFold(folds, shuffle=True, random_state=0).split(rows, bad):
        tested[ask] = judge(learn, known[ask], given[ask])[0]
    named = tested >= 0.5
    hits = int((named & bad).sum())
    found = Learned("unclear", len(seen), wrong, int(named.sum()), hits)
    if hits < MIN_HITS or hits < MIN_PRECISION * named.sum():
        return found
    rest = np.array([i for i, v in enumerate(labels[:MAX_ROWS]) if v.strip() and i + 1 not in settled], dtype=int)
    if len(rest):
        now = np.array([code[normal(labels[i])] for i in rest])
        chance, best = judge(np.arange(len(rows)), with_label(rest, now), now)
        for i, p, b in zip(rest, chance, best, strict=True):
            if p >= 0.5:
                found.rows[int(i) + 1] = (names[b], round(float(p), 3))
    found.state = "ready"
    return found
