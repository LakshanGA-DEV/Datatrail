"""Learning from the rows that a person corrected."""

from __future__ import annotations

import random

from .conftest import FILE


def fog(rows: int = 600, pattern: bool = True, seed: int = 5) -> tuple[str, list[str]]:
    """Windy days were all called sun by mistake, or, without a pattern, the weather and the errors are pure chance."""
    rng, lines, truth = random.Random(seed), ["day,rain_mm,wind,station,sky"], []
    for i in range(1, rows + 1):
        rain, wind = round(rng.uniform(0, 9), 1), round(rng.uniform(0, 20), 1)
        right = "rain" if (rain > 4 if pattern else rng.random() > 0.5) else "sun"
        wrong = (right == "rain" and wind > 12) if pattern else rng.random() < 0.2
        said = ("sun" if right == "rain" else "rain") if wrong else right
        truth.append(right)
        lines.append(f"d{i},{rain},{wind},{rng.choice('ABC')},{said}")
    return "\n".join(lines) + "\n", truth


def queue(lab, version, kind, **params):
    return lab.call("GET", f"/versions/{version['id']}/review", params={"kind": kind, "limit": 200, **params})


def reviewed(lab, count=40, **kind):
    """A person goes through random rows and says what is right."""
    text, truth = fog(**kind)
    lab.findr.files = {FILE: text.encode()}
    view = lab.planned(inputs=["rain_mm", "wind"])
    version = view["versions"][0]
    rows = [i["row"] for i in queue(lab, version, "sample")["items"]][:count]
    body = {"version_id": version["id"], "rows": {r: truth[r - 1] for r in rows}}
    lab.call("POST", f"/trails/{view['id']}/reviews/many", 204, json=body)
    given = [line.rsplit(",", 1)[1] for line in text.splitlines()[1:]]
    return view, version, truth, {i for i, (a, b) in enumerate(zip(given, truth, strict=True), 1) if a != b}, rows


def test_a_mistake_with_a_pattern_is_found_after_a_few_corrections(lab):
    _, version, truth, wrong, rows = reviewed(lab)
    found = queue(lab, version, "similar")
    assert found["learned"]["state"] == "ready"
    named = {i["row"] for i in found["items"]}
    assert not named & set(rows)
    assert len(named & wrong) >= 0.8 * len(named)
    assert len(named & wrong) >= 0.7 * len(wrong - set(rows))
    top = found["items"][0]
    assert (top["row"] in wrong, top["suggested"], top["like"]) == (True, truth[top["row"] - 1], True)


def test_errors_without_a_pattern_are_not_made_into_one(lab):
    _, version, *_ = reviewed(lab, 80, pattern=False)
    found = queue(lab, version, "similar")
    assert (found["learned"]["state"], found["items"]) == ("unclear", [])


def test_too_few_reviews_say_so(lab):
    _, version, *_ = reviewed(lab, 12)
    assert queue(lab, version, "similar")["learned"] | {"wrong": 0} == {
        "state": "early", "reviewed": 12, "wrong": 0, "named": 0, "hits": 0, "rows": 0, "sure": 0,
        "needs": {"reviewed": 20, "each": 4},
    }  # fmt: skip


def test_certain_suggestions_can_be_accepted_at_once(lab):
    view, version, truth, wrong, _ = reviewed(lab, 60)
    before = queue(lab, version, "sample")["estimate"]
    count = lab.call("POST", f"/versions/{version['id']}/review/accept", 200)["settled"]
    assert count >= 5
    settled = [i for i in queue(lab, version, "settled")["items"] if "accepted" in i["who"]]
    assert len(settled) == count
    assert sum(i["right"] == truth[i["row"] - 1] for i in settled) >= 0.95 * count
    # Nobody looked at them one by one, so they must not count as evidence.
    assert queue(lab, version, "sample")["estimate"] == before
    assert queue(lab, version, "similar")["learned"]["reviewed"] == 60
    lab.call("POST", f"/versions/{version['id']}/review/accept", 409)
    lab.call("POST", f"/trails/{view['id']}/correct", 202)
    second = lab.done(view["id"])["versions"][1]
    left = lab.http.get(f"/api/versions/{second['id']}/file").text.splitlines()[1:]
    assert sum(x.rsplit(",", 1)[1] != t for x, t in zip(left, truth, strict=True)) <= len(wrong) - 0.9 * count
    # What was learned also holds for the corrected version.
    assert queue(lab, second, "similar")["learned"]["state"] == "ready"


def test_a_failure_on_a_similar_row_is_suspected(lab):
    view, _, truth, wrong, rows = reviewed(lab)
    lab.ops.answers["right"] = lambda r, t: "rain" if float(r["rain_mm"]) > 4 else "sun"
    trace = lab.run(view, "right")
    from_data = [f for f in trace["failures"] if f["row"] in wrong and f["row"] not in rows]
    suspected = [f for f in from_data if f["cause"] == "data_suspected"]
    assert len(suspected) >= 0.7 * len(from_data) > 0
    assert "looks like rows that a person corrected" in " ".join(suspected[0]["evidence"])
    assert (suspected[0]["agrees"], "exactly this label" in suspected[0]["evidence"][-1]) == (True, True)
    assert suspected[0]["suggested"] == truth[suspected[0]["row"] - 1]
