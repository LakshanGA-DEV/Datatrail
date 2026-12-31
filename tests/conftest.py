"""Stand-ins for the three applications. They keep the contracts of the real ones; the live test uses the real ones."""

from __future__ import annotations

import copy
import hashlib
import json
import random
import re
import time
from collections import Counter
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from datatrail.apps import Apps
from datatrail.blame import normal
from datatrail.config import Settings
from datatrail.errors import AppUnavailable
from datatrail.main import create_app
from datatrail.table import read_table

FILE, CURRENT = "https://files.example/weather.csv", "https://files.example/current.csv"


def weather(rows: int = 400) -> str:
    """Days whose label follows from the numbers: rain above 0, snow when it is also cold, else sun."""
    rng, lines = random.Random(3), ["day,rain_mm,cold,sky"]
    for i in range(1, rows + 1):
        rain, cold = rng.choice([0, 0, 0, 2.5, 7]), rng.choice(["yes", "no"])
        lines.append(f"d{i},{rain},{cold},{'sun' if not rain else 'snow' if cold == 'yes' else 'rain'}")
    return "\n".join(lines) + "\n"


def spoil(text: str, rows: list[int], label: str) -> str:
    lines = text.splitlines()
    for row in rows:
        lines[row] = lines[row].rsplit(",", 1)[0] + "," + label
    return "\n".join(lines) + "\n"


class FakeFindr:
    name = "DataFindr"

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.claims: dict[str, str] = {}
        self.complete = True

    def healthy(self) -> bool:
        return True

    def search(self, title: str) -> dict[str, Any]:
        return {"id": "s1"}

    def search_state(self, search_id: str) -> dict[str, Any]:
        return {"status": "completed"}

    def results(self, search_id: str) -> list[dict[str, Any]]:
        dataset = self.dataset("a" * 32)["dataset"] | {"rows": 400, "feature_count": 4, "access": "direct"}
        parts = [
            {"label": "Relevance", "score": 0.9, "weight": 0.3},
            {"label": "Quality", "score": None, "weight": 0.2},
        ]
        evaluation = {"overall": 0.871, "dimensions": parts}
        return [{"rank": 1, "dataset": dataset, "evaluation": evaluation, "explanation": {"summary": "Fits."}}]

    def dataset(self, dataset_id: str) -> dict[str, Any]:
        return {
            "dataset": {
                "id": dataset_id, "provider": "library", "provider_label": "Library", "external_id": "vega/Weather",
                "name": "Weather", "url": "https://example.org", "license": {"name": "MIT"}, "notices": ["An old copy."],
            },
            "inspectable": [{"name": u.rsplit("/", 1)[-1], "url": u} for u in self.files],
        }  # fmt: skip

    def inspect(self, dataset_id: str, url: str | None) -> dict[str, Any]:
        url = url or next(iter(self.files))
        sha = self.claims.get(url) or hashlib.sha256(self.files[url]).hexdigest()
        return {"file_url": url, "sha256": sha, "file_complete": self.complete, "level": "full", "target_column": "sky"}


