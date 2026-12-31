from __future__ import annotations

import csv
import gzip
import io
import json
import zipfile
from datetime import datetime
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from openpyxl import Workbook

from datatrail.errors import TrailError
from datatrail.table import Table, digest, read_table


def read(name: str, data: bytes) -> Table:
    return read_table(name, data, max_bytes=10**6, max_rows=1000)


LIMITS = {"max_bytes": 1_000_000, "max_rows": 1000}
ROWS = Table(["id", "text"], [["1", "a, b"], ["2", ""], ["3", 'say "x"\nnow']])


def test_the_same_rows_are_one_version_in_every_format():
    buffer = io.BytesIO()
    pq.write_table(pa.table({"id": [1, 2, 3], "text": ["a, b", None, 'say "x"\nnow']}), buffer)
    items = [{"id": i, "text": t or None} for i, (_, t) in zip((1, 2, 3), ROWS.rows, strict=True)]
    tabs = io.StringIO()
    csv.writer(tabs, delimiter="\t").writerows([ROWS.columns, *ROWS.rows])
    files = {
        "a.csv": ROWS.to_csv(),
        "bom.csv": b"\xef\xbb\xbf" + ROWS.to_csv(),
        "a.csv.gz": gzip.compress(ROWS.to_csv()),
        "a.tsv": tabs.getvalue().encode(),
        "a.json": json.dumps(items).encode(),
        "a.jsonl": "\n".join(json.dumps(i) for i in items).encode(),
        "a.parquet": buffer.getvalue(),
    }
    found = {name: digest(read_table(name, data, **LIMITS).to_csv()) for name, data in files.items()}
    assert len(set(found.values())) == 1, found


def test_one_changed_cell_is_another_version():
    assert digest(ROWS.replace("text", {2: "x"}).to_csv()) != digest(ROWS.to_csv())
    assert ROWS.rows[1] == ["2", ""], "the original must not change"


@pytest.mark.parametrize(
    ("name", "data", "said"),
    [
        ("a.csv", b"a,b\n1,2,3\n", "do not have 2 cells"),
        ("a.csv", b"a,a\n1,2\n", "more than once"),
        ("a.csv", b"a,b\n", "no rows"),
        ("a.json", b'{"a": 1}', "list of objects"),
        ("a.json", b"[{", "not valid"),
        ("a.csv.gz", b"\x1f\x8bbroken", "damaged"),
        ("a.csv.gz", gzip.compress(b"a\n1\n")[:-6], "incomplete"),
        ("a.exe", b"MZ", "not supported"),
        ("a.parquet", b"PAR1xxxx", "cannot be read"),
        ("a.csv", b"x" * 1_000_001, "larger than"),
        ("a.csv", b"a\n" + b"1\n" * 1001, "limit is 1,000"),
        ("bomb.csv.gz", gzip.compress(b"0" * 6_000_000), "unpacked file is larger"),
    ],
)
def test_files_that_cannot_be_used_say_why(name, data, said):
    with pytest.raises(TrailError, match=said):
        read_table(name, data, **LIMITS)


cell = st.text(st.characters(exclude_categories=["Cs"], exclude_characters="\x00\r"), max_size=12)


@settings(max_examples=150)
@given(st.lists(st.tuples(cell, cell), min_size=1, max_size=8))
def test_writing_and_reading_keeps_every_cell(rows):
    table = Table(["a", "b"], [list(r) for r in rows])
    assert read_table("t.csv", table.to_csv(), **LIMITS) == table


def workbook(rows: list[list[Any]], extra: bool = False) -> bytes:
    book, out = Workbook(), io.BytesIO()
    for row in rows:
        book.active.append(row)
    if extra:
        book.create_sheet("Notes").append(["not", "this"])
    book.save(out)
    return out.getvalue()


def test_an_excel_file_is_read_like_the_table_it_shows():
    data = workbook([["day", "rain", "sky", None], [datetime(2024, 1, 2), 0.5, "sun"], [], [None, 7, "NA"]], extra=True)
    table = read("w.xlsx", data)
    assert table.columns == ["day", "rain", "sky"]
    assert table.rows == [["2024-01-02", "0.5", "sun"], ["", "7", "NA"]]
    with pytest.raises(TrailError, match="damaged"):
        read("w.xlsx", b"PK\x03\x04 nothing")
    with pytest.raises(TrailError, match="no rows"):
        read("w.xlsx", workbook([["only", "a header"]]))


def zipped(**files: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name.replace("__", "."), content)
    return out.getvalue()


def test_the_one_table_in_a_zip_file_is_found():
    assert read("a.zip", zipped(a__csv=b"a,b\n1,2\n", readme__md=b"# hi")).rows == [["1", "2"]]
    with pytest.raises(TrailError, match="2 tables"):
        read("a.zip", zipped(a__csv=b"a,b\n1,2\n", b__csv=b"a,b\n1,2\n"))
    with pytest.raises(TrailError, match="no table"):
        read("a.zip", zipped(readme__md=b"# hi"))
    with pytest.raises(TrailError, match="larger"):
        read_table("a.zip", zipped(a__csv=b"a,b\n" + b"1,2\n" * 5000), max_bytes=2000, max_rows=10**6)


def test_a_line_separator_inside_json_text_does_not_end_the_line():
    assert read("a.jsonl", '{"a": "x\u2028y", "b": 1}\n{"a": "z", "b": 2}\n'.encode()).rows[0] == ["x\u2028y", "1"]
