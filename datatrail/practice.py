"""Agents that DataTrail answers for itself, so that the whole path works without a paid model.

`forest` and `tree`, or for text `words` and `bayes`, are free test agents that learned from rows outside the test. `answers-…` repeats answers that a
person brought in a file, for a model that ran somewhere else. AgentOps calls both like any other HTTP agent.
"""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from . import evalset
from .blame import normal
from .db import Trail, new_id
from .errors import TrailError, not_found
from .table import Table

if TYPE_CHECKING:
    from .agent import Answer
    from .pipeline import Pipeline

FREE = {"forest": "random forest", "tree": "small decision tree"}
FREE_TEXT = {"words": "word model", "bayes": "naive Bayes"}
ANSWER_NAMES = ("answer", "prediction", "predicted", "output", "response", "y_pred", "pred")


class Practice:
    def __init__(self, line: Pipeline) -> None:
        self.line, self.lock = line, Lock()
        self.ready: OrderedDict[tuple[str, ...], Answer] = OrderedDict()
        self.folder = line.store.folder / "answers"

    def endpoint(self, trail_id: str, kind: str) -> str:
        return f"{self.line.settings.public_url.rstrip('/')}/practice/{trail_id}/{kind}"

    def connect_free(self, trail: Trail) -> list[str]:
        """Add the free test agents for this dataset to AgentOps. Doing it twice changes nothing."""
        from .agent import is_text

        kinds = FREE_TEXT if is_text(self.line.table(trail.versions[0]), self.line.plan(trail)) else FREE
        for kind in kinds:  # learn first, so that a problem shows before anything is added
            self._learned(trail, kind)
        about = "A free test agent of DataTrail. It learned from rows of this dataset that are not in the test."
        return [self._connect(trail, words, kind, about) for kind, words in kinds.items()]

    def _connect(self, trail: Trail, name: str, kind: str, about: str) -> str:
        """The name says which dataset an agent is for. Two datasets with one title must not share an agent."""
        with self.line.store.session() as session:
            others = session.scalar(select(func.count()).where(Trail.title == trail.title, Trail.id != trail.id))
        title = f"{trail.title[:60]} {trail.id[:4]}" if others else trail.title[:60]
        made = str(self.line.apps.agentops.connect(f"{title}, {name}", self.endpoint(trail.id, kind), about)["id"])
        with self.lock:
            self.folder.mkdir(exist_ok=True)
            self._register().write_text(json.dumps(self.made_for() | {made: trail.id}))
        return made

    def _register(self) -> Path:
        return self.folder / "agents.json"

    def made_for(self) -> dict[str, str]:
        """Agent in AgentOps -> dataset here, for the agents that only know one dataset."""
        file = self._register()
        found: dict[str, str] = json.loads(file.read_text()) if file.exists() else {}
        return found

    def connect_answers(self, trail: Trail, name: str, table: Table) -> dict[str, Any]:
        """Answers from a file become an agent that repeats them. A row that is missing in the file counts as failed."""
        plan, data = self.line.plan(trail), self.line.table(trail.versions[0])
        lower = {c.strip().casefold(): c for c in table.columns}
        column = next((lower[n] for n in ANSWER_NAMES if n in lower), None)
        if column is None:
            raise TrailError("The file needs a column 'answer' with what your agent said.")
        if "row" in lower:
            rows = table.column(lower["row"])
        elif plan.key and all(k in table.columns for k in plan.key):
            from .pipeline import _plain

            place = {
                tuple(_plain(v) for v in values): str(i)
                for i, values in enumerate(zip(*(data.column(k) for k in plan.key), strict=True), 1)
            }
            keys = zip(*(table.column(k) for k in plan.key), strict=True)
            rows = [place.get(tuple(_plain(v) for v in values), "") for values in keys]
        else:
            raise TrailError("The file needs a column 'row' with the row number, as in the downloaded questions.")
        answers = {
            int(row): answer
            for row, answer in zip(rows, table.column(column), strict=True)
            if answer.strip() and re.fullmatch(r"\d{1,9}", row.strip()) and 1 <= int(row) <= len(data.rows)
        }
        tested = evalset.choose_rows(data, plan)
        there = sum(r in answers for r in tested)
        if not there:
            raise TrailError("None of the tested rows has an answer in this file.")
        kind = f"answers-{new_id()}"
        self.folder.mkdir(exist_ok=True)
        (self.folder / f"{trail.id}.{kind}.json").write_text(json.dumps(answers, ensure_ascii=False))
        agent = self._connect(
            trail, name.strip()[:40] or "my answers", kind, "Repeats answers that were uploaded to DataTrail."
        )
        return {"id": agent, "answered": there, "questions": len(tested)}

    def forget(self, trail_id: str) -> None:
        for file in self.folder.glob(f"{trail_id}.*.json"):
            file.unlink(missing_ok=True)
        with self.lock:
            for key in [k for k in self.ready if k[0] == trail_id]:
                del self.ready[key]

    def answer(self, trail_id: str, kind: str, question: str) -> str:
        with self.line.store.session() as session:
            trail = session.get(Trail, trail_id)
            if trail is None or not trail.plan:
                raise not_found("This agent")
            replying = self._learned(trail, kind) if kind in FREE | FREE_TEXT else self._repeating(trail, kind)
            return replying({"": question})

    def _keep(self, key: tuple[str, ...], make: Any) -> Answer:
        with self.lock:  # two questions at once must not train the same model twice
            if key not in self.ready:
                self.ready[key] = make()
                while len(self.ready) > 12:
                    self.ready.popitem(last=False)
            self.ready.move_to_end(key)
            return self.ready[key]

    def _learned(self, trail: Trail, kind: str) -> Answer:
        plan, first = self.line.plan(trail), trail.versions[0]

        def make() -> Answer:
            try:
                from .agent import learned, read_question

                model = learned(self.line.table(first), plan, kind)
            except ImportError as error:
                raise TrailError("The free test agents need scikit-learn. Run `uv sync --all-extras`.") from error
            except ValueError as error:
                raise TrailError(str(error)) from error
            return lambda asked: model(read_question(asked[""], plan.inputs))

        return self._keep((trail.id, kind, json.dumps(trail.plan, sort_keys=True)), make)

    def _repeating(self, trail: Trail, kind: str) -> Answer:
        file = self.folder / f"{trail.id}.{kind}.json"
        if not re.fullmatch(r"answers-[0-9a-f]{16}", kind) or not file.exists():
            raise not_found("This agent")
        versions = [v for v in trail.versions if v.origin != "damaged"]

        def make() -> Answer:
            from .pipeline import match_rows

            answers = {int(k): v for k, v in json.loads(file.read_text()).items()}
            plan, first = self.line.plan(trail), self.line.table(versions[0])
            choices = next((v.pins[0].answers for v in versions if v.pins), None) or evalset.answers(first, plan.label)
            said: dict[str, str] = {}
            for version in versions:
                table = self.line.table(version)
                if any(c not in table.columns for c in [plan.label, *plan.inputs]):
                    continue
                places = match_rows(first, table, plan) if version is not versions[0] else None
                rows = {places.get(r, 0) if places is not None else r: a for r, a in answers.items()}
                rows.pop(0, None)
                usable = [r for r in rows if table.column(plan.label)[r - 1].strip()] if places else list(rows)
                for case in evalset.build_cases(table, plan, usable, choices):
                    said.setdefault(normal(case["input"]), rows[evalset.row_of(case["key"])])

            def reply(asked: dict[str, str]) -> str:
                found = said.get(normal(asked[""]))
                if found is None:
                    raise not_found("An answer to this question")
                return found

            return reply

        return self._keep((trail.id, kind, str(len(versions))), make)
