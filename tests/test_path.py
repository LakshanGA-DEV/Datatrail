"""One dataset over the whole path, and everything that must stop on the way."""

from __future__ import annotations

import pytest

from .conftest import CURRENT, FILE, spoil, weather

RULE = {"expression": "if rain_mm > 0 then sky != 'sun'", "blocks": False}


def wet_rows(text: str, count: int) -> list[int]:
    return [i for i, line in enumerate(text.splitlines()) if i and line.split(",")[1] != "0"][:count]


# ---------------------------------------------------------------- find


def test_search_results_keep_the_score_open(lab):
    lab.call("POST", "/searches", 202, json={"title": "Seattle weather"})
    [found] = lab.call("GET", "/searches/s1")["results"]
    assert (found["score"], found["notices"]) == (87, ["An old copy."])
    assert found["parts"][1] == {"label": "Quality", "score": None, "weight": 0.2}


def test_adopting_proposes_a_plan_and_is_done_once(lab):
    trail = lab.adopt()
    assert lab.adopt() == trail
    view = lab.call("GET", f"/trails/{trail}")
    assert view["dataset_id"] == "library:vega/weather"
    assert view["plan"] is None
    assert (view["proposal"]["label"], view["proposal"]["key"]) == ("sky", ["day"])
    assert view["proposal"]["inputs"] == ["rain_mm", "cold"]
    assert view["versions"][0]["verdict"] == ""


def test_a_file_that_changed_since_its_inspection_is_refused(lab):
    lab.findr.claims[FILE] = "0" * 64
    assert (
        "not the one that DataFindr inspected"
        in lab.call("POST", "/trails", 400, json={"datafindr_id": "a" * 32})["error"]["message"]
    )
    lab.findr.complete = False  # the hash of a part cannot be compared
    lab.adopt()


# ---------------------------------------------------------------- the whole path


def test_one_dataset_travels_the_whole_path(lab):
    text = weather()
    wrong = wet_rows(text, 60)
    lab.findr.files = {FILE: spoil(text, wrong, "sun").encode(), CURRENT: text.encode()}
    view = lab.planned([RULE])
    first = view["versions"][0]
    assert first["verdict"] == "WARNING"
    assert first["gate"]["broken"][0]["rows"] == wrong

    before = lab.run(view)
    tested = {c["key"] for c in lab.ops.pins[0]["cases"]}
    expected = {r for r in wrong if f"r-{r}" in tested}
    assert expected, "the sample must hold some wrong labels"
    assert {f["row"] for f in before["failures"]} == expected
    assert before["counts"]["data_suspected"] == len(expected)
    assert before["headline"].startswith("Not settled yet")
    assert lab.ops.pins[0]["provenance"]["sha256"] == first["sha256"] == before["sha256"]
    assert lab.sentinel.links[0][1] == "experiment"

    # The publisher's current file settles it.
    lab.call("POST", f"/trails/{view['id']}/versions", 202, json={"url": CURRENT})
    view = lab.done(view["id"])
    second = view["versions"][1]
    assert (second["origin"], second["verdict"]) == ("current", "WARNING")
    after = lab.call("GET", f"/runs/{before['run_id']}/trace")
    assert after["counts"] == {"data": len(expected), "agent": 0, "both": 0, "data_suspected": 0, "open": 0}
    assert after["headline"] == f"{len(expected)} of {len(expected)} failures came from the data and 0 from the agent."

    # And running it again proves it: the same questions, nothing fails.
    again = lab.run(view)
    assert (again["version"], again["failures"]) == (2, [])
    assert [c["input"] for c in lab.ops.pins[0]["cases"]] == [c["input"] for c in lab.ops.pins[1]["cases"]]


