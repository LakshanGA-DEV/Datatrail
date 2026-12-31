"""Find, check, evaluate, trace. Each step hands the same record to the next."""

from __future__ import annotations

import json
import logging
import random
import re
from collections import Counter, OrderedDict, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict
from datetime import datetime
from threading import Lock
from typing import Any, Literal

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import blame, evalset
from .apps import Apps, download
from .config import Settings
from .db import Case, Pin, Review, Run, Store, Trail, Version, new_id, now
from .errors import TrailError, conflict, not_found
from .evalset import Plan
from .learn import IN_BULK, Learner
from .table import Table, digest, read_table, stored

log = logging.getLogger("datatrail")
Mode = Literal["first", "copy", "correction"]
#: Words that DataSentinel reads as a missing value, unless a column is kept as text.
NULL_WORDS = {"NA", "N/A", "n/a", "#N/A", "NULL", "null", "Null", "None", "NaN", "nan", "NaT"}
#: "None" is a category in many datasets. The others hardly ever are.
MISSING_WORDS = NULL_WORDS - {"None"}
Damage = Literal["swap_one", "swap", "blank", "repeat", "drop_column"]
DAMAGES: dict[Damage, str] = {
    "swap_one": "One label swapped for another that also occurs",
    "swap": "5% of the labels swapped for others that also occur",
    "blank": "5% of the labels removed",
    "repeat": "5% of the rows repeated",
    "drop_column": "The label column dropped",
}
USABLE = {"PASS", "WARNING"}
#: Cells of tables that stay in memory, about 200 MB.
KEPT_CELLS = 3_000_000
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


def _plain(value: str) -> str:
    """The same value in one spelling: 2012/1/2 and 2012-01-02, 7 and 7.0. Long numbers keep every digit, and 007
    stays another ID than 7."""
    value = value.strip()
    if match := re.fullmatch(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})(?:[ T]00:00(?::00)?)?", value):
        return f"{match[1]}-{int(match[2]):02d}-{int(match[3]):02d}"
    if match := re.fullmatch(r"(-?(?:0|[1-9]\d*))\.(\d*?)0*", value):
        return f"{match[1]}.{match[2]}" if match[2] else match[1]
    return value


def _measured(value: str) -> str:
    """For values that are compared, not looked up: 1e-05 and 0.00001 are the same as well."""
    value = _plain(value)
    if re.fullmatch(r"-?\d+", value) and len(value) > 15:
        return value
    try:
        return repr(float(value))
    except ValueError:
        return value


def match_rows(old: Table, new: Table, plan: Plan) -> dict[int, int]:
    """Row numbers of the same record in two versions.

    With a key, by the key. Without one, by what the agent sees of a row: the same place with the same content, or the
    same content at another place when only one row in each version has it. Anything else would be a guess."""
    if plan.key and all(k in old.columns and k in new.columns for k in plan.key):

        def keys(table: Table) -> dict[tuple[str, ...], int]:
            found: dict[tuple[str, ...], int] = {}
            for number, values in enumerate(zip(*(table.column(k) for k in plan.key), strict=True), 1):
                found.setdefault(tuple(_plain(v) for v in values), number)
            return found

        after = keys(new)
        return {number: after[key] for key, number in keys(old).items() if key in after}
    shared = [c for c in plan.inputs if c in old.columns and c in new.columns]
    if not shared:
        return {}

    def contents(table: Table) -> list[tuple[str, ...]]:
        return [tuple(_measured(v) for v in row) for row in zip(*(table.column(c) for c in shared), strict=True)]

    before, now_has = contents(old), contents(new)
    found = (
        {i: i for i, (a, b) in enumerate(zip(before, now_has, strict=True), 1) if a == b}
        if len(before) == len(now_has)
        else {}
    )
    once, once_now = Counter(before), Counter(now_has)
    places = {content: i for i, content in enumerate(now_has, 1) if once_now[content] == 1}
    for i, content in enumerate(before, 1):
        if i not in found and once[content] == 1 and content in places:
            found[i] = places[content]
    return dict(sorted(found.items()))


