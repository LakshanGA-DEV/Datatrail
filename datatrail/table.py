"""Reads a dataset file into rows of text, and writes one exact file for all three applications.

Every version is stored as the same kind of CSV. Its SHA-256 is the version: two files with the same rows are
one version, whatever they looked like, and a single changed cell makes another one.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
import zlib
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, time
from itertools import islice
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from .errors import TrailError

csv.field_size_limit(10_000_000)
SUPPORTED = "CSV, TSV, Excel (.xlsx), JSON, JSON Lines or Parquet, also inside a gzip or zip file"
READABLE = (".csv", ".tsv", ".tab", ".txt", ".data", ".xlsx", ".xlsm", ".json", ".jsonl", ".ndjson", ".parquet", ".pq")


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
    """All parts of a gzip file, but never more than the limit, however small the file is."""
    out = bytearray()
    while data:
        engine = zlib.decompressobj(wbits=31)
        try:
            out += engine.decompress(data, limit + 1 - len(out))
        except zlib.error as error:
            if out and not data.strip(b"\0"):
                break  # some programs fill the end with zeros
            raise TrailError("The gzip file is damaged.") from error
        if len(out) > limit:
            raise TrailError(f"The unpacked file is larger than {limit // 1_000_000} MB.")
        if not engine.eof:
            raise TrailError("The gzip file is incomplete.")
        data = engine.unused_data
    return bytes(out)


def _open_zip(data: bytes, limit: int) -> tuple[str, bytes]:
    """The one table inside a zip file. With several it would be a guess which one is meant."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            files = [
                f for f in archive.infolist()
                if not f.is_dir() and not f.filename.startswith("__MACOSX") and not Path(f.filename).name.startswith(".")
                and f.filename.lower().endswith(READABLE)
            ]  # fmt: skip
            if len(files) != 1:
                raise TrailError(
                    f"The zip file has {len(files)} tables. Unpack it and choose one." if files
                    else f"The zip file has no table in it. Tables are {SUPPORTED}."
                )  # fmt: skip
            with archive.open(files[0]) as member:
                found = member.read(limit + 1)
    except (zipfile.BadZipFile, zlib.error, RuntimeError, NotImplementedError, EOFError, OSError) as error:
        raise TrailError("The zip file is damaged or has a password.") from error
    if len(found) > limit:
        raise TrailError(f"The unpacked file is larger than {limit // 1_000_000} MB.")
    return files[0].filename, found


def _excel(data: bytes, limit: int, max_rows: int) -> Table:
    """The first sheet, with the values that Excel shows for its formulas."""
    from openpyxl import load_workbook

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(f.file_size for f in archive.infolist()) > limit:
                raise TrailError(f"The unpacked workbook is larger than {limit // 1_000_000} MB.")
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        sheet = book.worksheets[0]
        rows = [[_cell(v) for v in row] for row in islice(sheet.iter_rows(values_only=True), max_rows + 2)]
        book.close()
    except TrailError:
        raise
    except Exception as error:
        raise TrailError("The Excel file is damaged or has a password.") from error
    rows = [row for row in rows if any(row)]
    if len(rows) < 2:
        raise TrailError("The first sheet has no rows below its header.")
    width = max(i for row in rows for i, v in enumerate(row, 1) if v)
    rows = [[*row[:width], *[""] * (width - len(row))] for row in rows]
    return Table(rows[0], rows[1:])


def _text(data: bytes) -> str:
    wide = data[:2] in {b"\xff\xfe", b"\xfe\xff"}  # how Excel writes "Unicode text"
    for encoding in ("utf-16",) if wide else ("utf-8-sig", "cp1252"):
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
    if isinstance(value, datetime) and value.time() == time.min and value.tzinfo is None:
        return value.date().isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _records(items: Any) -> Table:
    if not isinstance(items, list) or not items or not all(isinstance(item, dict) for item in items):
        raise TrailError("The JSON file needs a list of objects, one for each row.")
    columns = list(dict.fromkeys(key for item in items for key in item))
    return Table(columns, [[_cell(item.get(c)) for c in columns] for item in items])


