"""Faults that an audit found. Each test failed before its repair."""

from __future__ import annotations

import gzip
import threading

import pytest

from datatrail.agent import read_question
from datatrail.apps import DataFindr
from datatrail.errors import AppUnavailable, TrailError
from datatrail.evalset import Plan, guess_key, guess_plan, question
from datatrail.pipeline import match_rows
from datatrail.table import Table, digest, read_table

from .conftest import CURRENT, FILE, spoil, weather

LIMITS = {"max_bytes": 10**7, "max_rows": 10**6}


def read(name: str, data: bytes) -> Table:
    return read_table(name, data, **LIMITS)


# ---------------------------------------------------------------- reading


def test_a_stored_version_is_read_with_the_delimiter_it_was_written_with(lab):
    odd = b'"rain;mm;today;x",cold,sky\n' + b"\n".join(
        b"%d,yes,%s" % (i % 3, b"wet" if i % 3 else b"dry") for i in range(60)
    )
    trail = lab.call("POST", "/trails/upload", 201, files={"file": ("odd.csv", odd)})["id"]
    view = lab.call("GET", f"/trails/{trail}")
    assert [c["name"] for c in view["columns"]] == ["rain;mm;today;x", "cold", "sky"]


def test_a_quoted_delimiter_in_the_header_does_not_count():
    assert read("a.csv", b'"a;b;c;d",e\n1,2\n').columns == ["a;b;c;d", "e"]
    assert read("a.csv", b'x;"a,b,c"\n1;2\n').columns == ["x", "a,b,c"]