def test_a_person_can_settle_it_row_by_row(lab):
    text = weather()
    wrong = wet_rows(text, 80)
    lab.findr.files = {FILE: spoil(text, wrong, "sun").encode()}
    view = lab.planned()
    trace = lab.run(view, "good", "wet")
    version = view["versions"][0]["id"]
    mine = [f for f in trace["failures"] if f["agent"] == "good v1"]
    assert {f["cause"] for f in mine} == {"open"}
    for f in mine[:3]:
        body = {"version_id": version, "row": f["row"], "right": f["answer"].rstrip(".").lower()}
        lab.call("POST", f"/trails/{view['id']}/reviews", 204, json=body)
    confirmed = next(f for f in trace["failures"] if f["agent"] == "wet v1" and f["row"] not in wrong)
    lab.call(
        "POST",
        f"/trails/{view['id']}/reviews",
        204,
        json={"version_id": version, "row": confirmed["row"], "right": confirmed["label"]},
    )
    trace = lab.call("GET", f"/runs/{trace['run_id']}/trace")
    assert trace["per_agent"]["good v1"]["data"] == 3
    assert trace["per_agent"]["wet v1"]["agent"] >= 1

    made = lab.call("POST", f"/trails/{view['id']}/correct", 202)["version_id"]
    view = lab.done(view["id"])
    corrected = view["versions"][-1]
    assert (corrected["id"], corrected["origin"], corrected["verdict"]) == (made, "corrected", "WARNING")
    assert corrected["note"] == "3 reviewed labels corrected"
    again = lab.run(view)
    fixed = {f["row"] for f in mine[:3]}
    assert fixed.isdisjoint({f["row"] for f in again["failures"]})
    assert "nothing" not in lab.call("POST", f"/trails/{view['id']}/correct", 409)["error"]["message"]


def test_an_answer_that_passes_on_a_wrong_label_is_reported(lab):
    text = weather()
    dry = [i for i, line in enumerate(text.splitlines()) if i and line.split(",")[1] == "0"]
    lab.findr.files = {FILE: spoil(text, dry[:80], "rain").encode(), CURRENT: text.encode()}
    view = lab.planned()
    trace = lab.run(view, "wet")
    assert trace["passed_on_a_wrong_label"] == 0
    lab.call("POST", f"/trails/{view['id']}/versions", 202, json={"url": CURRENT})
    lab.done(view["id"])
    assert lab.call("GET", f"/runs/{trace['run_id']}/trace")["passed_on_a_wrong_label"] > 0


# ---------------------------------------------------------------- blocked


@pytest.mark.parametrize("kind", ["swap_one", "swap", "blank", "repeat", "drop_column"])
def test_every_damaged_copy_is_blocked_and_never_reaches_agentops(lab, kind):
    view = lab.planned()
    good = view["versions"][0]
    copy = lab.call("POST", f"/versions/{good['id']}/damage", 202, json={"kind": kind})["version_id"]
    view = lab.done(view["id"])
    damaged = next(v for v in view["versions"] if v["id"] == copy)
    assert (damaged["verdict"], damaged["origin"]) == ("BLOCK", "damaged")
    lab.call("POST", f"/versions/{copy}/runs", 409, json={"agents": ["good"]})
    assert lab.ops.pins == []
    lab.run(view, version=0)  # the good version still can
    assert len(lab.ops.pins) == 1


def test_a_blocked_first_version_goes_nowhere(lab):
    lab.findr.files = {FILE: spoil(weather(), [5], "").encode()}
    view = lab.planned()
    assert view["versions"][0]["verdict"] == "BLOCK"
    lab.call("POST", f"/versions/{view['versions'][0]['id']}/runs", 409, json={"agents": ["good"]})
    lab.call("POST", f"/versions/{view['versions'][0]['id']}/damage", 409, json={"kind": "swap"})
    lab.call("POST", f"/trails/{view['id']}/correct", 409)


def test_an_upload_can_claim_to_be_an_exact_copy(lab):
    view = lab.planned()
    path = f"/trails/{view['id']}/versions/upload"
    same = lab.call("POST", path, 202, files={"file": ("w.csv", weather())}, data={"exact_copy": "true"})
    assert same["same_as"] == "v1"
    changed = spoil(weather(), wet_rows(weather(), 1), "sun")
    lab.call("POST", path, 202, files={"file": ("w.csv", changed)}, data={"exact_copy": "true"})
    assert lab.done(view["id"])["versions"][-1]["verdict"] == "BLOCK"
    other = "day,rain_mm,cold,sky\nx1,0,no,sun\nx2,1,no,rain\n"
    assert "No row" in lab.call("POST", path, 400, files={"file": ("o.csv", other)})["error"]["message"]


