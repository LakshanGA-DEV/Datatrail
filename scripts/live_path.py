"""Drive the four running applications over the whole path and write down what happened.

    python scripts/live_path.py --email you@example.com --output docs/results/live.json

Needs DataFindr, DataSentinel, AgentOps and DataTrail running, and `datatrail setup` with the same account. The
password is asked for, or taken from DATATRAIL_SETUP_PASSWORD. It fails with a message at the first surprise.

1. Seattle weather, a real case. DataFindr's catalogue links to an old copy; the publisher has since corrected 391
   labels. Nothing is planted. Afterwards the damaged copies have to be blocked.
2. Tables from the same catalogue with 5% of the labels swapped, where the truth is known. That shows how often the
   first answer is right, before and after somebody brings a corrected version.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import random
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from datatrail import agent as helper
from datatrail.cli import _password, register
from datatrail.config import get_settings
from datatrail.evalset import Plan
from datatrail.table import Table, read_table

PMLB = "https://media.githubusercontent.com/media/EpistasisLab/pmlb/master/datasets/{0}/{0}.tsv.gz"
#: Not used to tune the label check, see docs/LABEL_CHECK.md of DataSentinel.
PLANTED = ("car_evaluation", "penguins", "mushroom", "chess", "soybean", "wine_quality_red")
PORT = 8104
ROWS = 3000


def say(*parts: Any, end: str = "\n") -> None:
    print(*parts, flush=True, end=end)


def expect(condition: bool, text: str) -> None:
    if not condition:
        raise SystemExit(f"NOT AS EXPECTED: {text}")
    say("  ok:", text)


class Trail:
    """DataTrail over HTTP, as its own pages use it."""

    def __init__(self, url: str) -> None:
        self.http = httpx.Client(base_url=url + "/api", headers={"X-DataTrail": "live"}, trust_env=False, timeout=300)

    def call(self, method: str, path: str, status: int | None = None, **kwargs: Any) -> Any:
        answer = self.http.request(method, path, **kwargs)
        if status is not None and answer.status_code != status:
            raise SystemExit(f"{method} {path}: HTTP {answer.status_code} instead of {status}: {answer.text[:300]}")
        if status is None and answer.is_error:
            raise SystemExit(f"{method} {path}: HTTP {answer.status_code} {answer.text[:300]}")
        return answer.json() if answer.content else None

    def done(self, trail: str, allow_problem: bool = False) -> dict[str, Any]:
        while True:
            view: dict[str, Any] = self.call("GET", f"/trails/{trail}")
            if not view["working"]:
                if view["problem"] and not allow_problem:
                    raise SystemExit(f"{view['title']}: {view['problem']}")
                return view
            time.sleep(0.5)

    def run(self, trail: str, version: str, agents: list[str]) -> dict[str, Any]:
        self.call("POST", f"/versions/{version}/runs", json={"agents": agents})
        view = self.done(trail)
        latest = next(v for v in view["versions"] if v["id"] == version)["runs"][-1]
        found: dict[str, Any] = self.call("GET", f"/runs/{latest['id']}/trace")
        return found | {"scores": latest["scores"]}


class Agents:
    """Test agents on one port, added to AgentOps as they are needed."""

    def __init__(self, email: str, password: str) -> None:
        self.answers: dict[str, helper.Answer] = {}
        self.email, self.password = email, password
        server = helper.serve(self.answers, PORT)
        threading.Thread(target=server.serve_forever, daemon=True).start()

    def add(self, line: Trail, title: str, answers: dict[str, helper.Answer]) -> list[str]:
        slug = title.replace(" ", "-").lower()
        self.answers |= {f"{slug}-{name}": answer for name, answer in answers.items()}
        links = {f"{title}, {name}": f"http://127.0.0.1:{PORT}/{slug}-{name}" for name in answers}
        register(get_settings(), self.email, self.password, links)
        return [a["id"] for a in line.call("GET", "/agents") if a["name"] in links]


def seattle(line: Trail, agents: Agents) -> dict[str, Any]:
    say("Seattle weather, as DataFindr finds it")
    search = line.call("POST", "/searches", 202, json={"title": "Seattle weather"})["id"]
    while (state := line.call("GET", f"/searches/{search}"))["status"] in {"queued", "running"}:
        time.sleep(0.5)
    hit = next(r for r in state["results"] if "weather" in r["name"].lower() and r["notices"])
    say(f"  found: {hit['name']} from {hit['provider']}, score {hit['score']}. {hit['notices'][0]}")
    for old in line.call("GET", "/trails"):  # start fresh, so that the script can be repeated
        if old["source"].get("datafindr_id") == hit["datafindr_id"]:
            line.call("DELETE", f"/trails/{old['id']}", 204)
    trail = line.call("POST", "/trails", 201, json={"datafindr_id": hit["datafindr_id"]})["id"]
    view = line.call("GET", f"/trails/{trail}")
    plan = view["proposal"] | {"cases": 200}
    expect((plan["label"], plan["key"]) == ("weather", ["date"]), "label and key are proposed correctly")
    rules = [{"expression": "if precipitation > 0 then weather != 'sun'", "blocks": False}]
    line.call("PUT", f"/trails/{trail}/plan", 202, json=plan | {"rules": rules})
    view = line.done(trail)
    first = view["versions"][0]
    expect(first["verdict"] == "WARNING", f"version 1 gets a warning: {first['gate']['summary']}")

    say("Damaged copies")
    blocked = {}
    for kind in ("swap_one", "swap", "blank", "repeat", "drop_column"):
        copy = line.call("POST", f"/versions/{first['id']}/damage", 202, json={"kind": kind})["version_id"]
        made = next(v for v in line.done(trail)["versions"] if v["id"] == copy)
        blocked[kind] = {
            "verdict": made["verdict"],
            "id": copy,
            "because": [c["text"] for c in made["gate"]["checks"] if c["state"] == "block"],
        }
        expect(made["verdict"] == "BLOCK", f"{kind} is blocked")
        line.call("POST", f"/versions/{copy}/runs", 409, json={"agents": ["any"]})
        expect(not made["pinned"], f"{kind} never reached AgentOps")

    say("Agents on version 1")
    data = line.http.get(f"/versions/{first['id']}/file").content
    table = read_table("t.csv", data, max_bytes=10**8, max_rows=10**7)
    setup = Plan(**plan)
    ids = agents.add(
        line,
        "Seattle weather",
        {
            "forest": helper.learned(table, setup),
            "tree": helper.learned(table, setup, "tree"),
            "rules": helper.rule("precipitation > 0 and temp_max < 5 => snow; precipitation > 0 => rain; else => sun"),
        },
    )
    before = line.run(trail, first["id"], ids)
    say("  ", before["headline"], before["counts"])
    expect(before["sha256"] == first["sha256"], "the run is tied to the exact version")

    say("The publisher's current file")
    current = next(f["url"] for f in view["source"]["files"] if "current/" in f["name"])
    line.call("POST", f"/trails/{trail}/versions", 202, json={"url": current})
    view = line.done(trail)
    second = next(v for v in view["versions"] if v["origin"] == "current")
    after = line.call("GET", f"/runs/{before['run_id']}/trace")
    say("  ", after["headline"], after["counts"])
    again = line.run(trail, second["id"], ids)
    # The proof: a failure that was put down to the data has to be gone, and one put down to the agent still there.
    suspected = {(f["agent"], f["row"]) for f in before["failures"] if f["cause"] == "data_suspected"}
    left = {(f["agent"], f["row"]) for f in again["failures"]}
    data_failures = {(f["agent"], f["row"]) for f in after["failures"] if f["cause"] == "data"}
    own = {(f["agent"], f["row"]) for f in after["failures"] if f["cause"] in {"agent", "both"}}
    expect(not data_failures & left, f"all {len(data_failures)} failures put down to the data are gone on version 2")
    expect(own <= left, f"all {len(own)} failures put down to the agent are still there")
    from_data = {(f["agent"], f["row"]) for f in after["failures"] if f["cause"] in {"data", "both"}}
    say(f"   suspected before the correction: {len(suspected)}, of which {len(suspected & from_data)} right,", end=" ")
    say(f"and {len(from_data - suspected)} missed")
    words = {
        "title": "Seattle weather", "about": "real errors, corrected by the publisher",
        "settled_by": "After the publisher’s current file",
        "again": f"The same questions on the corrected version: all {len(data_failures)} failures from the data are gone, "
        f"and all {len(own)} others are still there.",
    }  # fmt: skip
    example = _example(line, trail, blocked["swap"]["id"], before, after, words)
    return {
        "example": example,
        "suspected": len(suspected), "suspected_right": len(suspected & from_data), "from_data": len(from_data),
        "trail": trail, "found": {k: hit[k] for k in ("name", "provider", "score", "notices")},
        "versions": [{k: v[k] for k in ("number", "origin", "note", "rows", "sha256", "verdict", "quality_score")} for v in view["versions"]],
        "blocked": blocked, "before": _short(before), "after": _short(after), "again": _short(again),
    }  # fmt: skip


def _example(
    line: Trail, trail: str, damaged: str, before: dict[str, Any], after: dict[str, Any], words: dict[str, str]
) -> dict[str, Any]:
    """What the landing page plays back. Nothing is changed, only left out."""
    view = line.call("GET", f"/trails/{trail}")
    versions = {v["id"]: v for v in view["versions"]}
    for v in versions.values():
        if v["gate"]["labels"]:
            v["gate"]["labels"]["listed"] = v["gate"]["labels"]["listed"][:10]
    first = view["versions"][0]
    return words | {
        "view": {k: view[k] for k in ("title", "dataset_id", "source")},
        "version": first, "damaged": versions[damaged], "run": first["runs"][0],
        "cases": first["pinned"][0]["cases"], "before": {"headline": before["headline"], "counts": before["counts"]},
        "after": after,
    }  # fmt: skip


def _short(trace: dict[str, Any]) -> dict[str, Any]:
    keep = ("headline", "counts", "per_agent", "passed_on_a_wrong_label", "scores")
    return {k: trace[k] for k in keep if k in trace} | {"failures": len(trace["failures"])}


def swapped(table: Table, label: str, share: float = 0.05) -> tuple[Table, set[int]]:
    """Pairs of rows exchange their labels, as after a join that slipped."""
    rng, place = random.Random(1), table.columns.index(label)
    rows, changed = [list(r) for r in table.rows], set()
    queue = list(range(len(rows)))
    rng.shuffle(queue)
    while len(changed) < share * len(rows) and len(queue) > 1:
        a = queue.pop()
        b = next((x for x in reversed(queue) if table.rows[x][place] != table.rows[a][place]), None)
        if b is None:
            break
        queue.remove(b)
        rows[a][place], rows[b][place] = rows[b][place], rows[a][place]
        changed |= {a + 1, b + 1}
    return Table(table.columns, rows), changed


TITLES = {"car_evaluation": "Car evaluation", "penguins": "Palmer penguins", "mushroom": "Mushrooms"}


def planted(line: Trail, agents: Agents, name: str) -> dict[str, Any]:
    say(f"{name}, with 5% of the labels swapped")
    raw = gzip.decompress(httpx.get(PMLB.format(name), timeout=60, follow_redirects=True).content).decode()
    lines = list(csv.reader(io.StringIO(raw), delimiter="\t"))
    rows = [r for r in lines[1:] if r]
    random.Random(0).shuffle(rows)
    # A row number as key, so that both files name the same record.
    truth = Table(["row_id", *lines[0]], [[str(i), *r] for i, r in enumerate(rows[:ROWS], 1)])
    published, wrong = swapped(truth, "target")
    trail = line.call(
        "POST", "/trails/upload", 201, files={"file": (f"{name}-5-percent-swapped.csv", published.to_csv())}
    )["id"]
    inputs = [c for c in lines[0] if c != "target"]
    plan = {"label": "target", "inputs": inputs, "key": ["row_id"], "cases": 300}
    line.call("PUT", f"/trails/{trail}/plan", 202, json=plan)
    first = line.done(trail)["versions"][0]
    check = first["gate"]["labels"]
    say(f"  {first['verdict']}, label check {check['reliability']}, {check['suspects']} suspects")
    setup = Plan(**plan)
    ids = agents.add(
        line, name, {"forest": helper.learned(published, setup), "tree": helper.learned(published, setup, "tree")}
    )
    before = line.run(trail, first["id"], ids)
    forest = f"{name}, forest"

    def counted(trace: dict[str, Any]) -> list[dict[str, Any]]:
        return [f for f in trace["failures"] if f["agent"].startswith(forest)]

    from_data = [f for f in counted(before) if f["row"] in wrong]
    suspected = [f for f in counted(before) if f["cause"] == "data_suspected"]
    copy = line.call("POST", f"/versions/{first['id']}/damage", 202, json={"kind": "swap"})["version_id"]
    made = next(v for v in line.done(trail)["versions"] if v["id"] == copy)
    expect(made["verdict"] == "BLOCK", "a copy with more swapped labels is blocked")
    line.call("POST", f"/trails/{trail}/versions/upload", 202, files={"file": ("fixed.csv", truth.to_csv())})
    line.done(trail)
    after = line.call("GET", f"/runs/{before['run_id']}/trace")
    settled = [f for f in counted(after) if (f["cause"] in {"data", "both"}) == (f["row"] in wrong)]
    result = {
        "dataset": name, "rows": len(truth.rows), "planted": len(wrong), "verdict": first["verdict"],
        "label_check": {k: check[k] for k in ("reliability", "suspects", "self_test")},
        "scores": before["scores"], "failures": len(counted(before)), "failures_from_data": len(from_data),
        "suspected": len(suspected), "suspected_right": sum(f["row"] in wrong for f in suspected),
        "settled_right": len(settled),
    }  # fmt: skip
    say("  ", {k: v for k, v in result.items() if k not in {"scores", "label_check"}})
    if name in TITLES:
        words = {
            "title": TITLES[name], "about": "5% of its labels swapped by us", "settled_by": "After the true labels were uploaded",
            "again": f"We know which labels we swapped: the cause is right for all {len(counted(after))} failures of the first agent.",
        }  # fmt: skip
        result["example"] = _example(line, trail, copy, before, after, words)
    expect(len(settled) == len(counted(after)), "after the correction every failure has the right cause")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--email", required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--record", type=Path, help="write the example for the landing page")
    parser.add_argument("--quick", action="store_true", help="Seattle weather and one more table")
    options = parser.parse_args()
    line = Trail(get_settings().public_url)
    health = line.call("GET", "/health")
    expect(health["ready"], f"all three applications answer: {health['apps']}")
    agents = Agents(options.email, _password())
    result = {"seattle": seattle(line, agents)}
    result["planted"] = [planted(line, agents, n) for n in (PLANTED[:1] if options.quick else PLANTED)]
    examples = [found.pop("example") for found in (result["seattle"], *result["planted"]) if "example" in found]
    if options.record:
        recorded = {"recorded_at": examples[0]["version"]["checked_at"], "examples": examples}
        options.record.write_text(json.dumps(recorded, ensure_ascii=False, separators=(",", ":")) + "\n")
    if options.output:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(json.dumps(result, indent=1) + "\n")
    say("Everything happened as it should.")


if __name__ == "__main__":
    main()