class Pipeline:
    def __init__(self, settings: Settings, store: Store, apps: Apps, *, web: httpx.BaseTransport | None = None) -> None:
        self.settings, self.store, self.apps, self.web = settings, store, apps, web
        self._tables: OrderedDict[str, Table] = OrderedDict()
        self._columns: dict[str, list[dict[str, Any]]] = {}
        self._lock = Lock()
        self.learner = Learner()

    # ---------------------------------------------------------------- versions

    def table(self, version: Version) -> Table:
        """Versions never change, so the last few that were read are kept."""
        with self._lock:
            if version.sha256 in self._tables:
                self._tables.move_to_end(version.sha256)
                return self._tables[version.sha256]
        table = stored(self.store.get(version.sha256))
        with self._lock:
            self._tables[version.sha256] = table
            while (
                len(self._tables) > 1 and sum(len(t.rows) * len(t.columns) for t in self._tables.values()) > KEPT_CELLS
            ):
                self._tables.popitem(last=False)
        return table

    def columns(self, version: Version) -> list[dict[str, Any]]:
        """What each column holds, for the form that turns rows into questions."""
        if version.sha256 not in self._columns:
            table = self.table(version)
            self._columns[version.sha256] = [
                {
                    "name": name,
                    "different": len(set(values)),
                    "missing": sum(not v for v in values),
                    "examples": list(dict.fromkeys(v[:60] for v in values if v))[:3],
                }
                for name, values in ((c, table.column(c)) for c in table.columns)
            ]
        return self._columns[version.sha256]

    def read(self, name: str, data: bytes) -> Table:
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

    def forget(self, trail_id: str) -> None:
        with self.store.session() as session:
            trail = get(session, Trail, trail_id, "This trail")
            hashes = {v.sha256 for v in trail.versions}
            session.delete(trail)
        self.store.drop_unused(hashes)
        with self._lock:
            for sha256 in hashes:
                self._tables.pop(sha256, None)
                self._columns.pop(sha256, None)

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
        return data, self.read(profile["file_url"].split("?")[0], data)

    def upload(self, name: str, data: bytes) -> str:
        table = self.read(name, data)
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
            if trail.plan and trail.plan["label"] != plan.label:
                # What people said about the old column says nothing about the new one.
                session.execute(delete(Review).where(Review.trail_id == trail_id))
            trail.plan = asdict(plan) | {
                "rules": [{"expression": str(r["expression"]).strip(), "blocks": bool(r.get("blocks"))} for r in rules]
            }

    @staticmethod
    def plan(trail: Trail) -> Plan:
        if not trail.plan:
            raise conflict("Say first which column is the expected answer.")
        return Plan(**{k: v for k, v in trail.plan.items() if k != "rules"})

    # ---------------------------------------------------------------- 2 check

    def check_all(self, trail_id: str, say: Callable[[str], None]) -> None:
        """After a change of the plan, every version is judged again under the new rules, the oldest first."""
        with self.store.session() as session:
            versions: list[tuple[str, int, Mode]] = [
                (v.id, v.number, v.gate.get("mode") or ("copy" if v.origin == "damaged" else "correction"))
                for v in get(session, Trail, trail_id, "This trail").versions
            ]
        for i, (version_id, number, mode) in enumerate(versions):
            say(f"DataSentinel checks version {number}")
            self.check(version_id, mode if i else "first")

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
            plan, table, first = self.plan(trail), self.table(version), self.table(trail.versions[0])
            trusted = self.trusted(trail, version)
            before = self.table(trusted) if trusted else None
            extra = trail.plan.get("rules", [])
            dataset, contract = trail.sentinel_dataset or None, trail.sentinel_contract or None
            name, label, note = trail.dataset_id, shown_as(trail), version.note
            reference = trusted.sentinel_version if trusted else None
            earlier = (trusted.gate.get("ids") if trusted else None) or None
        key, ids = plan.key or [ROW], None
        if not plan.key and before is not None and mode == "correction":
            ids = _keep_numbers(before, table, plan, earlier)
        sent = table if plan.key else _numbered(table, ids or (earlier if mode == "copy" else None))
        rules = contract_rules(plan, key, table, before, extra, "copy" if mode == "copy" else "correction")
        sentinel = self.apps.sentinel
        # Usually "None" or "NA" means that a value is missing. As a label it is an answer like any other.
        words = NULL_WORDS & set(evalset.labels(first, plan.label))
        stored = sentinel.upload(
            label, sent.to_csv(), dataset, source=name, note=note[:2000], project="DataTrail",
            text_columns=plan.label if words and plan.label in table.columns else "",
        )  # fmt: skip
        contract = sentinel.save_contract(f"DataTrail {label}"[:120], rules, contract)
        with self.store.session() as session:  # keep these even if the analysis fails
            trail = get(session, Trail, trail.id, "This trail")
            trail.sentinel_dataset, trail.sentinel_contract = stored["dataset"]["id"], contract
            get(session, Version, version_id, "This version").sentinel_version = stored["version"]["id"]
        reference = reference if reference != stored["version"]["id"] else None
        has_label = plan.label in table.columns
        analysis = sentinel.analyse(stored["version"]["id"], contract, reference, plan.label if has_label else None)
        gate: dict[str, Any] = self._gate(analysis, {r["id"]: r for r in rules}, mode) | {"ids": ids}
        if gate["labels"]:
            gate["labels"]["listed"] = _own_words(gate["labels"]["listed"], table.column(plan.label))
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
                    "hint": not (r["rule_id"] in {"rows.kept", "inputs.kept"} and mode != "copy"),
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
            data, table = upload[1], self.read(*upload)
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
        self.review_many(trail_id, version_id, {row: right}, note)

    def review_many(self, trail_id: str, version_id: str, rows: dict[int, str], note: str = "") -> None:
        """A person says what the right labels are. All of them are stored, or none."""
        with self.store.session() as session:
            trail, version = self._own(session, trail_id, version_id)
            labels = self.table(version).column(self.plan(trail).label)
            known = {
                r.row: r
                for r in session.scalars(select(Review).where(Review.version_id == version_id))
            }  # fmt: skip
            for row, right in rows.items():
                if not 1 <= row <= version.rows:
                    raise not_found("This row")
                if not right.strip():
                    raise TrailError("The right label cannot be empty.")
                if row in known:
                    found = known[row]
                    found.right, found.note, found.created_at = right.strip(), note, now()
                else:
                    session.add(
                        Review(
                            trail_id=trail_id, version_id=version_id, row=row, label=labels[row - 1],
                            right=right.strip(), note=note,
                        )
                    )  # fmt: skip

    def unreview(self, trail_id: str, version_id: str, row: int) -> None:
        """Take back what was said about a record, also when it was said about another version of it."""
        with self.store.session() as session:
            trail, version = self._own(session, trail_id, version_id)
            table, gone = self.table(version), 0
            for review in session.scalars(select(Review).where(Review.trail_id == trail_id)):
                if review.version_id == version_id:
                    place = review.row
                else:
                    seen = get(session, Version, review.version_id, "The reviewed version")
                    place = match_rows(self.table(seen), table, self.plan(trail)).get(review.row, 0)
                if place == row:
                    session.delete(review)
                    gone += 1
            if not gone:
                raise not_found("A review of this row")

    @staticmethod
    def _own(session: Session, trail_id: str, version_id: str) -> tuple[Trail, Version]:
        trail, version = get(session, Trail, trail_id, "This trail"), get(session, Version, version_id, "This version")
        if version.trail_id != trail.id:
            raise not_found("This version")
        return trail, version

    def reviewed(self, session: Session, trail: Trail, version: Version, table: Table) -> dict[int, str]:
        """Right labels that people gave, by the row numbers of this version."""
        return {row: r.right for row, r in self.judged(session, trail, version, table).items()}

    def judged(self, session: Session, trail: Trail, version: Version, table: Table) -> dict[int, Review]:
        """The reviews that hold for this version, by its row numbers. The newest word counts."""
        plan, values = self.plan(trail), table.column(self.plan(trail).label)
        places: dict[str, dict[int, int]] = {}
        found: dict[int, Review] = {}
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
                found[row] = review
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
                for row, right in self.reviewed(session, trail, base[-1], table).items()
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
            rows, answers = None, evalset.answers(table, plan.label)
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

    def questions(self, trail: Trail, form: str) -> bytes:
        """The test set of the first version without the right answers."""
        plan, table = self.plan(trail), self.table(trail.versions[0])
        cases = evalset.build_cases(table, plan)
        shown = [c for c in dict.fromkeys([*plan.key, *plan.inputs]) if c not in {"row", "question", "answer"}]
        rows = []
        for case in cases:
            number = evalset.row_of(case["key"])
            values = dict(zip(table.columns, table.rows[number - 1], strict=True))
            rows.append([str(number), *(values[c] for c in shown), case["input"], ""])
        columns = ["row", *shown, "question", "answer"]
        if form == "csv":
            return Table(columns, rows).to_csv()
        return "".join(json.dumps(dict(zip(columns, r, strict=True)), ensure_ascii=False) + "\n" for r in rows).encode()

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
        with self.store.session() as session:
            version = get(session, Version, get(session, Pin, pin_id, "This test set").version_id, "This version")
            title = get(session, Trail, version.trail_id, "This trail").title[:60]
        own = rf"^{re.escape(title)}( [0-9a-f]{{4}})?, "  # how `practice` names an agent of this dataset
        known = {a["id"]: a for a in self.apps.agentops.agents()}
        chosen = [known[i] for i in dict.fromkeys(agent_ids) if i in known]
        if not chosen or len(chosen) != len(set(agent_ids)):
            raise TrailError("Choose agents that are active in AgentOps.")
        agents: list[dict[str, Any]] = []
        for a in chosen:
            label = base = f"{re.sub(own, '', a['name'])} v{a['version']}"[:150]
            taken = {x["label"] for x in agents}
            for i in range(2, len(chosen) + 2):
                if label not in taken:
                    break
                label = f"{base} ({i})"
            agents.append(a | {"label": label})
        with self.store.session() as session:
            pin = get(session, Pin, pin_id, "This test set")
            run = Run(id=new_id(), pin_id=pin.id, agents=agents, trials=trials, status="running")
            session.add(run)
            return run.id

    def finish_run(self, run_id: str, say: Callable[[str], None] = lambda _: None) -> None:
        """Start the benchmark, or go on with one that is already running, and keep one line per agent and row."""
        ops = self.apps.agentops
        with self.store.session() as session:
            run = get(session, Run, run_id, "This run")
            pin = get(session, Pin, run.pin_id, "This test set")
            version = get(session, Version, pin.version_id, "This version")
            trail = get(session, Trail, version.trail_id, "This trail")
            name = f"{trail.title[:150]} v{version.number}"
            sentinel_version, target, benchmark = version.sentinel_version, pin.agentops_version, run.benchmark_id
            agents, trials, seed, choices = run.agents, run.trials, run.seed, pin.answers
        resumed = False

        def ask() -> dict[str, Any]:
            nonlocal resumed
            state = ops.state(benchmark)
            if state["status"] == "interrupted" and not resumed:  # AgentOps was restarted; its answers are kept
                resumed = True
                ops.resume(benchmark)
                return state | {"status": "queued"}
            if state.get("total"):
                say(f"AgentOps runs the agents: {state.get('done', 0):,} of {state['total']:,} answers")
            return state

        try:
            if not benchmark:
                benchmark = ops.start(name, target, agents, trials, seed)
                with self.store.session() as session:
                    get(session, Run, run_id, "This run").benchmark_id = benchmark
            state = ops.wait(ask, lambda b: b["status"] not in {"queued", "running"}, "The benchmark")
            if state["status"] == "cancelled":
                raise TrailError("The run was stopped. Nothing of it is counted.")
            if state["status"] != "completed":
                raise TrailError(f"The benchmark ended as {state['status']}. {state.get('error') or ''}".strip())
            cases = _one_per_row(ops.runs(benchmark), choices)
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
        try:
            self.apps.sentinel.link(sentinel_version, "experiment", f"AgentOps: {name}", link, f"{len(cases)} answers")
        except TrailError as error:  # the run itself is complete
            log.warning("the run could not be linked in DataSentinel: %s", error.message)

    def stop(self, run_id: str) -> None:
        with self.store.session() as session:
            run = get(session, Run, run_id, "This run")
            if run.status not in {"queued", "running"} or not run.benchmark_id:
                raise conflict("This run is not running.")
            benchmark = run.benchmark_id
        self.apps.agentops.stop(benchmark)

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
        judged = self.judged(session, trail, version, table)
        for row, review in judged.items():
            how = (
                "a person accepted the suggestions for many rows" if review.note == IN_BULK else "a person reviewed it"
            )
            known.settled[row] = (review.right, how)
        known.similar = self.learner.look(version.sha256, table, plan, judged).rows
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
            errors: dict[str, dict[str, Any]] = {}
            choices = {blame.normal(a) for a in pin.answers}
            for case in run.cases:
                if case.error and not case.answer:
                    first = errors.setdefault(case.agent, {"count": 0, "example": case.error[:300]})
                    first["count"] += 1
                if case.outcome == "pass":
                    right = known.settled.get(case.row)
                    lucky += right is not None and blame.normal(right[0]) != blame.normal(case.label)
                    continue
                if case.outcome != "fail":
                    continue
                found = blame.explain(case.row, case.label, case.answer, known, answers[case.row].values())
                if case.error and found.cause in {"open", "data_suspected"} and not case.answer:
                    found = blame.Finding("agent", [f"The agent gave no answer: {case.error}"])
                wrapped = blame.inside(case.answer, choices)
                if wrapped and wrapped == blame.normal(case.label) and found.cause in {"open", "data_suspected"}:
                    # It agrees with the label, so whether the label is right does not matter for this failure.
                    found = blame.Finding("agent", ["The agent gave the expected label, but not only the label."])
                if wrapped:
                    found.evidence.append(
                        f"The answer contains '{wrapped}' and more text around it. The test accepts the label alone."
                    )
                if case.asked > 1 and case.missed < case.asked:
                    found.evidence.append(f"Asked {case.asked} times, it failed {case.missed} times.")
                counts[case.agent][found.cause] += 1
                doubt = max(
                    known.similar.get(case.row, ("", 0.0)), known.doubted.get(case.row, ("", 0.0)), key=lambda d: d[1]
                )
                agrees = found.cause == "data_suspected" and blame.normal(doubt[0]) == blame.normal(case.answer) != ""
                if agrees:
                    found.evidence.append("The agent answered exactly this label.")
                items.append(
                    {
                        "agent": case.agent, "row": case.row, "label": case.label, "answer": case.answer,
                        "error": case.error, "cause": found.cause, "evidence": found.evidence, "right": found.right_label,
                        "suggested": doubt[0], "doubt": doubt[1], "agrees": agrees, "agentops_number": case.agentops_number,
                        "wrapped": wrapped, "format": bool(wrapped) and wrapped == blame.normal(case.label), "asked": case.asked, "missed": case.missed,
                        "record": dict(zip(table.columns, table.rows[case.row - 1], strict=True)),
                    }
                )  # fmt: skip
            order = {c: i for i, c in enumerate(("data", "both", "data_suspected", "open", "agent"))}
            items.sort(key=lambda i: (order[i["cause"]], not i["agrees"], -i["doubt"], i["row"], i["agent"]))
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
                "errors": errors,
                "settled": _settled_scores(run, known),
                "by_label": _by_label(run),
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


