"""Reads a dataset file into rows of text, and writes one exact file for all three applications.

Every version is stored as the same kind of CSV. Its SHA-256 is the version: two files with the same rows are
one version, whatever they looked like, and a single changed cell makes another one.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import zlib
from collections import Counter
from dataclasses import dataclass
from typing import Any

import pyarrow.parquet as pq

from .errors import TrailError

csv.field_size_limit(10_000_000)
SUPPORTED = "CSV, TSV, JSON, JSON Lines or Parquet, also compressed with gzip"


@dataclass(frozen=True)
class Table:
    columns: list[str]
    #: Text exactly as in the file. An empty string is a missing value.
    rows: list[list[str]]

    def column(self, name: str) -> list[str]:
        place = self.columns.index(name)
        return [row[place] for row in self.rows]

    def to_csv(self) -> bytes:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(self.columns)
        # A row of one empty cell would be written as an empty line, which readers skip.
        writer.writerows(row if row != [""] else [" "] for row in self.rows)
        return buffer.getvalue().encode()

    def replace(self, column: str, values: dict[int, str]) -> Table:
        """The same table with other values in one column. Rows are numbered from 1."""
        place = self.columns.index(column)
        rows = [list(row) for row in self.rows]
        for number, value in values.items():
            rows[number - 1][place] = value
        return Table(self.columns, rows)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unpack(data: bytes, limit: int) -> bytes:
    engine = zlib.decompressobj(wbits=31)
    try:
        out = engine.decompress(data, limit + 1)
    except zlib.error as error:
        raise TrailError("The gzip file is damaged.") from error
    if len(out) > limit:
        raise TrailError(f"The unpacked file is larger than {limit // 1_000_000} MB.")
    if not engine.eof:
        raise TrailError("The gzip file is incomplete.")
    return out if not engine.unused_data else gzip.decompress(data)


def _text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _cell(value: Any) -> str:
    if value is None or value != value:  # NaN is not equal to itself
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _records(items: Any) -> Table:
    if not isinstance(items, list) or not items or not all(isinstance(item, dict) for item in items):
        raise TrailError("The JSON file needs a list of objects, one for each row.")
    columns = list(dict.fromkeys(key for item in items for key in item))
    return Table(columns, [[_cell(item.get(c)) for c in columns] for item in items])


def _delimited(text: str, delimiter: str | None) -> Table:
    first = text.split("\n", 1)[0]
    if delimiter is None:
        delimiter = max(",;\t|", key=first.count) if any(first.count(d) for d in ",;\t|") else ","
    try:
        lines = [line for line in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter) if line]
    except csv.Error as error:
        raise TrailError(f"The file cannot be read as a table: {error}.") from error
    if len(lines) < 2:
        raise TrailError("The file has no rows below its header.")
    columns, rows = [c.strip() for c in lines[0]], lines[1:]
    uneven = [i for i, row in enumerate(rows, 1) if len(row) != len(columns)]
    if uneven:
        raise TrailError(
            f"{len(uneven):,} rows do not have {len(columns)} cells like the header, the first is row {uneven[0]:,}."
        )
    return Table(columns, rows)


def read_table(name: str, data: bytes, *, max_bytes: int, max_rows: int) -> Table:
    if len(data) > max_bytes:
        raise TrailError(f"The file is larger than {max_bytes // 1_000_000} MB.")
    kind = name.lower()
    if kind.endswith(".gz") or data[:2] == b"\x1f\x8b":
        data, kind = _unpack(data, max_bytes * 5), kind.removesuffix(".gz")
    if kind.endswith((".parquet", ".pq")) or data[:4] == b"PAR1":
        try:
            found: Any = pq.read_table(io.BytesIO(data))
        except Exception as error:
            raise TrailError("The Parquet file cannot be read.") from error
        columns = [str(c) for c in found.column_names]
        lists = [found.column(i).to_pylist() for i in range(found.num_columns)]
        table = Table(columns, [[_cell(v) for v in row] for row in zip(*lists, strict=True)])
    elif kind.endswith((".json", ".jsonl", ".ndjson")):
        text = _text(data)
        try:
            lines = kind.endswith((".jsonl", ".ndjson")) or (text.lstrip()[:1] == "{" and "}\n{" in text)
            items = [json.loads(x) for x in text.splitlines() if x.strip()] if lines else json.loads(text)
        except json.JSONDecodeError as error:
            raise TrailError(f"The JSON file is not valid at line {error.lineno}.") from error
        table = _records(items)
    elif kind.endswith((".csv", ".tsv", ".tab", ".txt", ".data")) or "." not in kind.rsplit("/", 1)[-1]:
        table = _delimited(_text(data), "\t" if kind.endswith((".tsv", ".tab")) else None)
    else:
        raise TrailError(f"This kind of file is not supported. Use {SUPPORTED}.")
    if not table.rows:
        raise TrailError("The file has no rows.")
    if len(table.rows) > max_rows:
        raise TrailError(f"The file has {len(table.rows):,} rows. The limit is {max_rows:,}.")
    if any(not c for c in table.columns):
        raise TrailError("A column has no name.")
    if repeated := [c for c, n in Counter(table.columns).items() if n > 1]:
        raise TrailError(f"The column name '{repeated[0]}' is used more than once.")
    return table
