"""Looking at the data itself, bringing answers from elsewhere, and what a finished run tells beyond its rate."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import time

import pytest

from datatrail.blame import inside
from datatrail.db import Run, Store
from datatrail.main import create_app
from datatrail.review import sample_rows

from .conftest import CURRENT, FILE, spoil, weather

RULE = {"expression": "if rain_mm > 0 then sky != 'sun'", "blocks": False}


def queue(lab, version, kind="suspects", **params):
    return lab.call("GET", f"/versions/{version['id']}/review", params={"kind": kind, **params})


def say(lab, view, rows, version=0):
    body = {"version_id": view["versions"][version]["id"], "rows": rows}
    lab.call("POST", f"/trails/{view['id']}/reviews/many", 204, json=body)


# ---------------------------------------------------------------- which rows to look at


def test_the_most_doubtful_rows_come_first(lab):
    text = weather().splitlines()
    wet = [i for i in range(1, 400) if text[i].split(",")[1] != "0"][:3]
    lab.findr.files = {FILE: spoil(weather(), wet, "sun").encode()}
    lab.sentinel.doubts = [
        {"row": wet[1], "given": "sun", "suggested": "rain", "probability": 0.7},
        {"row": 399, "given": "x", "suggested": "snow", "probability": 0.9},
    ]
    view = lab.planned([RULE])
    found = queue(lab, view["versions"][0])
    assert [i["row"] for i in found["items"]] == [wet[1], 399, wet[0], wet[2]]
    first = found["items"][0]
    assert (first["suggested"], first["chance"], first["rules"]) == ("rain", 0.7, [RULE["expression"]])
    assert first["record"]["sky"] == "sun"
    say(lab, view, {wet[1]: "rain"})
    after = queue(lab, view["versions"][0], limit=1, skip=1)
    assert (after["total"], after["open"], len(after["items"])) == (4, 3, 1)
    assert queue(lab, view["versions"][0], limit=1, unsettled=True)["items"][0]["row"] == 399
    say(lab, view, {399: "snow", wet[2]: "rain"})
    around = queue(lab, view["versions"][0], limit=1, skip=3, unsettled=True)  # after the last one, the first open one
    assert (around["skip"], around["items"][0]["row"]) == (2, wet[0])
    settled = queue(lab, view["versions"][0], "settled")["items"]
    assert [(s["row"], s["right"], s["reviewed"]) for s in settled] == [
        (wet[1], "rain", True),
        (wet[2], "rain", True),
        (399, "snow", True),
    ]


def test_a_random_sample_estimates_how_many_labels_are_wrong(lab):
    view = lab.planned()
    labels = [line.rsplit(",", 1)[1] for line in weather().splitlines()[1:]]
    order = sample_rows(labels)
    assert (len(order), len(set(order)), order[:10]) == (100, 100, sample_rows(labels, 10))
    found = queue(lab, view["versions"][0], "sample", limit=200)
    assert [i["row"] for i in found["items"]] == order
    assert found["estimate"] == {"reviewed": 0, "wrong": 0, "of": 100, "range": None}
    # The fourth is left out, so what comes after it does not count: a person may skip the difficult ones.
    others = {"sun": "rain", "rain": "snow", "snow": "sun"}
    say(
        lab, view, {row: labels[row - 1] if n else others[labels[row - 1]] for n, row in enumerate(order[:9]) if n != 3}
    )
    estimate = queue(lab, view["versions"][0], "sample")["estimate"]
    assert (estimate["reviewed"], estimate["wrong"]) == (3, 1)
    assert estimate["range"][0] < 1 / 3 < estimate["range"][1]


def test_a_review_can_be_taken_back_from_any_version(lab):
    view = lab.planned()
    say(lab, view, {5: "snow", 6: "snow"})
    lab.call("POST", f"/trails/{view['id']}/correct", 202)
    view = lab.done(view["id"])
    second = view["versions"][1]
    assert (view["reviews"], view["to_correct"]) == (
        2,
        2 - sum(weather().splitlines()[i].endswith("snow") for i in (5, 6)),
    )
    lab.call("DELETE", f"/trails/{view['id']}/reviews/{second['id']}/5", 204)
    lab.call("DELETE", f"/trails/{view['id']}/reviews/{second['id']}/5", 404)
    assert lab.call("GET", f"/trails/{view['id']}")["reviews"] == 1


def test_many_reviews_are_stored_together_or_not_at_all(lab):
    view = lab.planned()
    body = {"version_id": view["versions"][0]["id"], "rows": {"1": "rain", "9999": "rain"}}
    lab.call("POST", f"/trails/{view['id']}/reviews/many", 404, json=body)
    assert lab.call("GET", f"/trails/{view['id']}")["reviews"] == 0


# ---------------------------------------------------------------- what changed between two versions


def test_two_versions_are_compared_record_by_record(lab):
    text = weather()
    lines = spoil(text, [3, 8], "fog").splitlines()
    lines[20] = "d20,9.5,yes,snow"
    fresh = "\n".join([lines[0], *reversed(lines[2:]), "d900,0,no,sun"]) + "\n"  # d1 is gone, d900 is new
    lab.findr.files = {FILE: text.encode(), CURRENT: fresh.encode()}
    view = lab.planned()
    lab.call("POST", f"/trails/{view['id']}/versions", 202, json={"url": CURRENT})
    second = lab.done(view["id"])["versions"][1]
    found = lab.call("GET", f"/versions/{second['id']}/changes")
    assert (found["added"], found["removed"], found["old"], found["new"]) == (1, 1, 1, 2)
    assert {(m["new"], m["rows"]) for m in found["labels"]} >= {("fog", 1)} or found["labels"][0]["new"] == "fog"
    assert sum(m["rows"] for m in found["labels"] if m["new"] == "fog") == 2
    assert {c["name"] for c in found["columns"]} <= {"rain_mm", "cold", "sky"}
    row = next(r for r in found["rows"] if r["was"] == 20)
    assert row["cells"]["rain_mm"][1] == "9.5"
    lab.call("GET", f"/versions/{view['versions'][0]['id']}/changes", 404)


def test_an_added_row_does_not_make_all_others_look_changed(lab):
    text = weather().splitlines()
    unique = [f"d{i},{i},no,{'sun' if i % 2 else 'rain'}" for i in range(1, 200)]
    lab.findr.files = {FILE: "\n".join([text[0], *unique]).encode()}
    view = lab.planned(inputs=["day", "rain_mm"], key=[])
    fresh = "\n".join([text[0], "d0,0.5,no,sun", *unique[:50], "d51,51,no,rain", *unique[51:]])
    files = {"file": ("new.csv", fresh.encode())}
    lab.call("POST", f"/trails/{view['id']}/versions/upload", 202, files=files)
    second = lab.done(view["id"])["versions"][1]
    # One label changed, and the check says so about this row only.
    kept = next(b for b in second["gate"]["broken"] if b["rule"] == "rows.kept")
    assert kept["rows"] == [52]
    # A third version is compared with the numbers of the second one.
    third = fresh.replace("d7,7,no,sun", "d7,7,no,rain")
    lab.call("POST", f"/trails/{view['id']}/versions/upload", 202, files={"file": ("n.csv", third.encode())})
    last = lab.done(view["id"])["versions"][2]
    assert [b["count"] for b in last["gate"]["broken"] if b["rule"] == "rows.kept"] == [1]


# ---------------------------------------------------------------- agents without a server of their own


def test_free_test_agents_are_added_with_one_click(lab):
    view = lab.planned()
    ids = lab.call("POST", f"/trails/{view['id']}/agents/free", 201)["agents"]
    assert ids == ["Weather, random forest", "Weather, small decision tree"]
    trace = lab.run(view, *ids)
    assert all(s["passed"] >= 95 for s in trace["settled"].values())
    assert trace["errors"] == {}


def test_free_agents_for_text_are_two_different_models_and_named_for_what_they_are(lab):
    good, bad = ["great", "lovely", "superb", "moving"], ["dull", "boring", "awful", "clumsy"]
    rows = [
        f"{i},this film was {(good, bad)[i % 2][i // 2 % 4]} from the start to the end {i % 7},{'no' if i % 2 else 'yes'}"
        for i in range(200)
    ]
    text = "\n".join(["id,review,liked", *rows])
    trail = lab.call("POST", "/trails/upload", 201, files={"file": ("Films", text.encode())})["id"]
    lab.call(
        "PUT", f"/trails/{trail}/plan", 202, json={"label": "liked", "inputs": ["review"], "key": ["id"], "cases": 40}
    )
    view = lab.done(trail)
    ids = lab.call("POST", f"/trails/{trail}/agents/free", 201)["agents"]
    assert ids == ["Films, word model", "Films, naive Bayes"]
    assert set(lab.run(view, *ids)["outcomes"]) == {"word model v1", "naive Bayes v1"}


def test_agents_of_one_dataset_are_not_offered_for_another(lab):
    first = lab.planned()
    mine = lab.call("POST", f"/trails/{first['id']}/agents/free", 201)["agents"]
    second = lab.call("POST", "/trails/upload", 201, files={"file": ("Weather", weather(300).encode())})["id"]
    plan = {"label": "sky", "inputs": ["rain_mm", "cold"], "key": ["day"], "cases": 50}
    lab.call("PUT", f"/trails/{second}/plan", 202, json=plan)
    assert lab.done(second)["title"] == first["title"]
    others = lab.call("POST", f"/trails/{second}/agents/free", 201)["agents"]
    assert not set(mine) & set(others)
    trace = lab.run(lab.call("GET", f"/trails/{second}"), *others)
    assert set(trace["outcomes"]) == {"random forest v1", "small decision tree v1"}
    offered = {a["id"] for a in lab.call("GET", "/agents", params={"trail_id": second})}
    assert offered == {"good", "wet", *others}


def test_answers_from_a_file_are_an_agent(lab):
    view = lab.planned(inputs=["day", "rain_mm", "cold"])
    sheet = lab.http.get(f"/api/trails/{view['id']}/questions").text
    rows = list(csv.DictReader(io.StringIO(sheet)))
    assert (len(rows), list(rows[0])) == (100, ["row", "day", "rain_mm", "cold", "question", "answer"])
    assert "sky" not in rows[0]
    truth = [line.rsplit(",", 1)[1] for line in weather().splitlines()[1:]]
    lines = ["row,Prediction", *(f"{r['row']},{truth[int(r['row']) - 1]}" for r in rows[:-1])]
    made = lab.call(
        "POST", f"/trails/{view['id']}/agents/answers", 201,
        files={"file": ("mine.csv", "\n".join(lines).encode())}, data={"name": "gpt"},
    )  # fmt: skip
    assert (made["answered"], made["questions"]) == (99, 100)
    trace = lab.run(view, made["id"])
    # The missing answer counts as a failure of the agent, never as a doubt about the data.
    assert (trace["counts"]["agent"], len(trace["failures"])) == (1, 1)
    assert "gave no answer" in trace["failures"][0]["evidence"][0]
    [problem] = trace["errors"].values()
    assert problem["count"] == 1


def test_answers_can_be_given_by_key_and_as_json_lines(lab):
    view = lab.planned()
    lines = lab.http.get(f"/api/trails/{view['id']}/questions?format=jsonl").text.splitlines()
    given = "\n".join(json.dumps({"day": json.loads(x)["day"], "answer": "sun"}) for x in lines)
    files = {"file": ("mine.jsonl", given.encode())}
    made = lab.call("POST", f"/trails/{view['id']}/agents/answers", 201, files=files)
    assert made["answered"] == 100


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("row,x\n1,a\n", "column 'answer'"),
        ("x,answer\n1,a\n", "column 'row'"),
        ("row,answer\n99999,a\n", "None of the tested"),
    ],
)
def test_a_file_that_cannot_be_used_says_why(lab, text, said):
    view = lab.planned()
    files = {"file": ("a.csv", text.encode())}
    assert said in lab.call("POST", f"/trails/{view['id']}/agents/answers", 400, files=files)["error"]["message"]


def test_uploaded_answers_also_answer_a_corrected_version(lab):
    view = lab.planned()
    rows = [json.loads(x) for x in lab.http.get(f"/api/trails/{view['id']}/questions?format=jsonl").text.splitlines()]
    given = "\n".join(["row,answer", *(f"{r['row']},snow" for r in rows)])
    made = lab.call("POST", f"/trails/{view['id']}/agents/answers", 201, files={"file": ("a.csv", given.encode())})
    lab.run(view, made["id"])
    row = int(rows[0]["row"])
    say(lab, view, {row: "snow"})
    lab.call("POST", f"/trails/{view['id']}/correct")
    view = lab.done(view["id"])
    assert lab.run(view, made["id"])["errors"] == {}


# ---------------------------------------------------------------- what a run tells


def test_scores_are_graded_again_with_the_settled_labels(lab):
    lab.ops.answers["wrong"] = lambda r, t: "The sky will be snow."
    view = lab.planned()
    trace = lab.run(view, "good", "wrong")
    rows = {f["row"] for f in trace["failures"] if f["agent"] == "wrong v1" and f["label"] != "snow"}
    say(lab, view, {r: "snow" for r in list(rows)[:10]})
    after = lab.call("GET", f"/runs/{trace['run_id']}/trace")
    assert (after["settled"]["good v1"]["passed"], after["settled"]["good v1"]["settled"]) == (90, 10)
    assert after["settled"]["wrong v1"]["passed"] == 0  # right in substance, but the test accepts the label alone
    failed = next(f for f in after["failures"] if f["agent"] == "wrong v1")
    assert failed["wrapped"] == "snow"
    assert "accepts the label alone" in failed["evidence"][-1]


def test_a_number_as_an_answer_gets_the_name_of_its_label(lab):
    lab.findr.files = {FILE: weather().replace("sun", "1.0").replace("rain\n", "2.0\n").encode()}
    lab.ops.answers["int"] = lambda r, t: 1
    view = lab.planned()
    trace = lab.run(view, "int")
    assert {f["answer"] for f in trace["failures"]} == {"1.0"}


def test_a_right_answer_with_more_words_is_the_format_and_not_the_data(lab):
    lab.sentinel.doubts = [{"row": i, "given": "x", "suggested": "sun", "probability": 0.6} for i in range(1, 401)]
    lab.ops.answers["chatty"] = lambda r, t: f"The answer is {lab.ops.good(r, t).lower()}"
    trace = lab.run(lab.planned(), "chatty")
    assert (trace["counts"]["agent"], trace["counts"]["data_suspected"]) == (100, 0)
    assert "not only the label" in trace["failures"][0]["evidence"][0]


def test_a_run_shows_which_label_an_agent_cannot_do(lab):
    trace = lab.run(lab.planned(), "wet")
    lines = {x["label"]: x for x in trace["by_label"]["wet v1"]}
    assert lines["rain"]["passed"] == lines["rain"]["total"]
    assert (lines["sun"]["passed"], lines["sun"]["instead"][0]["answer"]) == (0, "rain")


@pytest.mark.parametrize(
    ("answer", "found"),
    [("It will rain today", "rain"), ("rain", ""), ("rain or snow", ""), ("training", ""), ("", ""), ("heavy rain, I think", "heavy rain")],
)  # fmt: skip
def test_a_label_among_other_words_is_noticed(answer, found):
    assert inside(answer, {"rain", "snow", "heavy rain"}) == found


# ---------------------------------------------------------------- long runs


def test_a_run_can_be_stopped(lab):
    view = lab.planned()
    lab.ops.status = "running"
    lab.call("POST", f"/versions/{view['versions'][0]['id']}/runs", 202, json={"agents": ["good"]})
    for _ in range(300):
        now = lab.call("GET", f"/trails/{view['id']}")
        if "3 of 100" in now["working"]:
            break
        time.sleep(0.01)
    assert now["working"] == "AgentOps runs the agents: 3 of 100 answers"
    lab.call("POST", f"/runs/{now['versions'][0]['runs'][0]['id']}/stop", 202)
    after = lab.done(view["id"])
    assert "stopped" in after["problem"]
    assert after["versions"][0]["runs"][0]["status"] == "failed"
    lab.call("POST", f"/runs/{now['versions'][0]['runs'][0]['id']}/stop", 409)


def test_a_run_goes_on_after_a_restart(lab):
    view = lab.planned()
    trace = lab.run(view)
    store = lab.app.state.pipeline.store
    with store.session() as session:  # as if DataTrail had stopped in the middle
        run = session.get(Run, trace["run_id"])
        run.status, run.cases, run.scores = "running", [], {}
    lab.ops.status = "interrupted"  # and AgentOps too
    again = create_app(lab.settings, lab.app.state.pipeline.apps, lab.web)
    from fastapi.testclient import TestClient

    with TestClient(again, base_url="http://127.0.0.1:8100"):
        lab.done(view["id"])
    assert lab.ops.resumed == ["0"]
    assert lab.call("GET", f"/runs/{trace['run_id']}/trace")["headline"] == "No case failed."


def test_a_database_from_before_gets_the_new_columns(tmp_path):
    Store(tmp_path)
    with sqlite3.connect(tmp_path / "datatrail.db") as connection:
        connection.execute("ALTER TABLE cases DROP COLUMN asked")
        connection.execute("ALTER TABLE cases DROP COLUMN missed")
    Store(tmp_path)
    with sqlite3.connect(tmp_path / "datatrail.db") as connection:
        names = {row[1] for row in connection.execute("PRAGMA table_info(cases)")}
    assert {"asked", "missed"} <= names