class FakeSentinel:
    """Evaluates the rules that DataTrail writes, on the bytes that it sends."""

    name = "DataSentinel"

    def __init__(self) -> None:
        self.tables: dict[str, Any] = {}
        self.contracts: dict[str, list[dict[str, Any]]] = {}
        self.rows: dict[tuple[str, str], list[int]] = {}
        self.links: list[tuple[str, ...]] = []
        self.doubts: list[dict[str, Any]] = []
        self.fail = ""
        self.names: set[str] = set()
        self.kept: set[str] = set()

    def healthy(self) -> bool:
        return True

    def upload(self, name: str, data: bytes, dataset_id: str | None, **form: str) -> dict[str, Any]:
        if dataset_id is None:
            if name in self.names:  # as the real one does
                raise AppUnavailable("DataSentinel", f"A dataset named '{name}' already exists.")
            self.names.add(name)
        self.kept = {form["text_columns"]} if form.get("text_columns") else set()
        version = f"sv{len(self.tables) + 1}"
        self.tables[version] = read_table("t.csv", data, max_bytes=10**9, max_rows=10**9)
        return {"dataset": {"id": dataset_id or "sd1"}, "version": {"id": version}}

    def save_contract(self, name: str, rules: list[dict[str, Any]], contract_id: str | None) -> str:
        self.contracts["c1"] = copy.deepcopy(rules)
        return "c1"

    def _breaks(self, rule: dict[str, Any], table: Any, before: Any) -> tuple[bool, list[int]]:
        kind = rule["type"]
        if (c := rule.get("column")) and c not in table.columns:
            return True, []
        if kind == "required_column":
            return False, []
        if kind == "row_count":
            return len(table.rows) < rule["min"], []
        if kind == "null_limit":
            words = set() if c in self.kept else {"NA", "None", "nan"}
            rows = [i for i, v in enumerate(table.column(c), 1) if not v or v in words]
        elif kind == "allowed_values":
            rows = [i for i, v in enumerate(table.column(c), 1) if v and v not in rule["values"]]
        elif kind == "primary_key":
            seen: Counter[Any] = Counter()
            rows = []
            for i, k in enumerate(zip(*(table.column(x) for x in rule["columns"]), strict=True), 1):
                seen[k] += 1
                rows += [i] if seen[k] > 1 else []
        elif kind == "matches_reference":
            if any(x not in table.columns for x in rule["columns"]):
                return True, []
            old = {tuple(r[before.columns.index(k)] for k in rule["key"]): r for r in before.rows}
            rows, met = [], set()
            for i, r in enumerate(table.rows, 1):
                key = tuple(r[table.columns.index(k)] for k in rule["key"])
                met.add(key)
                was = old.get(key)
                if was is None:
                    rows += [] if rule["allow_new_rows"] else [i]
                elif any(r[table.columns.index(x)] != was[before.columns.index(x)] for x in rule["columns"]):
                    rows.append(i)
            return bool(rows) or (not rule["allow_missing_rows"] and bool(set(old) - met)), rows
        elif "not in" in rule["expression"]:
            name = rule["expression"].split("`")[1]
            words = re.findall(r"'([^']*)'", rule["expression"].split("not in")[1])
            rows = [i for i, v in enumerate(table.column(name), 1) if v in words]
        else:  # the one expression that the tests use
            rows = [
                i
                for i, (rain, sky) in enumerate(zip(table.column("rain_mm"), table.column("sky"), strict=True), 1)
                if float(rain) > 0 and sky == "sun"
            ]
        return bool(rows), rows

    def analyse(self, version_id: str, contract_id: str, reference_id: str | None, label: str | None) -> dict[str, Any]:
        if self.fail:
            raise AppUnavailable(self.name, self.fail)
        table, before = self.tables[version_id], self.tables.get(reference_id or "")
        found: dict[str, list[dict[str, str]]] = {"blocking": [], "warnings": [], "passed": []}
        results = []
        for rule in self.contracts[contract_id]:
            bad, rows = self._breaks(rule, table, before)
            place = "passed" if not bad else "blocking" if rule["severity"] == "critical" else "warnings"
            found[place].append({"check": f"contract.{rule['id']}", "message": rule.get("description") or rule["id"]})
            self.rows[version_id, rule["id"]] = rows
            results.append(
                {
                    "rule_id": rule["id"], "status": "fail" if bad else "pass", "violations": len(rows),
                    "description": rule.get("description") or rule.get("expression") or rule["id"], "actual": f"{len(rows)} rows",
                }
            )  # fmt: skip
        verdict = "BLOCK" if found["blocking"] else "WARNING" if found["warnings"] else "PASS"
        labels = {"status": "checked", "suspects": len(self.doubts), "listed": self.doubts} if label else None
        return {
            "id": version_id, "decision": verdict, "quality_score": 97.5, "decision_hash": "b" * 64,
            "completed_at": "2026-12-30T17:00:00+00:00",
            "result": {"decision": found | {"summary": verdict}, "validation": {"results": results}, "labels": labels},
        }  # fmt: skip

    def rows_breaking(self, analysis_id: str, rule_id: str) -> list[int]:
        return self.rows[analysis_id, rule_id]

    def link(self, *args: str) -> None:
        self.links.append(args)