def test_an_unchecked_version_cannot_run(lab):
    trail = lab.adopt()
    version = lab.call("GET", f"/trails/{trail}")["versions"][0]["id"]
    lab.call("POST", f"/versions/{version}/runs", 409, json={"agents": ["good"]})


# ---------------------------------------------------------------- details


def test_a_trail_with_copies_and_runs_can_be_forgotten(lab):
    view = lab.planned()
    lab.call("POST", f"/versions/{view['versions'][0]['id']}/damage", 202, json={"kind": "swap"})
    view = lab.done(view["id"])
    trace = lab.run(view, version=0)
    lab.call("DELETE", f"/trails/{view['id']}", 204)
    assert lab.call("GET", "/trails") == []
    lab.call("GET", f"/runs/{trace['run_id']}/trace", 404)
    assert lab.planned()["versions"][0]["verdict"] == "PASS"  # and it can start again


def test_without_a_key_the_place_in_the_file_identifies_a_row(lab):
    text = weather()
    lab.findr.files = {FILE: spoil(text, wet_rows(text, 60), "sun").encode(), CURRENT: text.encode()}
    view = lab.planned(key=[])
    assert lab.sentinel.tables["sv1"].columns[0] == "datatrail_row"
    trace = lab.run(view)
    lab.call("POST", f"/trails/{view['id']}/versions", 202, json={"url": CURRENT})
    lab.done(view["id"])
    assert lab.call("GET", f"/runs/{trace['run_id']}/trace")["counts"]["data"] == len(trace["failures"]) > 0


def test_a_reordered_correction_is_matched_by_key(lab):
    text = weather()
    head, *lines = text.splitlines()
    turned = "\n".join([head, *reversed(lines)]) + "\n"
    lab.findr.files = {FILE: spoil(text, wet_rows(text, 60), "sun").encode(), CURRENT: turned.encode()}
    view = lab.planned()
    trace = lab.run(view)
    lab.call("POST", f"/trails/{view['id']}/versions", 202, json={"url": CURRENT})
    view = lab.done(view["id"])
    assert lab.call("GET", f"/runs/{trace['run_id']}/trace")["counts"]["data"] == len(trace["failures"])
    assert lab.run(view)["failures"] == []


def test_several_trials_count_a_case_only_when_all_passed(lab):
    lab.ops.answers["shaky"] = lambda record, trial: lab.ops.good(record, 0) if trial != 1 else "fog"
    view = lab.planned()
    trace = lab.run(view, "shaky", trials=3)
    assert len(trace["failures"]) == 100
    assert {f["answer"] for f in trace["failures"]} == {"fog"}


def test_the_plan_is_fixed_once_agents_were_tested(lab):
    view = lab.planned()
    lab.run(view)
    plan = {k: v for k, v in view["plan"].items() if k != "rules"}
    path = f"/trails/{view['id']}/plan"
    assert "can no longer change" in lab.call("PUT", path, 409, json=plan | {"cases": 50})["error"]["message"]
    lab.call("PUT", path, 202, json=plan | {"rules": [RULE]})  # another rule asks the same questions


@pytest.mark.parametrize(
    "change", [{"label": "nope"}, {"inputs": ["sky"]}, {"inputs": []}, {"cases": 0}, {"rules": [{"expression": ""}]}]
)
def test_a_plan_that_cannot_work_is_refused(lab, change):
    trail = lab.adopt()
    plan = {"label": "sky", "inputs": ["rain_mm"], "key": ["day"]} | change
    answer = lab.http.put(f"/api/trails/{trail}/plan", json=plan)
    assert answer.status_code in {400, 422}
    assert answer.json()["error"]["message"]


