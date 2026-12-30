"""The web application: a small JSON API and the pages that use it."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, FastAPI, File, Form, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, evalset
from .apps import Apps
from .config import Settings, get_settings
from .db import Run, Store, Trail, Version
from .errors import TrailError
from .evalset import Plan
from .jobs import Jobs
from .pipeline import DAMAGES, USABLE, Damage, Pipeline, get
from .views import report_markdown, trail_view

STATIC = Path(__file__).parent / "static"
#: Another website cannot send this header without permission, which it does not get.
GUARD = "x-datatrail"


class In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SearchIn(In):
    title: str = Field(min_length=3, max_length=300)


class AdoptIn(In):
    datafindr_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class RuleIn(In):
    expression: str = Field(min_length=1, max_length=500)
    blocks: bool = False


class PlanIn(In):
    label: str = Field(max_length=300)
    inputs: list[str] = Field(min_length=1, max_length=200)
    key: list[str] = Field(default_factory=list, max_length=5)
    cases: int = Field(200, ge=1, le=evalset.MAX_CASES)
    seed: int = Field(0, ge=0, le=2**31 - 1)
    instruction: str = Field("", max_length=2000)
    rules: list[RuleIn] = Field(default_factory=list, max_length=50)


class DamageIn(In):
    kind: Damage


class FileIn(In):
    url: str = Field(max_length=2000)


class RunIn(In):
    agents: list[str] = Field(min_length=1, max_length=12)
    trials: int = Field(1, ge=1, le=20)


class ReviewIn(In):
    version_id: str
    row: int = Field(ge=1)
    right: str = Field(min_length=1, max_length=2000)
    note: str = Field("", max_length=1000)


def pipeline(request: Request) -> Pipeline:
    found: Pipeline = request.app.state.pipeline
    return found


def jobs(request: Request) -> Jobs:
    found: Jobs = request.app.state.jobs
    return found


Line = Annotated[Pipeline, Depends(pipeline)]
Work = Annotated[Jobs, Depends(jobs)]
api = APIRouter(prefix="/api")


@api.get("/health")
def health(line: Line) -> dict[str, Any]:
    """Whether DataTrail reaches the three applications, and what is wrong if not."""
    apps = line.apps.health()
    return {"version": __version__, "ready": all(a["ok"] for a in apps.values()), "apps": apps}


# ---------------------------------------------------------------- find


@api.post("/searches", status_code=202)
def search(body: SearchIn, line: Line) -> dict[str, Any]:
    return {"id": line.apps.datafindr.search(body.title)["id"]}


@api.get("/searches/{search_id}")
def search_state(search_id: str, line: Line) -> dict[str, Any]:
    state = line.apps.datafindr.search_state(search_id)
    out: dict[str, Any] = {"id": search_id, "status": state["status"], "results": []}
    if state["status"] == "completed":
        for found in line.apps.datafindr.results(search_id):
            d, e = found["dataset"], found["evaluation"]
            out["results"].append(
                {
                    "rank": found["rank"],
                    "datafindr_id": d["id"],
                    "name": d["name"],
                    "provider": d["provider_label"],
                    "page": d["url"],
                    "rows": d["rows"],
                    "columns": d["feature_count"],
                    "licence": (d.get("license") or {}).get("name") or "Not stated",
                    "direct": d["access"] == "direct",
                    "access_note": d.get("access_note"),
                    "notices": d.get("notices") or [],
                    "score": round(100 * e["overall"]),
                    "parts": [
                        {
                            "label": p["label"],
                            "score": None if p["score"] is None else round(100 * p["score"]),
                            "weight": p["weight"],
                        }
                        for p in e["dimensions"]
                    ],
                    "summary": found["explanation"]["summary"],
                }
            )
    return out


# ---------------------------------------------------------------- trails


@api.get("/trails")
def trails(line: Line) -> list[dict[str, Any]]:
    with line.store.session() as session:
        found = session.scalars(select(Trail).order_by(Trail.created_at.desc()))
        return [trail_view(line, session, t, full=False) for t in found]


@api.post("/trails", status_code=201)
def adopt(body: AdoptIn, line: Line) -> dict[str, str]:
    return {"id": line.adopt(body.datafindr_id)}


async def _content(file: UploadFile, line: Pipeline) -> tuple[str, bytes]:
    limit = line.settings.max_file_mb * 1_000_000
    return file.filename or "table.csv", await file.read(limit + 1)


@api.post("/trails/upload", status_code=201)
async def upload(line: Line, file: Annotated[UploadFile, File()]) -> dict[str, str]:
    return {"id": line.upload(*await _content(file, line))}


@api.get("/trails/{trail_id}")
def trail(trail_id: str, line: Line) -> dict[str, Any]:
    with line.store.session() as session:
        return trail_view(line, session, get(session, Trail, trail_id, "This trail"), full=True)


@api.delete("/trails/{trail_id}", status_code=204)
def forget(trail_id: str, line: Line) -> None:
    """Forget the record here. What DataSentinel and AgentOps have stored stays there."""
    with line.store.session() as session:
        session.delete(get(session, Trail, trail_id, "This trail"))


@api.put("/trails/{trail_id}/plan", status_code=202)
def set_plan(trail_id: str, body: PlanIn, line: Line, work: Work) -> dict[str, bool]:
    """Say how rows become questions, then check the first version under rules that follow from it."""
    plan = Plan(**body.model_dump(exclude={"rules"}))
    line.set_plan(trail_id, plan, [r.model_dump() for r in body.rules])
    with line.store.session() as session:
        first = get(session, Trail, trail_id, "This trail").versions[0].id
    work.start(trail_id, "DataSentinel checks version 1", lambda say: _quiet(line.check(first)))
    return {"started": True}


def _quiet(_: Any) -> None:
    return None


def _trail_of(line: Pipeline, version_id: str) -> str:
    with line.store.session() as session:
        found: str = get(session, Version, version_id, "This version").trail_id
        return found


@api.post("/versions/{version_id}/check", status_code=202)
def check(version_id: str, line: Line, work: Work) -> dict[str, bool]:
    with line.store.session() as session:
        version = get(session, Version, version_id, "This version")
        mode, number = version.gate.get("mode", "first"), version.number
    work.start(
        _trail_of(line, version_id),
        f"DataSentinel checks version {number}",
        lambda say: _quiet(line.check(version_id, mode)),
    )
    return {"started": True}


@api.get("/versions/{version_id}/file")
def version_file(version_id: str, line: Line) -> Response:
    """The rows of a version, byte for byte what its SHA-256 stands for."""
    with line.store.session() as session:
        version = get(session, Version, version_id, "This version")
        data, name = line.store.get(version.sha256), f"v{version.number}-{version.sha256[:12]}.csv"
    return Response(data, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@api.post("/versions/{version_id}/damage", status_code=202)
def damage(version_id: str, body: DamageIn, line: Line, work: Work) -> dict[str, str]:
    """Make a copy that is wrong on purpose and send it to the gate."""
    copy = line.damage(version_id, body.kind)
    work.start(
        _trail_of(line, version_id),
        "DataSentinel checks the damaged copy",
        lambda say: _quiet(line.check(copy, "copy")),
    )
    return {"version_id": copy}


@api.post("/trails/{trail_id}/versions", status_code=202)
def add_listed(trail_id: str, body: FileIn, line: Line, work: Work) -> dict[str, bool]:
    """Bring in another file that the publisher lists, for example the current one, as a new version."""

    def run(say: Callable[[str], None]) -> None:
        version = line.add_file(trail_id, body.url, None)
        say("DataSentinel checks the new version")
        line.check(version, "correction")

    work.start(trail_id, "DataFindr reads the file", run)
    return {"started": True}


@api.post("/trails/{trail_id}/versions/upload", status_code=202)
async def add_upload(
    trail_id: str,
    line: Line,
    work: Work,
    file: Annotated[UploadFile, File()],
    exact_copy: Annotated[bool, Form()] = False,
) -> dict[str, str]:
    """A file from this computer: a corrected version, or a copy that should be exactly the trusted one."""
    content = await _content(file, line)
    version = line.add_file(trail_id, None, content)
    with line.store.session() as session:
        known = get(session, Version, version, "This version")
        if known.verdict:  # the same rows are the same version, and its verdict stands
            return {"version_id": version, "same_as": f"v{known.number}"}
    work.start(
        trail_id,
        "DataSentinel checks the upload",
        lambda say: _quiet(line.check(version, "copy" if exact_copy else "correction")),
    )
    return {"version_id": version}


@api.post("/trails/{trail_id}/reviews", status_code=204)
def review(trail_id: str, body: ReviewIn, line: Line) -> None:
    """A person says what the right label of a row is."""
    line.review(trail_id, body.version_id, body.row, body.right, body.note)


@api.post("/trails/{trail_id}/correct", status_code=202)
def correct(trail_id: str, line: Line, work: Work) -> dict[str, str]:
    """Put the reviewed labels right in a new version and check it."""
    version = line.correct(trail_id)
    work.start(trail_id, "DataSentinel checks the correction", lambda say: _quiet(line.check(version, "correction")))
    return {"version_id": version}


# ---------------------------------------------------------------- evaluate and trace


@api.get("/agents")
def agents(line: Line) -> list[dict[str, Any]]:
    return line.apps.agentops.agents()


@api.post("/versions/{version_id}/runs", status_code=202)
def run(version_id: str, body: RunIn, line: Line, work: Work) -> dict[str, bool]:
    """Pin the approved version as a test set and let agents answer it."""
    with line.store.session() as session:
        version = get(session, Version, version_id, "This version")
        if version.verdict not in USABLE or version.origin == "damaged":
            raise TrailError("Only a version that passed the gate can be used.", code="conflict", status=409)

    def go(say: Callable[[str], None]) -> None:
        pin = line.pin(version_id)
        run_id = line.start_run(pin, body.agents, body.trials)
        say("AgentOps runs the agents")
        line.finish_run(run_id)

    work.start(_trail_of(line, version_id), "AgentOps stores the test set", go)
    return {"started": True}


@api.get("/runs/{run_id}/trace")
def trace(run_id: str, line: Line) -> dict[str, Any]:
    return line.trace(run_id)


@api.get("/trails/{trail_id}/record")
def record(trail_id: str, line: Line, format: str = "json") -> Response:
    """The shared record as a file: every version with its hash and verdict, every run and every failure."""
    with line.store.session() as session:
        found = get(session, Trail, trail_id, "This trail")
        view = trail_view(line, session, found, full=True)
        done = [r.id for v in found.versions for p in v.pins for r in p.runs if r.status == "completed"]
    traces = [line.trace(r) for r in done]
    name = f"datatrail-{trail_id}"
    if format == "md":
        text = report_markdown(view, traces)
        return PlainTextResponse(
            text, headers={"Content-Disposition": f'attachment; filename="{name}.md"'}, media_type="text/markdown"
        )
    body = json.dumps({"trail": view, "traces": traces}, indent=2, default=str, ensure_ascii=False)
    return Response(
        body, media_type="application/json", headers={"Content-Disposition": f'attachment; filename="{name}.json"'}
    )


@api.get("/options")
def options() -> dict[str, Any]:
    return {"damages": DAMAGES, "max_cases": evalset.MAX_CASES}


# ---------------------------------------------------------------- application


def create_app(
    settings: Settings | None = None, apps: Apps | None = None, web: httpx.BaseTransport | None = None
) -> FastAPI:
    settings = settings or get_settings()
    store = Store(settings.data_dir)
    line = Pipeline(settings, store, apps or Apps.connect(settings), web=web)

    @asynccontextmanager
    async def life(app: FastAPI) -> AsyncIterator[None]:
        yield
        app.state.jobs.close()

    app = FastAPI(
        title="DataTrail", version=__version__, lifespan=life, docs_url="/api/docs", openapi_url="/api/openapi.json"
    )
    app.state.pipeline, app.state.jobs = line, Jobs(store)

    # There is no sign-in, so only this computer may ask, and no website that points its name at it.
    here = {"127.0.0.1", "localhost", "[::1]", urlsplit(settings.public_url).hostname or "localhost", *settings.hosts}
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=sorted(here))

    @app.middleware("http")
    async def guard(request: Request, call: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.method not in {"GET", "HEAD", "OPTIONS"} and GUARD not in request.headers:
            return JSONResponse({"error": {"code": "guard", "message": f"Missing request header {GUARD}."}}, 403)
        answer = await call(request)
        answer.headers["X-Content-Type-Options"] = "nosniff"
        answer.headers["X-Frame-Options"] = "DENY"
        answer.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith("/api/docs"):
            answer.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'self'"
            )
        return answer

    @app.exception_handler(TrailError)
    async def refused(_: Request, error: TrailError) -> JSONResponse:
        return JSONResponse({"error": {"code": error.code, "message": error.message}}, error.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        first = error.errors()[0]
        where = ".".join(str(p) for p in first["loc"] if p != "body")
        return JSONResponse({"error": {"code": "invalid", "message": f"{where}: {first['msg']}"}}, 422)

    app.include_router(api)
    app.mount("/", StaticFiles(directory=STATIC, html=True), name="pages")
    return app


__all__ = ["Run", "create_app"]
