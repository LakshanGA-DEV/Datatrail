"""Problems that a person can act on. The message is shown as it is."""

from __future__ import annotations


class TrailError(Exception):
    def __init__(self, message: str, *, code: str = "bad_request", status: int = 400) -> None:
        super().__init__(message)
        self.message, self.code, self.status = message, code, status


class AppUnavailable(TrailError):
    """One of the three applications did not answer, or refused."""

    def __init__(self, app: str, message: str, *, status: int = 502) -> None:
        super().__init__(f"{app}: {message}", code="app_unavailable", status=status)
        self.app = app


def not_found(what: str) -> TrailError:
    return TrailError(f"{what} does not exist.", code="not_found", status=404)


def conflict(message: str) -> TrailError:
    return TrailError(message, code="conflict", status=409)
