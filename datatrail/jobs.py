"""Long steps run in the background, one at a time for each trail."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import update

from .db import Run, Store, Trail, now
from .errors import TrailError, conflict

log = logging.getLogger("datatrail")


class Jobs:
    def __init__(self, store: Store, workers: int = 3) -> None:
        self.store, self.pool = store, ThreadPoolExecutor(workers, thread_name_prefix="trail")
        with store.session() as session:  # whatever ran when the program stopped is over
            session.execute(
                update(Trail)
                .where(Trail.working != "")
                .values(working="", problem="DataTrail was restarted. Start again.")
            )
            session.execute(
                update(Run).where(Run.status.in_(["queued", "running"])).values(status="failed", finished_at=now())
            )

    def say(self, trail_id: str, what: str) -> None:
        with self.store.session() as session:
            session.execute(update(Trail).where(Trail.id == trail_id).values(working=what))

    def start(self, trail_id: str, what: str, work: Callable[[Callable[[str], None]], None]) -> None:
        with self.store.session() as session:
            taken = session.execute(
                update(Trail).where(Trail.id == trail_id, Trail.working == "").values(working=what, problem="")
            )
            if not taken.rowcount:  # type: ignore[attr-defined]
                raise conflict("Something is still running for this dataset. Wait until it has finished.")
        self.pool.submit(self._run, trail_id, work)

    def _run(self, trail_id: str, work: Callable[[Callable[[str], None]], None]) -> None:
        problem = ""
        try:
            work(lambda what: self.say(trail_id, what))
        except TrailError as error:
            problem = error.message
        except Exception:
            log.exception("a step failed")
            problem = "Something went wrong. The log of DataTrail has the details."
        with self.store.session() as session:
            session.execute(update(Trail).where(Trail.id == trail_id).values(working="", problem=problem))

    def close(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)
