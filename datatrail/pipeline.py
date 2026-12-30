"""Find, check, evaluate, trace. Each step hands the same record to the next."""

from __future__ import annotations

import json
import random
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict
from datetime import datetime
from typing import Any, Literal

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import blame, evalset
from .apps import Apps, download
from .config import Settings
from .db import Case, Pin, Review, Run, Store, Trail, Version, new_id, now
from .errors import TrailError, conflict, not_found
from .evalset import Plan
from .table import Table, digest, read_table

Mode = Literal["first", "copy", "correction"]
Damage = Literal["swap_one", "swap", "blank", "repeat", "drop_column"]
DAMAGES: dict[Damage, str] = {
    "swap_one": "One label swapped for another that also occurs",
    "swap": "5% of the labels swapped for others that also occur",
    "blank": "5% of the labels removed",
    "repeat": "5% of the rows repeated",
    "drop_column": "The label column dropped",
}
USABLE = {"PASS", "WARNING"}
ROW = "datatrail_row"


# ---------------------------------------------------------------- small helpers


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9._/-]+", "-", text.lower()).strip("-")[:200] or "dataset"


def shown_as(trail: Trail) -> str:
    """The dataset's name in DataSentinel and AgentOps. Names are unique there, and a forgotten trail leaves its own
    behind, so the id of the trail is part of it."""
    return f"{trail.title[:60]} [{trail.dataset_id[:36]} {trail.id[:6]}]"


def get(session: Session, model: Any, object_id: str, what: str) -> Any:
    found = session.get(model, object_id)
    if found is None:
        raise not_found(what)
    return found