def test_a_problem_in_another_application_is_shown_and_can_be_repeated(lab):
    lab.sentinel.fail = "the disk is full."
    view = lab.planned()
    assert view["problem"] == "DataSentinel: the disk is full."
    assert view["versions"][0]["verdict"] == ""
    lab.sentinel.fail = ""
    lab.call("POST", f"/versions/{view['versions'][0]['id']}/check", 202)
    assert lab.done(view["id"])["versions"][0]["verdict"] == "PASS"


def test_a_failed_benchmark_leaves_no_half_result(lab):
    view = lab.planned()
    lab.ops.status = "failed"
    lab.call("POST", f"/versions/{view['versions'][0]['id']}/runs", 202, json={"agents": ["good"]})
    after = lab.done(view["id"])
    assert "the server stopped" in after["problem"]
    assert after["versions"][0]["runs"][0]["status"] == "failed"


def test_the_record_can_be_taken_away(lab):
    view = lab.planned([RULE])
    trace = lab.run(view, "wet")
    text = lab.http.get(f"/api/trails/{view['id']}/record?format=md").text
    assert view["versions"][0]["sha256"] in text
    assert trace["headline"] in text
    whole = lab.http.get(f"/api/trails/{view['id']}/record").json()
    assert whole["traces"][0]["failures"] == trace["failures"]


def test_changes_need_the_guard_header_and_a_known_host(lab):
    assert lab.http.post("/api/searches", json={"title": "abc"}, headers={"X-DataTrail": ""}).status_code == 202
    from fastapi.testclient import TestClient

    assert (
        TestClient(lab.app, base_url="http://localhost").post("/api/searches", json={"title": "abc"}).status_code == 403
    )
    assert TestClient(lab.app, base_url="http://evil.example").get("/api/trails").status_code == 400


def test_the_health_page_names_what_is_missing(lab):
    from datatrail.errors import AppUnavailable

    def gone():
        raise AppUnavailable("AgentOps", "it does not answer. Is it running?")

    assert lab.call("GET", "/health")["ready"] is True
    lab.ops.healthy = gone
    state = lab.call("GET", "/health")
    assert state["ready"] is False
    assert state["apps"]["AgentOps"]["message"] == "AgentOps: it does not answer. Is it running?"


def test_work_that_a_restart_interrupted_is_not_shown_as_running(lab):
    from datatrail.db import Trail
    from datatrail.jobs import Jobs

    view = lab.planned()
    store = lab.app.state.pipeline.store
    with store.session() as session:
        session.get(Trail, view["id"]).working = "AgentOps runs the agents"
    Jobs(store)
    after = lab.call("GET", f"/trails/{view['id']}")
    assert (after["working"], after["problem"]) == ("", "DataTrail was restarted. Start again.")


def test_a_label_called_none_is_an_answer(lab):
    lab.findr.files = {FILE: weather().replace("snow", "None").encode()}
    view = lab.planned()
    assert view["versions"][0]["verdict"] == "PASS"
    assert "None" in {x["label"] for x in view["labels"]}


def test_a_label_called_na_is_an_answer_that_deserves_a_look(lab):
    lab.findr.files = {FILE: spoil(weather(), [7, 9], "NA").encode()}
    first = lab.planned()["versions"][0]
    [found] = first["gate"]["broken"]
    assert (first["verdict"], found["rows"]) == ("WARNING", [7, 9])
    assert "“NA”" in found["text"]


def test_suggestions_are_written_as_in_the_file(lab):
    text = weather().replace("sun", "1.0").replace("rain\n", "2.0\n").replace("snow", "True")
    lab.findr.files = {FILE: text.replace("rain_mm", "rain_mm").encode()}
    lab.sentinel.doubts = [
        {"row": 1, "given": "x", "suggested": "1", "probability": 0.9},
        {"row": 2, "given": "x", "suggested": "true", "probability": 0.8},
    ]
    listed = lab.planned()["versions"][0]["gate"]["labels"]["listed"]
    assert [x["suggested"] for x in listed] == ["1.0", "True"]
    assert listed[0]["given"] == text.splitlines()[1].rsplit(",", 1)[1]