def test_text_from_excel_in_utf16_is_read():
    text = "stadt\tlabel\nKöln\tja\nBonn\tnein\n"
    for encoding in ("utf-16", "utf-16-le", "utf-16-be"):
        bom = {"utf-16": b"", "utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}[encoding]
        table = read("a.txt", bom + text.encode(encoding))
        assert (table.columns, table.rows[0]) == (["stadt", "label"], ["Köln", "ja"])


def test_an_index_column_without_a_name_gets_one():
    table = read("a.csv", b",x,y\n0,1,a\n1,2,b\n")
    assert table.columns == ["column_1", "x", "y"]
    assert read("a.csv", b"column_1,,y\n0,1,a\n").columns == ["column_1", "column_2", "y"]
    assert read("a.csv", b"column_2,,y\n0,1,a\n").columns == ["column_2", "column_2_2", "y"]


def test_a_gzip_file_of_several_parts_keeps_the_size_limit():
    parts = gzip.compress(b"x,y\n1,a\n") + gzip.compress(b"2,b\n")
    assert len(read("a.csv.gz", parts).rows) == 2
    bomb = gzip.compress(b"x,y\n1,a\n") + gzip.compress(b"0" * 2_000_000) * 3
    with pytest.raises(TrailError, match="larger than"):
        read_table("a.csv.gz", bomb, max_bytes=1_000_000, max_rows=10)


# ---------------------------------------------------------------- the same record in two versions


def test_long_ids_are_not_rounded_into_each_other():
    ids = [str(1234567890123456780 + i) for i in range(5)]
    old = Table(["id", "x", "y"], [[i, "1", "a"] for i in ids])
    new = Table(["id", "x", "y"], [[i, "1", "a"] for i in reversed(ids)])
    assert match_rows(old, new, Plan("y", ["x"], ["id"])) == {1: 5, 2: 4, 3: 3, 4: 2, 5: 1}


def test_a_leading_zero_makes_another_id():
    table = Table(["id", "x", "y"], [["007", "1", "a"], ["7", "2", "b"], ["1e2", "3", "c"], ["100", "4", "d"]])
    assert match_rows(table, table, Plan("y", ["x"], ["id"])) == {1: 1, 2: 2, 3: 3, 4: 4}


def test_without_a_key_rows_are_found_again_by_their_content():
    old = Table(["x", "z", "y"], [["1", "p", "a"], ["2", "p", "b"], ["2", "p", "a"], ["3", "q", "a"], ["4", "q", "b"]])
    # One row is new, the order changed, and the two rows that look alike cannot be told apart.
    new = Table(
        ["x", "z", "y"],
        [["9", "q", "a"], ["4", "q", "a"], ["3.0", "q", "a"], ["2", "p", "b"], ["2", "p", "b"], ["1", "p", "b"]],
    )
    assert match_rows(old, new, Plan("y", ["x", "z"])) == {1: 6, 4: 3, 5: 2}


# ---------------------------------------------------------------- the first proposal


def test_a_unique_text_is_no_key():
    rows = [
        [f"A long headline number {i}", f"What happened on day {i}", "news" if i % 2 else "sport"] for i in range(50)
    ]
    plan = guess_plan(Table(["title", "text", "topic"], rows), "topic")
    assert (plan.key, plan.inputs) == ([], ["title", "text"])


def test_a_unique_whole_number_is_a_key_only_when_it_looks_like_one():
    rows = [[str(1000 + i * 37 % 911), str(i + 1), "a"] for i in range(80)]
    assert guess_key(Table(["price", "place", "y"], rows), "y") == ["place"]  # counts up without a gap
    assert guess_key(Table(["price", "size", "y"], [[r[0], str(int(r[1]) ** 2), "a"] for r in rows]), "y") == []
    assert guess_key(Table(["customer_id", "size", "y"], rows), "y") == ["customer_id"]
    stamps = [[f"2026-01-{i % 28 + 1:02d} 1{i // 28}:00:00", "x", "a"] for i in range(56)]
    assert guess_key(Table(["time", "x", "y"], stamps), "y") == ["time"]


# ---------------------------------------------------------------- the plan


def test_changed_rules_are_applied_to_every_version(lab):
    text = weather()
    lab.findr.files = {FILE: spoil(text, [1], "snow").encode(), CURRENT: spoil(text, [2, 5, 9], "sun").encode()}
    view = lab.planned()
    lab.call("POST", f"/trails/{view['id']}/versions", 202, json={"url": CURRENT})
    view = lab.done(view["id"])
    rule = {"expression": "if rain_mm > 0 then sky != 'sun'", "blocks": True}
    lab.call("PUT", f"/trails/{view['id']}/plan", 202, json=view["plan"] | {"rules": [rule]})
    checked = lab.done(view["id"])["versions"]
    assert all(any(r["rule"] == "own.1" for r in v["gate"]["broken"]) == (v["verdict"] == "BLOCK") for v in checked)
    assert checked[1]["verdict"] == "BLOCK"


def test_another_label_column_makes_old_reviews_worthless(lab):
    view = lab.planned()
    body = {"version_id": view["versions"][0]["id"], "row": 1, "right": "snow"}
    lab.call("POST", f"/trails/{view['id']}/reviews", 204, json=body)
    assert lab.call("GET", f"/trails/{view['id']}")["reviews"] == 1
    plan = view["plan"] | {"label": "cold", "inputs": ["rain_mm", "sky"]}
    lab.call("PUT", f"/trails/{view['id']}/plan", 202, json=plan)
    assert lab.done(view["id"])["reviews"] == 0


def test_the_label_cannot_name_the_row(lab):
    trail = lab.adopt()
    plan = {"label": "sky", "inputs": ["cold"], "key": ["sky"]}
    assert "name a row" in lab.call("PUT", f"/trails/{trail}/plan", 400, json=plan)["error"]["message"]


# ---------------------------------------------------------------- work in the background


@pytest.fixture
def slow(lab):
    """A dataset that is being worked on until the test lets go."""
    view, gate = lab.planned(), threading.Event()
    analyse = lab.sentinel.analyse
    lab.sentinel.analyse = lambda *a: (gate.wait(5), analyse(*a))[1]
    lab.call("POST", f"/versions/{view['versions'][0]['id']}/check", 202)
    yield view
    gate.set()
    lab.done(view["id"])


def test_a_busy_dataset_gets_no_half_made_versions(lab, slow):
    first = slow["versions"][0]["id"]
    lab.call("POST", f"/versions/{first}/damage", 409, json={"kind": "swap"})
    files = {"file": ("new.csv", spoil(weather(), [3], "snow").encode())}
    lab.call("POST", f"/trails/{slow['id']}/versions/upload", 409, files=files)
    assert len(lab.call("GET", f"/trails/{slow['id']}")["versions"]) == 1


def test_a_busy_dataset_cannot_be_forgotten_or_replanned(lab, slow):
    lab.call("DELETE", f"/trails/{slow['id']}", 409)
    lab.call("PUT", f"/trails/{slow['id']}/plan", 409, json=slow["plan"] | {"cases": 7})
    assert lab.call("GET", f"/trails/{slow['id']}")["plan"]["cases"] == 100


def test_forgetting_removes_the_files_too(lab):
    view = lab.planned()
    lab.call("POST", f"/versions/{view['versions'][0]['id']}/damage", 202, json={"kind": "swap"})
    lab.done(view["id"])
    other = lab.call("POST", "/trails/upload", 201, files={"file": ("w.csv", weather().encode())})["id"]
    files = lab.settings.data_dir / "versions"
    assert len(list(files.iterdir())) == 2
    lab.call("DELETE", f"/trails/{view['id']}", 204)
    # The upload has the same rows as the first version, so that file is still needed.
    assert [f.stem for f in files.iterdir()] == [lab.call("GET", f"/trails/{other}")["versions"][0]["sha256"]]
    lab.call("DELETE", f"/trails/{other}", 204)
    assert not list(files.iterdir())


def test_a_dataset_that_does_not_exist_is_not_called_busy(lab):
    lab.call("POST", "/trails/nothing/versions", 404, json={"url": FILE})


def test_a_long_run_is_waited_for_as_long_as_it_moves():
    app = DataFindr("http://x", patience=0.15, poll=0.02)
    states = iter([{"done": n} for n in range(30)])
    assert app.wait(lambda: next(states), lambda s: s["done"] == 25, "It")["done"] == 25
    with pytest.raises(AppUnavailable, match="no progress for"):
        app.wait(lambda: {"done": 1}, lambda s: False, "It")


def test_a_link_that_cannot_be_stored_does_not_spoil_a_finished_run(lab):
    view = lab.planned()

    def refuse(*_):
        raise AppUnavailable("DataSentinel", "no")

    lab.sentinel.link = refuse
    assert lab.run(view)["headline"] == "No case failed."


def test_two_agents_with_the_same_name_are_kept_apart(lab):
    plain = lab.ops.agents
    lab.ops.agents = lambda: [a | {"name": "same"} for a in plain()]
    trace = lab.run(lab.planned(), "good", "wet")
    assert len(trace["outcomes"]) == 2


# ---------------------------------------------------------------- speed and test agents


def test_the_page_can_ask_often_without_reading_the_file_again(lab, monkeypatch):
    view, asked = lab.planned(), []
    real = lab.app.state.pipeline.store.get
    monkeypatch.setattr(lab.app.state.pipeline.store, "get", lambda sha: asked.append(sha) or real(sha))
    for _ in range(5):
        lab.call("GET", f"/trails/{view['id']}")
    assert len(asked) <= 1


def test_uploading_does_not_stop_the_server(lab, monkeypatch):
    line = lab.app.state.pipeline
    seen = []
    monkeypatch.setattr(line, "upload", lambda *a: seen.append(threading.current_thread().name) or "x")
    lab.call("POST", "/trails/upload", 201, files={"file": ("w.csv", b"a,b\n1,2\n")})
    assert "AnyIO worker" in seen[0]


def test_test_agents_read_questions_with_blank_lines():
    plan = Plan("y", ["note", "size"], instruction="Two parts.\n\nThe second: decide.")
    text = question(plan, {"note": "first line\n\nsecond: line", "size": "3", "y": "a"}, ["a", "b"])
    assert read_question(text, plan.inputs) == {"note": "first line\n\nsecond: line", "size": "3"}


def test_the_hash_is_the_same_before_and_after_storing(lab):
    trail = lab.adopt()
    version = lab.call("GET", f"/trails/{trail}")["versions"][0]
    data = lab.http.get(f"/api/versions/{version['id']}/file").content
    assert digest(data) == version["sha256"]
