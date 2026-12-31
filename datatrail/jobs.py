"""Long steps run in the background, one at a time for each trail."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

from sqlalchemy import select, update

from .db import Pin, Run, Store, Trail, Version, now
from .errors import TrailError, conflict, not_found

log = logging.getLogger("datatrail")
Say = Callable[[str], None]


class Jobs:
    def __init__(self, store: Store, workers: int = 4) -> None:
        self.store, self.pool = store, ThreadPoolExecutor(workers, thread_name_prefix="trail")
        #: Runs that AgentOps may still be working on: trail id, run id.
        self.interrupted: list[tuple[str, str]] = []
        with store.session() as session:
            session.execute(
                update(Trail)
                .where(Trail.working != "")
                .values(working="", problem="DataTrail was restarted. Start again.")
            )
            waiting = (
                select(Version.trail_id, Run)
                .join(Pin, Pin.id == Run.pin_id)
                .join(Version, Version.id == Pin.version_id)
                .where(Run.status.in_(["queued", "running"]))
            )
            for trail_id, run in session.execute(waiting):
                if run.benchmark_id:
                    self.interrupted.append((trail_id, run.id))
                else:
                    run.status, run.finished_at = "failed", now()

    def _set(self, trail_id: str, **values: str) -> None:
        with self.store.session() as session:
            session.execute(update(Trail).where(Trail.id == trail_id).values(**values))

    def begin(self, trail_id: str, what: str) -> None:
        """Take the dataset, so that nobody else changes it."""
        with self.store.session() as session:
            if session.get(Trail, trail_id) is None:
                raise not_found("This trail")
            taken = session.execute(
                update(Trail).where(Trail.id == trail_id, Trail.working == "").values(working=what, problem="")
            )
            if not taken.rowcount:  # type: ignore[attr-defined]
                raise conflict("Something is still running for this dataset. Wait until it has finished.")

    @contextmanager
    def alone(self, trail_id: str, what: str) -> Iterator[None]:
        """For a short step: nothing else runs for this dataset until it is done."""
        self.begin(trail_id, what)
        try:
            yield
        finally:
            self._set(trail_id, working="")

    def start(
        self, trail_id: str, what: str, work: Callable[[Say, Any], None], first: Callable[[], Any] | None = None
    ) -> Any:
        """``first`` runs at once and its result goes to ``work``. When it fails, or something else is running,
        nothing half-made stays behind."""
        self.begin(trail_id, what)
        try:
            made = first() if first else None
            self.pool.submit(self._run, trail_id, work, made)
        except BaseException:
            self._set(trail_id, working="")
            raise
        return made

    def _run(self, trail_id: str, work: Callable[[Say, Any], None], made: Any) -> None:
        problem = ""
        try:
            work(lambda what: self._set(trail_id, working=what[:200]), made)
        except TrailError as error:
            problem = error.message
        except Exception:
            log.exception("a step failed")
            problem = "Something went wrong. The log of DataTrail has the details."
        self._set(trail_id, working="", problem=problem)

    def close(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)