def _own_words(listed: list[dict[str, Any]], labels: list[str]) -> list[dict[str, Any]]:
    """DataSentinel stores True, 1.0 and +1 as true, 1 and 1. Here they are shown as the file has them."""

    def form(text: str) -> Any:
        try:
            return float(text)
        except ValueError:
            return text.strip().lower()

    own: dict[Any, str] = {}
    for label, _ in Counter(labels).most_common():
        own.setdefault(form(label), label)
    return [
        item
        | {"given": labels[item["row"] - 1], "suggested": own.get(form(item["suggested"]), item["suggested"])}
        for item in listed
    ]  # fmt: skip


def _numbered(table: Table, ids: list[int] | None = None) -> Table:
    """Without a key, a number identifies a row. The gate needs a column for that."""
    if ids is None or len(ids) != len(table.rows):
        ids = list(range(1, len(table.rows) + 1))
    return Table([ROW, *table.columns], [[str(i), *row] for i, row in zip(ids, table.rows, strict=True)])


def _keep_numbers(before: Table, table: Table, plan: Plan, earlier: list[int] | None) -> list[int] | None:
    """The numbers of the trusted version for rows that are found again, and new ones for the others, so that one
    added row does not make all rows below it look changed. None when nothing moved."""
    old = earlier or list(range(1, len(before.rows) + 1))
    ids, following = [0] * len(table.rows), max(old) + 1
    for row, place in match_rows(before, table, plan).items():
        ids[place - 1] = old[row - 1]
    if len(before.rows) == len(table.rows):  # a changed row that stayed where it was
        taken = set(ids)
        ids = [i or (o if o not in taken else 0) for i, o in zip(ids, old, strict=True)]
    for place, number in enumerate(ids):
        if not number:
            ids[place], following = following, following + 1
    return None if ids == list(range(1, len(table.rows) + 1)) else ids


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
    unclear = sorted(MISSING_WORDS & set(evalset.labels(table, plan.label))) if plan.label in table.columns else []
    if unclear:
        shown = " or ".join(f"“{w}”" for w in unclear)
        listed = ", ".join(f"'{w}'" for w in unclear)
        rules.append(
            {
                "id": "label.word", "type": "expression", "severity": "high",
                "expression": f"`{plan.label}` not in ({listed})",
                "description": f"The label is {shown}. That may mean that nobody knew it",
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
        moved = [c for c in dict.fromkeys(plan.inputs) if c not in key and c in trusted.columns]
        if not copy and plan.key and moved:
            rules.append(
                {
                    "id": "inputs.kept", "type": "matches_reference", "key": key, "columns": moved, "severity": "high",
                    "allow_new_rows": True, "allow_missing_rows": True,
                    "description": "Values that the agent sees and that differ from the trusted version",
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


def _one_per_row(runs: Iterable[dict[str, Any]], choices: Iterable[str] = ()) -> list[dict[str, Any]]:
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
                "agent": agent, "row": evalset.row_of(key), "label": _shown(shown["expected"]), "answer": _shown(shown["output"], choices),
                "outcome": outcome, "asked": len(trials), "missed": sum(r["outcome"] == "fail" for r in trials),
                "error": shown["error"] or "", "agentops_run": shown["id"], "agentops_number": shown["number"],
            }
        )  # fmt: skip
    return out


def _settled_scores(run: Run, known: blame.Known) -> dict[str, dict[str, Any]]:
    """The scores again, with every settled label put right. This is what the agent would have got on correct data, as
    far as anybody knows. A repeated question counts by the answer that stands for it."""
    out = {}
    for agent in run.agents:
        mine = [c for c in run.cases if c.agent == agent["label"] and c.outcome in {"pass", "fail"}]
        passed = settled = 0
        for case in mine:
            if case.row in known.settled:
                settled += 1
                passed += blame.normal(case.answer) == blame.normal(known.settled[case.row][0]) and not case.error
            else:
                passed += case.outcome == "pass"
        out[agent["label"]] = {
            "passed": passed, "total": len(mine), "settled": settled, "range": blame.wilson(passed, len(mine)),
        }  # fmt: skip
    return out


def _by_label(run: Run, most: int = 40) -> dict[str, list[dict[str, Any]]]:
    """For each agent: how it does on each label, and what it says instead. An average hides a label that always fails."""
    out = {}
    for agent in run.agents:
        groups: dict[str, list[Case]] = defaultdict(list)
        for case in run.cases:
            if case.agent == agent["label"] and case.outcome in {"pass", "fail"}:
                groups[case.label].append(case)
        lines: list[dict[str, Any]] = []
        for label, cases in groups.items():
            instead = Counter(c.answer.strip()[:80] or "(no answer)" for c in cases if c.outcome == "fail")
            lines.append(
                {
                    "label": label, "total": len(cases), "passed": sum(c.outcome == "pass" for c in cases),
                    "instead": [{"answer": a, "count": n} for a, n in instead.most_common(3)],
                }
            )  # fmt: skip
        lines.sort(key=lambda x: (x["passed"] / x["total"], -x["total"], x["label"]))
        out[agent["label"]] = lines[:most]
    return out


def _shown(value: Any, choices: Iterable[str] = ()) -> str:
    if value is None or isinstance(value, str):
        return value or ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # AgentOps takes the JSON number 1 for the label 1.0. Here it gets the name of that label.
        for choice in choices:
            try:
                if float(choice) == value:
                    return choice
            except ValueError:
                continue
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