def _same_key(value: str) -> str:
    """2012/1/2 and 2012-01-02 name the same row, and so do 7 and 7.0."""
    value = value.strip()
    if match := re.fullmatch(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", value):
        return f"{match[1]}-{int(match[2]):02d}-{int(match[3]):02d}"
    try:
        return repr(float(value))
    except ValueError:
        return value


def match_rows(old: Table, new: Table, plan: Plan) -> dict[int, int]:
    """Row numbers of the same record in two versions. With a key, by the key. Without one, only rows at the same
    place whose visible values are unchanged, because anything else would be a guess."""
    if plan.key and all(k in old.columns and k in new.columns for k in plan.key):

        def keys(table: Table) -> dict[tuple[str, ...], int]:
            found: dict[tuple[str, ...], int] = {}
            for number, values in enumerate(zip(*(table.column(k) for k in plan.key), strict=True), 1):
                found.setdefault(tuple(_same_key(v) for v in values), number)
            return found

        after = keys(new)
        return {number: after[key] for key, number in keys(old).items() if key in after}
    shared = [c for c in plan.inputs if c in old.columns and c in new.columns]
    if len(old.rows) != len(new.rows) or not shared:
        return {}
    pairs = zip(
        zip(*(old.column(c) for c in shared), strict=True),
        zip(*(new.column(c) for c in shared), strict=True),
        strict=True,
    )
    return {
        i: i
        for i, (a, b) in enumerate(pairs, 1)
        if all(_same_key(x) == _same_key(y) for x, y in zip(a, b, strict=True))
    }


class Pipeline:
    def __init__(self, settings: Settings, store: Store, apps: Apps, *, web: httpx.BaseTransport | None = None) -> None:
        self.settings, self.store, self.apps, self.web = settings, store, apps, web

    # ---------------------------------------------------------------- versions

    def table(self, version: Version) -> Table:
        limit = self.settings.max_file_mb * 1_000_000
        return read_table("table.csv", self.store.get(version.sha256), max_bytes=limit * 4, max_rows=10**9)

    def _read(self, name: str, data: bytes) -> Table:
        return read_table(name, data, max_bytes=self.settings.max_file_mb * 1_000_000, max_rows=self.settings.max_rows)

    def _add_version(self, session: Session, trail: Trail, table: Table, origin: str, **values: Any) -> Version:
        data = table.to_csv()
        sha256 = digest(data)
        existing = session.scalar(select(Version).where(Version.trail_id == trail.id, Version.sha256 == sha256))
        if existing is not None:
            return existing
        self.store.put(sha256, data)
        number = max((v.number for v in trail.versions), default=0) + 1
        version = Version(
            id=new_id(), trail_id=trail.id, number=number, sha256=sha256, origin=origin, rows=len(table.rows),
            columns=table.columns, **values,
        )  # fmt: skip
        trail.versions.append(version)
        session.flush()
        return version

    # ---------------------------------------------------------------- 1 find

    def adopt(self, datafindr_id: str) -> str:
        """Take over a dataset that DataFindr found: its file, its hash and what is known about it."""
        item = self.apps.datafindr.dataset(datafindr_id)
        found = item["dataset"]
        name = f"{found['provider']}:{slug(str(found.get('external_id') or found['name']))}"
        with self.store.session() as session:
            if existing := session.scalar(select(Trail).where(Trail.dataset_id == name)):
                return existing.id
        files = item.get("inspectable") or []
        if not files:
            raise TrailError(
                found.get("access_note")
                or "The source offers no file that can be read automatically. Upload it instead.",
                code="no_file",
            )
        profile = self.apps.datafindr.inspect(datafindr_id, None)
        data, table = self._fetch(profile)
        with self.store.session() as session:
            trail = Trail(
                id=new_id(),
                dataset_id=name,
                title=found["name"],
                source={
                    "provider": found.get("provider_label") or found["provider"],
                    "page": found.get("url", ""),
                    "licence": (found.get("license") or {}).get("name") or "Not stated",
                    "notices": found.get("notices") or [],
                    "datafindr_id": datafindr_id,
                    "file": profile["file_url"],
                    "files": files,
                },
                proposal=asdict(evalset.guess_plan(table, profile.get("target_column"))),
            )
            session.add(trail)
            session.flush()
            self._add_version(
                session, trail, table, "found", source_url=profile["file_url"], source_sha256=digest(data),
                note="As linked by DataFindr",
            )  # fmt: skip
            return trail.id

    def _fetch(self, profile: dict[str, Any]) -> tuple[bytes, Table]:
        data = download(profile["file_url"], self.settings.max_file_mb * 1_000_000, self.web)
        if profile.get("file_complete", profile.get("level") == "full") and digest(data) != profile["sha256"]:
            raise TrailError(
                "The file is not the one that DataFindr inspected. Its source changed in between; try again.",
                code="changed_meanwhile",
            )
        return data, self._read(profile["file_url"].split("?")[0], data)

    def upload(self, name: str, data: bytes) -> str:
        table = self._read(name, data)
        base = f"upload:{slug(name.rsplit('.', 1)[0])}"
        with self.store.session() as session:
            taken = set(session.scalars(select(Trail.dataset_id).where(Trail.dataset_id.startswith(base))))
            dataset_id = next(n for n in (base, *(f"{base}-{i}" for i in range(2, 10_000))) if n not in taken)
            trail = Trail(
                id=new_id(), dataset_id=dataset_id, title=name[:300],
                source={"provider": "Upload", "page": "", "licence": "Not stated", "notices": [], "file": name, "files": []},
                proposal=asdict(evalset.guess_plan(table, None)),
            )  # fmt: skip
            session.add(trail)
            session.flush()
            self._add_version(session, trail, table, "upload", source_sha256=digest(data), note=f"Uploaded as {name}")
            return trail.id

    def set_plan(self, trail_id: str, plan: Plan, rules: list[dict[str, Any]]) -> None:
        with self.store.session() as session:
            trail = get(session, Trail, trail_id, "This trail")
            plan.check(self.table(trail.versions[0]))
            if (
                any(v.pins for v in trail.versions)
                and trail.plan
                and _questions(trail.plan) != _questions(asdict(plan))
            ):
                raise conflict("Agents have already been tested with this plan. Its questions can no longer change.")
            for i, rule in enumerate(rules):
                if not str(rule.get("expression", "")).strip():
                    raise TrailError(f"Rule {i + 1} is empty.")
            trail.plan = asdict(plan) | {
                "rules": [{"expression": str(r["expression"]).strip(), "blocks": bool(r.get("blocks"))} for r in rules]
            }

    @staticmethod
    def plan(trail: Trail) -> Plan:
        if not trail.plan:
            raise conflict("Say first which column is the expected answer.")
        return Plan(**{k: v for k, v in trail.plan.items() if k != "rules"})

    # ---------------------------------------------------------------- 2 check

    @staticmethod
    def trusted(trail: Trail, version: Version) -> Version | None:
        """What a new version is compared with: the newest one before it that passed the gate."""
        if version.origin == "damaged":
            return next((v for v in trail.versions if v.id == version.parent_id), None)
        before = [
            v for v in trail.versions if v.number < version.number and v.origin != "damaged" and v.verdict in USABLE
        ]
        return before[-1] if before else None

    def check(self, version_id: str, mode: Mode = "first") -> str:
        """Let DataSentinel decide about one version, under rules that follow from the plan."""
        with self.store.session() as session:
            version = get(session, Version, version_id, "This version")
            trail = get(session, Trail, version.trail_id, "This trail")
            plan, table = self.plan(trail), self.table(version)
            trusted = self.trusted(trail, version)
            before = self.table(trusted) if trusted else None
            extra = trail.plan.get("rules", [])
            dataset, contract = trail.sentinel_dataset or None, trail.sentinel_contract or None
            name, label, note = trail.dataset_id, shown_as(trail), version.note
            reference = trusted.sentinel_version if trusted else None
        key = plan.key or [ROW]
        sent = table if plan.key else _numbered(table)
        rules = contract_rules(plan, key, table, before, extra, "copy" if mode == "copy" else "correction")
        sentinel = self.apps.sentinel
        stored = sentinel.upload(
            label, sent.to_csv(), dataset, source=name, note=note[:2000], project="DataTrail",
        )  # fmt: skip
        contract = sentinel.save_contract(f"DataTrail {label}"[:120], rules, contract)
        with self.store.session() as session:  # keep these even if the analysis fails
            trail = get(session, Trail, trail.id, "This trail")
            trail.sentinel_dataset, trail.sentinel_contract = stored["dataset"]["id"], contract
            get(session, Version, version_id, "This version").sentinel_version = stored["version"]["id"]
        reference = reference if reference != stored["version"]["id"] else None
        has_label = plan.label in table.columns
        analysis = sentinel.analyse(stored["version"]["id"], contract, reference, plan.label if has_label else None)
        gate = self._gate(analysis, {r["id"]: r for r in rules}, mode)
        with self.store.session() as session:
            version = get(session, Version, version_id, "This version")
            version.analysis_id, version.verdict = analysis["id"], analysis["decision"]
            version.quality_score, version.decision_hash = analysis["quality_score"], analysis["decision_hash"] or ""
            version.checked_at, version.gate = datetime.fromisoformat(analysis["completed_at"]), gate
            verdict: str = version.verdict
            return verdict

    def _gate(self, analysis: dict[str, Any], rules: dict[str, dict[str, Any]], mode: Mode) -> dict[str, Any]:
        decision, result = analysis["result"]["decision"], analysis["result"]
        checks = [
            {"state": state, "check": f["check"], "text": f["message"]}
            for state, found in (("block", "blocking"), ("warn", "warnings"), ("pass", "passed"))
            for f in decision[found]
        ]
        broken = {}
        for r in (result.get("validation") or {}).get("results", []):
            if r["status"] == "fail" and r["violations"]:
                broken[r["rule_id"]] = {
                    "text": r["description"],
                    "actual": r["actual"],
                    "rows": self.apps.sentinel.rows_breaking(analysis["id"], r["rule_id"]),
                    # In a correction, a changed label is the point and not a fault.
                    "hint": not (r["rule_id"] == "rows.kept" and mode != "copy"),
                }
        return {
            "summary": decision["summary"],
            "checks": checks,
            "broken": broken,
            "labels": result.get("labels"),
            "rules": list(rules.values()),
            "mode": mode,
        }

    # ---------------------------------------------------------------- other versions

    def damage(self, version_id: str, kind: Damage) -> str:
        """A copy that is wrong on purpose, to see whether the gate notices. It can never become a test set."""
        with self.store.session() as session:
            version = get(session, Version, version_id, "This version")
            trail = get(session, Trail, version.trail_id, "This trail")
            if version.verdict not in USABLE:
                raise conflict("Only a version that passed the gate can be used for this test.")
            plan = self.plan(trail)
            made = damaged(self.table(version), plan.label, kind)
            copy = self._add_version(session, trail, made, "damaged", parent_id=version.id, note=DAMAGES[kind])
            return copy.id

    def add_file(self, trail_id: str, url: str | None, upload: tuple[str, bytes] | None) -> str:
        """Another version of the same dataset: a file that the source lists, or one from this computer."""
        with self.store.session() as session:
            trail = get(session, Trail, trail_id, "This trail")
            source, plan = dict(trail.source), self.plan(trail)
        if upload is not None:
            data, table = upload[1], self._read(*upload)
            values = {"origin": "upload", "note": f"Uploaded as {upload[0]}", "source_url": ""}
        else:
            if url not in {f["url"] for f in source.get("files", [])}:
                raise TrailError("The source does not list this file.")
            profile = self.apps.datafindr.inspect(source["datafindr_id"], url)
            data, table = self._fetch(profile)
            values = {"origin": "current", "note": "Another file listed by the publisher", "source_url": str(url)}
        with self.store.session() as session:
            trail = get(session, Trail, trail_id, "This trail")
            if plan.label in table.columns and not match_rows(self.table(trail.versions[0]), table, plan):
                raise TrailError("No row of this file can be matched with the dataset, so it is not a version of it.")
            return self._add_version(session, trail, table, source_sha256=digest(data), **values).id

    def review(self, trail_id: str, version_id: str, row: int, right: str, note: str = "") -> None:
        with self.store.session() as session:
            trail = get(session, Trail, trail_id, "This trail")
            version = get(session, Version, version_id, "This version")
            if version.trail_id != trail.id or not 1 <= row <= version.rows:
                raise not_found("This row")
            if not right.strip():
                raise TrailError("The right label cannot be empty.")
            label = self.table(version).column(self.plan(trail).label)[row - 1]
            found = session.scalar(select(Review).where(Review.version_id == version_id, Review.row == row))
            if found is None:
                session.add(
                    Review(
                        trail_id=trail_id, version_id=version_id, row=row, label=label, right=right.strip(), note=note
                    )
                )
            else:
                found.right, found.note, found.created_at = right.strip(), note, now()

    def _reviewed(self, session: Session, trail: Trail, version: Version, table: Table) -> dict[int, str]:
        """Right labels that people gave, by the row numbers of this version. The newest word counts."""
        plan, values = self.plan(trail), table.column(self.plan(trail).label)
        places: dict[str, dict[int, int]] = {}
        found: dict[int, str] = {}
        for review in session.scalars(select(Review).where(Review.trail_id == trail.id).order_by(Review.created_at)):
            if review.version_id not in places:
                seen = get(session, Version, review.version_id, "The reviewed version")
                places[review.version_id] = (
                    {i: i for i in range(1, version.rows + 1)}
                    if seen.id == version.id
                    else match_rows(self.table(seen), table, plan)
                )
            row = places[review.version_id].get(review.row)
            # Another label than the one that was reviewed is another question.
            if row is not None and values[row - 1] in {review.label, review.right}:
                found[row] = review.right
        return found

    def correct(self, trail_id: str) -> str:
        """The newest usable version with every reviewed label put right."""
        with self.store.session() as session:
            trail = get(session, Trail, trail_id, "This trail")
            plan = self.plan(trail)
            base = [v for v in trail.versions if v.verdict in USABLE and v.origin != "damaged"]
            if not base:
                raise conflict("No version has passed the gate yet.")
            table = self.table(base[-1])
            values = table.column(plan.label)
            changes = {
                row: right
                for row, right in self._reviewed(session, trail, base[-1], table).items()
                if right != values[row - 1]
            }
            if not changes:
                raise conflict("No reviewed label differs from the newest version.")
            many = "label" if len(changes) == 1 else "labels"
            return self._add_version(
                session, trail, table.replace(plan.label, changes), "corrected", parent_id=base[-1].id,
                note=f"{len(changes)} reviewed {many} corrected",
            ).id  # fmt: skip

    # ---------------------------------------------------------------- 3 evaluate

    def pin(self, version_id: str) -> str:
        """Make the approved version a test set in AgentOps. Later versions ask about the same records."""
        with self.store.session() as session:
            version = get(session, Version, version_id, "This version")
            trail = get(session, Trail, version.trail_id, "This trail")
            if version.origin == "damaged":
                raise conflict("A copy that was damaged on purpose never becomes a test set.")
            if version.verdict not in USABLE:
                raise conflict(
                    "The gate blocked this version, so it cannot become a test set."
                    if version.verdict == "BLOCK"
                    else "This version has no verdict yet."
                )
            if version.pins:
                pin_id: str = version.pins[-1].id
                return pin_id
            plan, table = self.plan(trail), self.table(version)
            first = next((v.pins[0] for v in trail.versions if v.pins), None)
            rows, answers = None, sorted(evalset.labels(table, plan.label))
            if first is not None:
                origin = get(session, Version, first.version_id, "This version")
                same = match_rows(self.table(origin), table, plan)
                values = table.column(plan.label)
                rows = [same[r] for r in first.case_rows if r in same and values[same[r] - 1].strip()]
                answers = first.answers
                if not rows:
                    raise conflict("None of the tested rows is in this version.")
            cases = evalset.build_cases(table, plan, rows, answers)
            provenance = self._provenance(trail, version)
            name = shown_as(trail)
            note = f"{len(cases)} cases from {trail.dataset_id} v{version.number}"
        made = self.apps.agentops.pin(name, cases, provenance, note)
        with self.store.session() as session:
            pin = Pin(
                id=new_id(), version_id=version_id, agentops_dataset=made["dataset_id"],
                agentops_version=made["version"]["id"], content_hash=made["version"]["content_hash"],
                case_rows=[evalset.row_of(c["key"]) for c in cases], answers=answers,
            )  # fmt: skip
            session.add(pin)
            return pin.id

    def _provenance(self, trail: Trail, version: Version) -> dict[str, Any]:
        found = [c["text"] for c in version.gate.get("checks", []) if c["state"] == "warn"]
        return {
            "dataset_id": trail.dataset_id,
            "version": f"v{version.number}",
            "sha256": version.sha256,
            "verdict": version.verdict,
            "quality_score": version.quality_score,
            "decision_hash": version.decision_hash,
            "checked_at": version.checked_at.isoformat() if version.checked_at else None,
            "checked_by": "DataSentinel",
            "findings": [text[:300] for text in found[:50]],
            "source_url": version.source_url if version.source_url.startswith("http") else "",
            "trail_url": f"{self.settings.public_url.rstrip('/')}/#/trail/{trail.id}",
        }

    def start_run(self, pin_id: str, agent_ids: list[str], trials: int) -> str:
        known = {a["id"]: a for a in self.apps.agentops.agents()}
        chosen = [known[i] for i in dict.fromkeys(agent_ids) if i in known]
        if not chosen or len(chosen) != len(set(agent_ids)):
            raise TrailError("Choose agents that are active in AgentOps.")
        agents = [a | {"label": f"{a['name']} v{a['version']}"[:160]} for a in chosen]
        with self.store.session() as session:
            pin = get(session, Pin, pin_id, "This test set")
            run = Run(id=new_id(), pin_id=pin.id, agents=agents, trials=trials, status="running")
            session.add(run)
            return run.id

    def finish_run(self, run_id: str) -> None:
        """Start the benchmark, wait for it and keep one line per agent and row."""
        ops = self.apps.agentops
        with self.store.session() as session:
            run = get(session, Run, run_id, "This run")
            pin = get(session, Pin, run.pin_id, "This test set")
            version = get(session, Version, pin.version_id, "This version")
            trail = get(session, Trail, version.trail_id, "This trail")
            name = f"{trail.title[:150]} v{version.number}"
            sentinel_version, target = version.sentinel_version, pin.agentops_version
            agents, trials, seed = run.agents, run.trials, run.seed
        try:
            benchmark = ops.start(name, target, agents, trials, seed)
            with self.store.session() as session:
                get(session, Run, run_id, "This run").benchmark_id = benchmark
            state = ops.wait(
                lambda: ops.state(benchmark), lambda b: b["status"] not in {"queued", "running"}, "The benchmark"
            )
            if state["status"] != "completed":
                raise TrailError(f"The benchmark ended as {state['status']}. {state.get('error') or ''}".strip())
            cases = _one_per_row(ops.runs(benchmark))
        except TrailError:
            with self.store.session() as session:
                run = get(session, Run, run_id, "This run")
                run.status, run.finished_at = "failed", now()
            raise
        with self.store.session() as session:
            run = get(session, Run, run_id, "This run")
            run.cases = [Case(**c) for c in cases]
            run.status, run.finished_at = "completed", now()
            for agent in run.agents:
                mine = [c for c in cases if c["agent"] == agent["label"] and c["outcome"] in {"pass", "fail"}]
                passed = sum(c["outcome"] == "pass" for c in mine)
                run.scores = run.scores | {
                    agent["label"]: {"passed": passed, "total": len(mine), "range": blame.wilson(passed, len(mine))}
                }
        link = f"{self.settings.agentops_url.rstrip('/')}/api/v1/ci/benchmarks/{benchmark}"
        self.apps.sentinel.link(sentinel_version, "experiment", f"AgentOps: {name}", link, f"{len(cases)} answers")

    # ---------------------------------------------------------------- 4 trace

    def known(self, session: Session, trail: Trail, version: Version) -> blame.Known:
        """Everything that is known about the labels of this version."""
        plan, table = self.plan(trail), self.table(version)
        known = blame.Known()
        later = [
            v for v in trail.versions
            if v.number > version.number and v.verdict in USABLE and v.origin in {"current", "upload"}
        ]  # fmt: skip
        for other in later:
            after = self.table(other)
            now_says = after.column(plan.label)
            who = (
                f"the publisher's current file (v{other.number}) says so"
                if other.origin == "current"
                else f"the corrected upload (v{other.number}) says so"
            )
            for row, place in match_rows(table, after, plan).items():
                if now_says[place - 1].strip():
                    known.settled[row] = (now_says[place - 1], who)
        for row, right in self._reviewed(session, trail, version, table).items():
            known.settled[row] = (right, "a person reviewed it")
        for found in version.gate.get("broken", {}).values():
            if found["hint"]:
                for row in found["rows"]:
                    known.broken.setdefault(row, []).append(found["text"])
        for item in ((version.gate.get("labels") or {}).get("listed")) or []:
            known.doubted[item["row"]] = (item["suggested"], item["probability"])
        return known

    def trace(self, run_id: str) -> dict[str, Any]:
        """Each failure walked back to its row, version and verdict, with what is known about the row's label."""
        with self.store.session() as session:
            run = get(session, Run, run_id, "This run")
            pin = get(session, Pin, run.pin_id, "This test set")
            version = get(session, Version, pin.version_id, "This version")
            trail = get(session, Trail, version.trail_id, "This trail")
            known, table = self.known(session, trail, version), self.table(version)
            answers: dict[int, dict[str, str]] = defaultdict(dict)
            for case in run.cases:
                answers[case.row][case.agent] = case.answer
            items: list[dict[str, Any]] = []
            counts: dict[str, dict[blame.Cause, int]] = defaultdict(lambda: dict.fromkeys(blame.CAUSES, 0))
            lucky = 0
            for case in run.cases:
                if case.outcome == "pass":
                    right = known.settled.get(case.row)
                    lucky += right is not None and blame.normal(right[0]) != blame.normal(case.label)
                    continue
                if case.outcome != "fail":
                    continue
                found = blame.explain(case.row, case.label, case.answer, known, answers[case.row].values())
                if case.error and found.cause in {"open", "data_suspected"} and not case.answer:
                    found = blame.Finding("agent", [f"The agent gave no answer: {case.error}"])
                counts[case.agent][found.cause] += 1
                doubt = known.doubted.get(case.row, ("", 0.0))
                items.append(
                    {
                        "agent": case.agent, "row": case.row, "label": case.label, "answer": case.answer,
                        "error": case.error, "cause": found.cause, "evidence": found.evidence, "right": found.right_label,
                        "suggested": doubt[0], "doubt": doubt[1], "agentops_number": case.agentops_number,
                        "record": dict(zip(table.columns, table.rows[case.row - 1], strict=True)),
                    }
                )  # fmt: skip
            order = {c: i for i, c in enumerate(("data", "both", "data_suspected", "open", "agent"))}
            items.sort(key=lambda i: (order[i["cause"]], -i["doubt"], i["row"], i["agent"]))
            total = {c: sum(per[c] for per in counts.values()) for c in blame.CAUSES}
            return {
                "run_id": run.id,
                "dataset_id": trail.dataset_id,
                "version": version.number,
                "sha256": version.sha256,
                "verdict": version.verdict,
                "headline": blame.headline(total),
                "counts": total,
                "per_agent": {agent: per | {"headline": blame.headline(per)} for agent, per in counts.items()},
                "passed_on_a_wrong_label": lucky,
                "outcomes": {
                    agent["label"]: [
                        [c.row, c.outcome] for c in sorted(run.cases, key=lambda c: c.row) if c.agent == agent["label"]
                    ]
                    for agent in run.agents
                },
                "failures": items,
            }


# ---------------------------------------------------------------- pure parts


def _questions(plan: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(str(plan.get(k)) for k in ("label", "inputs", "key", "cases", "seed", "instruction"))


def _numbered(table: Table) -> Table:
    """Without a key, the place in the file identifies a row. The gate needs a column for that."""
    return Table([ROW, *table.columns], [[str(i), *row] for i, row in enumerate(table.rows, 1)])


def contract_rules(
    plan: Plan, key: list[str], table: Table, trusted: Table | None, extra: Iterable[dict[str, Any]], mode: str
) -> list[dict[str, Any]]:
    """What has to hold before an agent is judged with this data. Critical rules block, the others warn."""
    needed = list(dict.fromkeys([plan.label, *plan.inputs, *plan.key]))
    rules: list[dict[str, Any]] = [
        {"id": f"has.{i}", "type": "required_column", "column": c, "severity": "critical"} for i, c in enumerate(needed)
    ]
    rules.append(
        {
            "id": "label.present", "type": "null_limit", "column": plan.label, "max_fraction": 0, "severity": "critical",
            "description": f"Every row has a value in '{plan.label}'",
        }
    )  # fmt: skip
    if plan.key:
        rules.append({"id": "row.key", "type": "primary_key", "columns": plan.key, "severity": "critical"})
    if trusted is not None and plan.label in trusted.columns:
        known = sorted(evalset.labels(trusted, plan.label))
        if len(known) <= evalset.LISTED * 5:
            rules.append(
                {
                    "id": "label.known",
                    "type": "allowed_values",
                    "column": plan.label,
                    "values": known,
                    "severity": "critical",
                }
            )
        copy = mode == "copy"
        same = [c for c in dict.fromkeys([plan.label, *(plan.inputs if copy else [])]) if c not in key]
        rules.append(
            {
                "id": "rows.kept", "type": "matches_reference", "key": key, "columns": same,
                "severity": "critical" if copy else "high", "allow_new_rows": not copy, "allow_missing_rows": not copy,
                "description": (
                    "Every row is exactly as in the trusted version" if copy else "Labels that differ from the trusted version"
                ),
            }
        )  # fmt: skip
        if not copy:
            low = max(1, int(len(trusted.rows) * 0.9))
            rules.append({"id": "rows.enough", "type": "row_count", "min": low, "severity": "critical"})
    for i, rule in enumerate(extra):
        rules.append(
            {
                "id": f"own.{i + 1}", "type": "expression", "expression": rule["expression"],
                "severity": "critical" if rule.get("blocks") else "high",
            }
        )  # fmt: skip
    return rules


def damaged(table: Table, label: str, kind: Damage) -> Table:
    rng = random.Random(11)  # noqa: S311  (a reproducible test, not security)
    usable = [i for i, v in enumerate(table.column(label), 1) if v.strip()]
    some = rng.sample(usable, max(1, round(0.05 * len(usable))))
    if kind == "drop_column":
        place = table.columns.index(label)
        cut = [[v for i, v in enumerate(row) if i != place] for row in table.rows]
        return Table([c for c in table.columns if c != label], cut)
    if kind == "blank":
        return table.replace(label, dict.fromkeys(some, ""))
    if kind == "repeat":
        return Table(table.columns, [*table.rows, *(list(table.rows[i - 1]) for i in some)])
    names, values = sorted(evalset.labels(table, label)), table.column(label)
    if len(names) < 2:
        raise conflict("There is only one label, so none can be swapped.")
    rows = some[:1] if kind == "swap_one" else some
    return table.replace(label, {i: rng.choice([n for n in names if n != values[i - 1]]) for i in rows})


def _one_per_row(runs: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """A case passes when every trial passed. Otherwise the first failed trial stands for it."""
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for run in runs:
        grouped[run["configuration"], run["case_key"]].append(run)
    out = []
    for (agent, key), trials in grouped.items():
        trials.sort(key=lambda r: r["trial"])
        shown = next((r for r in trials if r["outcome"] == "fail"), trials[0])
        scored = {r["outcome"] for r in trials}
        outcome = "fail" if "fail" in scored else "pass" if scored == {"pass"} else "unscored"
        out.append(
            {
                "agent": agent, "row": evalset.row_of(key), "label": _shown(shown["expected"]), "answer": _shown(shown["output"]),
                "outcome": outcome, "error": shown["error"] or "", "agentops_run": shown["id"], "agentops_number": shown["number"],
            }
        )  # fmt: skip
    return out


def _shown(value: Any) -> str:
    if value is None or isinstance(value, str):
        return value or ""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