class FakeOps:
    name = "AgentOps"

    def __init__(self) -> None:
        self.pins: list[dict[str, Any]] = []
        self.started: list[Any] = []
        self.answers: dict[str, Any] = {"good": self.good, "wet": lambda r, t: "rain"}
        self.status = "completed"
        self.stopped: list[str] = []
        self.resumed: list[str] = []
        self.call: Any = None

    def connect(self, name: str, endpoint: str, description: str = "") -> dict[str, Any]:
        """An HTTP agent. The real one posts the question to its address as well."""

        def ask(question: str) -> Any:
            answer = self.call("/" + endpoint.split("/", 3)[3], json={"input": question})
            return answer.json()["output"] if answer.is_success else RuntimeError(f"HTTP {answer.status_code}")

        self.answers[name] = ask
        ask.whole = True  # type: ignore[attr-defined]
        return {"id": name, "name": name}

    def stop(self, benchmark_id: str) -> None:
        self.stopped.append(benchmark_id)
        self.status = "cancelled"

    def resume(self, benchmark_id: str) -> None:
        self.resumed.append(benchmark_id)
        self.status = "completed"

    @staticmethod
    def good(record: dict[str, str], trial: int) -> str:
        return "sun" if not float(record["rain_mm"]) else "Snow." if record["cold"] == "yes" else "rain"

    def healthy(self) -> bool:
        return True

    def agents(self) -> list[dict[str, Any]]:
        return [{"id": n, "name": n, "version": 1, "version_id": f"{n}-1", "kind": "http"} for n in self.answers]

    def pin(self, name: str, cases: list[dict[str, Any]], provenance: dict[str, Any], note: str) -> dict[str, Any]:
        assert provenance["verdict"] in {"PASS", "WARNING"}, "blocked data reached AgentOps"
        json.dumps(provenance)
        self.pins.append({"name": name, "cases": cases, "provenance": provenance})
        return {"dataset_id": "ad1", "version": {"id": str(len(self.pins) - 1), "content_hash": "c" * 64}}

    def start(self, name: str, version_id: str, agents: list[dict[str, Any]], trials: int, seed: int) -> str:
        self.started.append((int(version_id), agents, trials))
        return str(len(self.started) - 1)

    def state(self, benchmark_id: str) -> dict[str, Any]:
        error = "the server stopped" if self.status == "failed" else ""
        return {"status": self.status, "error": error, "done": 3, "total": 100}

    def wait(self, ask: Any, ready: Any, what: str) -> Any:
        for _ in range(1000):
            if ready(state := ask()):
                return state
            time.sleep(0.01)
        raise AssertionError("it never ended")

    def runs(self, benchmark_id: str) -> Any:
        from datatrail.agent import read_question

        pin, agents, trials = self.started[int(benchmark_id)]
        for trial in range(trials):
            for case in self.pins[pin]["cases"]:
                for a in agents:
                    reply = self.answers[a["id"]]
                    whole = getattr(reply, "whole", False)
                    output = reply(case["input"]) if whole else reply(read_question(case["input"]), trial)
                    error = str(output) if isinstance(output, Exception) else ""
                    output = None if error else output
                    yield {
                        "id": "r", "number": 1, "configuration": a["label"], "case_key": case["key"], "trial": trial,
                        "outcome": "pass" if normal(output) == normal(case["expected"]) else "fail",
                        "expected": case["expected"], "output": output, "error": error,
                    }  # fmt: skip


class Lab:
    """The whole application with stand-ins behind it."""

    def __init__(self, folder: Any) -> None:
        self.findr, self.sentinel, self.ops = FakeFindr(), FakeSentinel(), FakeOps()
        self.findr.files = {FILE: weather().encode()}
        self.web = httpx.MockTransport(lambda r: httpx.Response(200, content=self.findr.files[str(r.url)]))
        self.settings = Settings(_env_file=None, data_dir=folder, poll_s=0.01)  # type: ignore[call-arg]
        self.app = create_app(self.settings, Apps(self.findr, self.sentinel, self.ops), self.web)  # type: ignore[arg-type]
        self.http = TestClient(self.app, base_url="http://127.0.0.1:8100", headers={"X-DataTrail": "1"})
        # AgentOps does not send the header of the pages.
        self.ops.call = TestClient(self.app, base_url="http://127.0.0.1:8100").post

    def call(self, method: str, path: str, status: int | None = None, **kw: Any) -> Any:
        answer = self.http.request(method, "/api" + path, **kw)
        assert answer.status_code == status if status else answer.is_success, (
            f"{answer.status_code} {answer.text[:500]}"
        )
        return answer.json() if answer.content else None

    def done(self, trail_id: str) -> dict[str, Any]:
        for _ in range(1000):
            view = self.call("GET", f"/trails/{trail_id}")
            if not view["working"]:
                return view
            time.sleep(0.01)
        raise AssertionError("still running")

    def adopt(self) -> str:
        return str(self.call("POST", "/trails", 201, json={"datafindr_id": "a" * 32})["id"])

    def planned(self, rules: list[dict[str, Any]] | None = None, **changes: Any) -> dict[str, Any]:
        trail = self.adopt()
        plan = {
            "label": "sky",
            "inputs": ["rain_mm", "cold"],
            "key": ["day"],
            "cases": 100,
            "rules": rules or [],
        } | changes
        self.call("PUT", f"/trails/{trail}/plan", 202, json=plan)
        return self.done(trail)

    def run(self, view: dict[str, Any], *agents: str, version: int = -1, **more: Any) -> dict[str, Any]:
        """Start agents and return the trace of that run."""
        chosen = view["versions"][version]
        self.call("POST", f"/versions/{chosen['id']}/runs", 202, json={"agents": list(agents or ["good"]), **more})
        after = self.done(view["id"])
        assert not after["problem"], after["problem"]
        run = next(v for v in after["versions"] if v["id"] == chosen["id"])["runs"][-1]
        return dict(self.call("GET", f"/runs/{run['id']}/trace"))


@pytest.fixture
def lab(tmp_path: Any) -> Lab:
    return Lab(tmp_path)