def _delimited(text: str, delimiter: str | None) -> Table:
    if delimiter is None:
        # Parse the start of the file with each sign, because a quoted cell may hold any of them. The right one splits
        # every row like the header, and of those it finds the most columns.
        start = text[:100_000]

        def fits(sign: str) -> tuple[float, int]:
            try:
                lines = [x for x in islice(csv.reader(io.StringIO(start, newline=""), delimiter=sign), 200) if x]
            except csv.Error:
                return 0, 0
            width = len(lines[0]) if lines else 0
            if len(start) < len(text) and len(lines) > 2:
                del lines[-1]  # it may be cut off
            same = sum(len(x) == width for x in lines) / len(lines) if width > 1 else 0
            return round(same, 1), width

        delimiter = max(",;\t|", key=fits)
    try:
        lines = [line for line in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter) if line]
    except csv.Error as error:
        raise TrailError(f"The file cannot be read as a table: {error}.") from error
    if len(lines) < 2:
        raise TrailError("The file has no rows below its header.")
    columns, rows = _named([c.strip() for c in lines[0]]), lines[1:]
    uneven = [i for i, row in enumerate(rows, 1) if len(row) != len(columns)]
    if uneven:
        raise TrailError(
            f"{len(uneven):,} rows do not have {len(columns)} cells like the header, the first is row {uneven[0]:,}."
        )
    return Table(columns, rows)


def _named(columns: list[str]) -> list[str]:
    """Pandas and R write row numbers in a column without a name. It gets one, so that the file can be used."""
    out = list(columns)
    for i, name in enumerate(columns):
        if not name:
            free = f"column_{i + 1}"
            while free in out:
                free += f"_{i + 1}"
            out[i] = free
    return out


def stored(data: bytes) -> Table:
    """A version that `to_csv` wrote. Nothing is guessed here."""
    return _delimited(data.decode(), ",")


def read_table(name: str, data: bytes, *, max_bytes: int, max_rows: int) -> Table:
    if len(data) > max_bytes:
        raise TrailError(f"The file is larger than {max_bytes // 1_000_000} MB.")
    kind = name.lower()
    if kind.endswith(".gz") or data[:2] == b"\x1f\x8b":
        data, kind = _unpack(data, max_bytes * 5), kind.removesuffix(".gz")
    if data[:4] == b"PK\x03\x04" and not kind.endswith((".xlsx", ".xlsm")):
        kind, data = _open_zip(data, max_bytes * 5)
        kind = kind.lower()
    if kind.endswith((".xlsx", ".xlsm")):
        table = _excel(data, max_bytes * 5, max_rows)
    elif kind.endswith((".parquet", ".pq")) or data[:4] == b"PAR1":
        try:
            size = pq.read_metadata(io.BytesIO(data))
            if sum(size.row_group(i).total_byte_size for i in range(size.num_row_groups)) > max_bytes * 20:
                raise TrailError("The unpacked Parquet file is too large.")
            found: Any = pq.read_table(io.BytesIO(data))
        except TrailError:
            raise
        except Exception as error:
            raise TrailError("The Parquet file cannot be read.") from error
        columns = [str(c) for c in found.column_names]
        lists = [found.column(i).to_pylist() for i in range(found.num_columns)]
        table = Table(columns, [[_cell(v) for v in row] for row in zip(*lists, strict=True)])
    elif kind.endswith((".json", ".jsonl", ".ndjson")):
        text = _text(data)
        try:
            lines = kind.endswith((".jsonl", ".ndjson")) or (text.lstrip()[:1] == "{" and "}\n{" in text)
            items = [json.loads(x) for x in text.split("\n") if x.strip()] if lines else json.loads(text)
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
    table = Table(_named([c.strip() for c in table.columns]), table.rows)
    if repeated := [c for c, n in Counter(table.columns).items() if n > 1]:
        raise TrailError(f"The column name '{repeated[0]}' is used more than once.")
    return table
