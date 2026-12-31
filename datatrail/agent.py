"""A small agent that costs nothing, to try the whole path without a paid model.

It speaks the contract of AgentOps for HTTP agents: it gets the question as text and returns an answer. It learned
from rows of the same dataset that are not in the test set, so it makes honest mistakes, and it also repeats
systematic errors of the labels it learned from. It is a stand-in for your own agent, not a good one.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .evalset import Plan, choose_rows
from .table import Table

Answer = Callable[[dict[str, str]], str]


def read_question(text: str, columns: list[str] | None = None) -> dict[str, str]:
    """The record inside a question, by column name. Values may have several lines, so the names have to be known."""
    if columns is None:
        columns = [line.partition(": ")[0] for line in text.split("\n\n", 1)[-1].splitlines() if ": " in line]
    found, place = {}, text.rfind("\n\n" + f"{columns[0]}: ") + 2 if columns else 0
    for name, following in zip(columns, [*columns[1:], None], strict=True):
        begin = place + len(name) + 2
        end = len(text) if following is None else text.find(f"\n{following}: ", begin)
        if end < 0:
            break
        value = text[begin:end]
        found[name] = "" if value == "(missing)" else value
        place = end + 1
    return found


def is_text(table: Table, plan: Plan) -> bool:
    """Whether the questions are sentences. Trees cannot learn from those, only models that count words."""
    places = [table.columns.index(c) for c in plan.inputs]
    return any(len(row[p].split()) > 6 for row in table.rows[:50] for p in places)


def learned(table: Table, plan: Plan, kind: str = "forest", limit: int = 5000) -> Answer:
    """Learns from rows outside the test set. `words` and `bayes` read text, `forest` and `tree` read columns."""
    import numpy as np
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.feature_extraction.text import CountVectorizer, TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.naive_bayes import MultinomialNB
    from sklearn.pipeline import make_pipeline
    from sklearn.tree import DecisionTreeClassifier

    tested = set(choose_rows(table, plan))
    label = table.column(plan.label)
    rows = [i for i, v in enumerate(label, 1) if v.strip() and i not in tested][:limit]
    if len({label[i - 1] for i in rows}) < 2:
        raise ValueError("Too few rows are left outside the test set to learn from.")
    places = [table.columns.index(c) for c in plan.inputs]
    known = [[table.rows[i - 1][p] for p in places] for i in rows]
    goal = [label[i - 1] for i in rows]

    if kind in ("words", "bayes") or is_text(table, plan):
        words = (
            make_pipeline(CountVectorizer(), MultinomialNB())
            if kind == "bayes"
            else make_pipeline(
                TfidfVectorizer(sublinear_tf=True, ngram_range=(1, 2)), LogisticRegression(C=5, max_iter=500)
            )
        )
        words.fit([" ".join(r) for r in known], goal)
        return lambda record: str(words.predict([" ".join(record.get(c, "") for c in plan.inputs)])[0])

    codes = [{v: float(n) for n, v in enumerate(sorted({r[c] for r in known}))} for c in range(len(places))]
    numeric = [all(_number(r[c]) is not None for r in known if r[c]) for c in range(len(places))]

    def vector(values: list[str]) -> list[float]:
        out = []
        for c, value in enumerate(values):
            number = _number(value) if numeric[c] else codes[c].get(value)
            out.append(-1e9 if number is None else number)
        return out

    model: Any = (
        DecisionTreeClassifier(max_depth=3, random_state=0)
        if kind == "tree"
        else RandomForestClassifier(200, min_samples_leaf=3, random_state=0)
    )
    model.fit(np.array([vector(r) for r in known]), goal)
    return lambda record: str(model.predict(np.array([vector([record.get(c, "") for c in plan.inputs])]))[0])


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def rule(expression: str) -> Answer:
    """Conditions such as `precipitation > 0 and temp_max < 5 => snow; precipitation > 0 => rain; else => sun`."""
    steps = []
    for part in filter(None, (p.strip() for p in expression.split(";"))):
        left, mark, answer = part.rpartition("=>")
        if not mark:
            raise ValueError(f"'{part}' needs the form condition => answer")
        tests = []
        if left.strip() != "else":
            for test in re.split(r"\s+and\s+", left.strip()):
                match = re.fullmatch(r"(.+?)\s*(<=|>=|==|<|>)\s*(-?[\d.]+)", test)
                if not match:
                    raise ValueError(f"'{test}' is not a comparison with a number")
                tests.append((match[1], match[2], float(match[3])))
        steps.append((tests, answer.strip()))
    compare: dict[str, Callable[[float, float], bool]] = {
        "<": lambda a, b: a < b, ">": lambda a, b: a > b, "<=": lambda a, b: a <= b, ">=": lambda a, b: a >= b,
        "==": lambda a, b: a == b,
    }  # fmt: skip

    def answer_for(record: dict[str, str]) -> str:
        for tests, answer in steps:
            numbers = [(_number(record.get(name, "")), op, limit) for name, op, limit in tests]
            if all(n is not None and compare[op](n, limit) for n, op, limit in numbers):
                return answer
        return "unknown"

    return answer_for


def serve(answers: dict[str, Answer], port: int = 8104, columns: list[str] | None = None) -> ThreadingHTTPServer:
    """Each agent has its own path, such as http://127.0.0.1:8104/forest."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None:
            return

        def do_POST(self) -> None:
            answer = answers.get(self.path.strip("/"))
            size = int(self.headers.get("content-length") or 0)
            if answer is None or not 0 < size < 1_000_000:
                self.send_error(404 if answer is None else 400)
                return
            try:
                question = str(json.loads(self.rfile.read(size))["input"])
            except (ValueError, KeyError, TypeError):
                self.send_error(400)
                return
            body = json.dumps({"output": answer(read_question(question, columns))}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
