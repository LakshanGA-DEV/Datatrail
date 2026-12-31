"""The shared record, in a database of its own. The three applications keep theirs."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    create_engine,
    event,
    inspect,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def now() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """SQLite drops the time zone, so it is put back."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.astimezone(UTC).replace(tzinfo=None) if value else None

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.replace(tzinfo=UTC) if value else None


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {dict[str, Any]: JSON, list[Any]: JSON, datetime: UTCDateTime}


class Trail(Base):
    """One dataset and everything that happened to it."""

    __tablename__ = "trails"
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=new_id)
    #: Stable name of the dataset, for example library:vega/seattle-weather.
    dataset_id: Mapped[str] = mapped_column(String(300), unique=True)
    title: Mapped[str] = mapped_column(String(300))
    #: provider, page, licence, notices, DataFindr's id and files. Uploads have only a file name.
    source: Mapped[dict[str, Any]]
    #: label, inputs, key, cases, seed, instruction and extra rules. Empty until a person has confirmed them.
    plan: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    proposal: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    sentinel_dataset: Mapped[str] = mapped_column(String(36), default="")
    sentinel_contract: Mapped[str] = mapped_column(String(36), default="")
    #: What runs now, in words. Empty when nothing does.
    working: Mapped[str] = mapped_column(String(200), default="")
    problem: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=now)
    versions: Mapped[list[Version]] = relationship(order_by="Version.number", cascade="all, delete-orphan")


class Version(Base):
    """Immutable. Changed data is a new version, so a verdict can never move to other rows."""

    __tablename__ = "versions"
    __table_args__ = (UniqueConstraint("trail_id", "sha256"), UniqueConstraint("trail_id", "number"))
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=new_id)
    trail_id: Mapped[str] = mapped_column(ForeignKey("trails.id", ondelete="CASCADE"), index=True)
    number: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64))
    #: found | upload | current | corrected | damaged
    origin: Mapped[str] = mapped_column(String(20))
    note: Mapped[str] = mapped_column(Text, default="")
    source_url: Mapped[str] = mapped_column(Text, default="")
    #: Hash of the file as published, before it became the common format.
    source_sha256: Mapped[str] = mapped_column(String(64), default="")
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("versions.id", ondelete="SET NULL"))
    rows: Mapped[int]
    columns: Mapped[list[Any]]
    sentinel_version: Mapped[str] = mapped_column(String(36), default="")
    analysis_id: Mapped[str] = mapped_column(String(36), default="")
    verdict: Mapped[str] = mapped_column(String(10), default="")  # PASS | WARNING | BLOCK
    quality_score: Mapped[float | None]
    decision_hash: Mapped[str] = mapped_column(String(64), default="")
    checked_at: Mapped[datetime | None]
    #: checks, broken rows per rule, doubted labels and the label check's own test
    gate: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(default=now)
    pins: Mapped[list[Pin]] = relationship(cascade="all, delete-orphan", order_by="Pin.created_at")


class Pin(Base):
    """A version as a test set in AgentOps. This is the bridge."""

    __tablename__ = "pins"
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=new_id)
    version_id: Mapped[str] = mapped_column(ForeignKey("versions.id", ondelete="CASCADE"), index=True)
    agentops_dataset: Mapped[str] = mapped_column(String(32))
    agentops_version: Mapped[str] = mapped_column(String(32))
    content_hash: Mapped[str] = mapped_column(String(64))
    case_rows: Mapped[list[Any]]
    answers: Mapped[list[Any]]
    created_at: Mapped[datetime] = mapped_column(default=now)
    runs: Mapped[list[Run]] = relationship(cascade="all, delete-orphan", order_by="Run.created_at")


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=new_id)
    pin_id: Mapped[str] = mapped_column(ForeignKey("pins.id", ondelete="CASCADE"), index=True)
    benchmark_id: Mapped[str] = mapped_column(String(32), default="")
    agents: Mapped[list[Any]]
    trials: Mapped[int] = mapped_column(default=1)
    seed: Mapped[int] = mapped_column(default=0)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    #: Per agent: passed, total and the 95% range.
    scores: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(default=now)
    finished_at: Mapped[datetime | None]
    cases: Mapped[list[Case]] = relationship(cascade="all, delete-orphan")


class Case(Base):
    """One agent's answer about one row. With several trials, the first failed one."""

    __tablename__ = "cases"
    __table_args__ = (UniqueConstraint("run_id", "agent", "row"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    agent: Mapped[str] = mapped_column(String(160))
    row: Mapped[int]
    label: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text, default="")
    outcome: Mapped[str] = mapped_column(String(10))  # pass | fail | unscored
    error: Mapped[str] = mapped_column(Text, default="")
    agentops_run: Mapped[str] = mapped_column(String(32), default="")
    agentops_number: Mapped[int] = mapped_column(default=0)
    #: How often the question was asked, and how often the answer failed.
    asked: Mapped[int] = mapped_column(default=1, server_default="1")
    missed: Mapped[int] = mapped_column(default=0, server_default="0")


class Review(Base):
    """A person's word on one label. It holds for the same record in every version, wherever its row went."""

    __tablename__ = "reviews"
    __table_args__ = (UniqueConstraint("version_id", "row"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trail_id: Mapped[str] = mapped_column(ForeignKey("trails.id", ondelete="CASCADE"), index=True)
    #: The version that the person looked at.
    version_id: Mapped[str] = mapped_column(ForeignKey("versions.id", ondelete="CASCADE"), index=True)
    row: Mapped[int]
    label: Mapped[str] = mapped_column(Text)
    #: The right label. Equal to `label` when the person confirmed it.
    right: Mapped[str] = mapped_column(Text)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class Store:
    """Database and files of one installation."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        (folder / "versions").mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(f"sqlite:///{folder / 'datatrail.db'}", connect_args={"timeout": 30})

        @event.listens_for(self.engine, "connect")
        def _prepare(connection: Any, _record: Any) -> None:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA journal_mode=WAL")

        Base.metadata.create_all(self.engine)
        self._add_new_columns()
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    def _add_new_columns(self) -> None:
        """A database from an older version gets the columns that came later. Nothing is ever removed."""
        with self.engine.begin() as connection:
            for table in Base.metadata.sorted_tables:
                there = {c["name"] for c in inspect(connection).get_columns(table.name)}
                for column in table.columns:
                    if column.name not in there and column.server_default is not None:
                        kind = column.type.compile(self.engine.dialect)
                        default = column.server_default.arg  # type: ignore[attr-defined]
                        connection.exec_driver_sql(
                            f"ALTER TABLE {table.name} ADD COLUMN {column.name} {kind} NOT NULL DEFAULT '{default}'"
                        )

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self._sessions() as session:
            try:
                yield session
                session.commit()
            except BaseException:
                session.rollback()
                raise

    def put(self, sha256: str, data: bytes) -> None:
        target = self.folder / "versions" / f"{sha256}.csv"
        if not target.exists():
            part = target.with_suffix(f".{new_id()}.part")
            part.write_bytes(data)
            part.replace(target)

    def drop_unused(self, hashes: set[str]) -> None:
        """Remove files that no dataset needs any more."""
        with self.session() as session:
            needed = set(session.scalars(select(Version.sha256).where(Version.sha256.in_(hashes))))
        for sha256 in hashes - needed:
            (self.folder / "versions" / f"{sha256}.csv").unlink(missing_ok=True)

    def get(self, sha256: str) -> bytes:
        return (self.folder / "versions" / f"{sha256}.csv").read_bytes()
