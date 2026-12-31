"""The web application: a small JSON API and the pages that use it."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, FastAPI, File, Form, Query, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, evalset
from . import review as review_of
from .apps import Apps
from .config import Settings, get_settings
from .db import Run, Store, Trail, Version
from .errors import TrailError
from .evalset import Plan
from .jobs import Jobs
from .pipeline import DAMAGES, USABLE, Damage, Pipeline, get
from .practice import Practice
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


class ManyReviewsIn(In):
    version_id: str
    rows: dict[int, str] = Field(min_length=1, max_length=1000)


class ReviewIn(In):
    version_id: str
    row: int = Field(ge=1)
    right: str = Field(min_length=1, max_length=2000)
    note: str = Field("", max_length=1000)


class AskedIn(BaseModel):
    input: str = Field(max_length=1_000_000)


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
    name, data = await _content(file, line)
    return {"id": await run_in_threadpool(line.upload, name, data)}  # reading a large file takes seconds


@api.get("/trails/{trail_id}")
def trail(trail_id: str, line: Line) -> dict[str, Any]:
    with line.store.session() as session:
        return trail_view(line, session, get(session, Trail, trail_id, "This trail"), full=True)


@api.delete("/trails/{trail_id}", status_code=204)
def forget(trail_id: str, line: Line, work: Work, request: Request) -> None:
    """Forget the record and its files here. What DataSentinel and AgentOps have stored stays there."""
    with work.alone(trail_id, "Forgetting this dataset"):
        line.forget(trail_id)
    request.app.state.practice.forget(trail_id)


@api.put("/trails/{trail_id}/plan", status_code=202)
def set_plan(trail_id: str, body: PlanIn, line: Line, work: Work) -> dict[str, bool]:
    """Say how rows become questions, then check every version under rules that follow from it."""
    plan, rules = Plan(**body.model_dump(exclude={"rules"})), [r.model_dump() for r in body.rules]
    work.start(
        trail_id,
        "DataSentinel checks version 1",
        lambda say, _: line.check_all(trail_id, say),
        first=lambda: line.set_plan(trail_id, plan, rules),
    )
    return {"started": True}


def _resume(line: Pipeline, run_id: str, say: Callable[[str], None], _: Any) -> None:
    line.finish_run(run_id, say)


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
        lambda say, _: _quiet(line.check(version_id, mode)),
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
    copy: str = work.start(
        _trail_of(line, version_id),
        "DataSentinel checks the damaged copy",
        lambda say, made: _quiet(line.check(made, "copy")),
        first=lambda: line.damage(version_id, body.kind),
    )
    return {"version_id": copy}


@api.post("/trails/{trail_id}/versions", status_code=202)
def add_listed(trail_id: str, body: FileIn, line: Line, work: Work) -> dict[str, bool]:
    """Bring in another file that the publisher lists, for example the current one, as a new version."""

    def run(say: Callable[[str], None], _: Any) -> None:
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

    def bring() -> tuple[str, str]:
        version = line.add_file(trail_id, None, content)
        with line.store.session() as session:
            known = get(session, Version, version, "This version")
            return version, f"v{known.number}" if known.verdict else ""

    def check(say: Callable[[str], None], made: tuple[str, str]) -> None:
        if not made[1]:  # the same rows are the same version, and its verdict stands
            line.check(made[0], "copy" if exact_copy else "correction")

    version, same = await run_in_threadpool(
        lambda: work.start(trail_id, "DataSentinel checks the upload", check, first=bring)
    )
    return {"version_id": version} | ({"same_as": same} if same else {})


@api.post("/trails/{trail_id}/reviews", status_code=204)
def review(trail_id: str, body: ReviewIn, line: Line) -> None:
    """A person says what the right label of a row is."""
    line.review(trail_id, body.version_id, body.row, body.right, body.note)


@api.post("/trails/{trail_id}/reviews/many", status_code=204)
def review_many(trail_id: str, body: ManyReviewsIn, line: Line) -> None:
    """The same for up to 1,000 rows at once: row number and right label."""
    line.review_many(trail_id, body.version_id, body.rows)


@api.delete("/trails/{trail_id}/reviews/{version_id}/{row}", status_code=204)
def take_back(trail_id: str, version_id: str, row: int, line: Line) -> None:
    """Undo what was said about one row."""
    line.unreview(trail_id, version_id, row)


@api.get("/versions/{version_id}/review")
def review_queue(
    version_id: str,
    line: Line,
    kind: review_of.Queue = "suspects",
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 25,
    unsettled: bool = False,
) -> dict[str, Any]:
    """Rows to look at: the most doubtful first, or a random sample that tells how many labels are wrong."""
    with line.store.session() as session:
        version = get(session, Version, version_id, "This version")
        trail = get(session, Trail, version.trail_id, "This trail")
        found: dict[str, Any] = review_of.queue(line, session, trail, version, kind, skip, limit, unsettled)
        return found


@api.post("/versions/{version_id}/review/accept")
def accept(version_id: str, line: Line) -> dict[str, int]:
    """Settle all rows that look very much like the corrected ones, with the label that fits them."""
    with line.store.session() as session:
        version = get(session, Version, version_id, "This version")
        trail = get(session, Trail, version.trail_id, "This trail")
        return {"settled": review_of.accept(line, session, trail, version)}


@api.get("/versions/{version_id}/changes")
def changes(version_id: str, line: Line, since: str | None = None) -> dict[str, Any]:
    """What is different from the version it was compared with, or from any other one."""
    with line.store.session() as session:
        version = get(session, Version, version_id, "This version")
        trail = get(session, Trail, version.trail_id, "This trail")
        old = get(session, Version, since, "This version") if since else line.trusted(trail, version)
        if old is None or old.trail_id != trail.id:
            raise TrailError("There is no earlier version to compare with.", code="not_found", status=404)
        return review_of.compare(line, trail, old, version)


@api.post("/trails/{trail_id}/correct", status_code=202)
def correct(trail_id: str, line: Line, work: Work) -> dict[str, str]:
    """Put the reviewed labels right in a new version and check it."""
    version: str = work.start(
        trail_id,
        "DataSentinel checks the correction",
        lambda say, made: _quiet(line.check(made, "correction")),
        first=lambda: line.correct(trail_id),
    )
    return {"version_id": version}


# ---------------------------------------------------------------- evaluate and trace


@api.get("/agents")
def agents(line: Line, request: Request, trail_id: str = "") -> list[dict[str, Any]]:
    """The active agents in AgentOps. With a dataset, those that only know another one are left out."""
    made_for = request.app.state.practice.made_for()
    return [a for a in line.apps.agentops.agents() if not trail_id or made_for.get(a["id"], trail_id) == trail_id]


@api.post("/trails/{trail_id}/agents/free", status_code=201)
def free_agents(trail_id: str, line: Line, request: Request) -> dict[str, list[str]]:
    """Add two free test agents for this dataset to AgentOps. They need no key and no money."""
    with line.store.session() as session:
        trail = get(session, Trail, trail_id, "This trail")
        return {"agents": request.app.state.practice.connect_free(trail)}


@api.post("/trails/{trail_id}/agents/answers", status_code=201)
async def answers_agent(
    trail_id: str,
    line: Line,
    request: Request,
    file: Annotated[UploadFile, File()],
    name: Annotated[str, Form(max_length=40)] = "my answers",
) -> dict[str, Any]:
    """Bring the answers of a model that ran somewhere else, as a table with the columns `row` and `answer`."""
    filename, data = await _content(file, line)

    def connect() -> dict[str, Any]:
        with line.store.session() as session:
            trail = get(session, Trail, trail_id, "This trail")
            made: dict[str, Any] = request.app.state.practice.connect_answers(trail, name, line.read(filename, data))
            return made

    return await run_in_threadpool(connect)


@api.get("/trails/{trail_id}/questions")
def questions(trail_id: str, line: Line, format: Literal["csv", "jsonl"] = "csv") -> Response:
    """The questions of the test set without their answers, to ask a model somewhere else."""
    with line.store.session() as session:
        trail = get(session, Trail, trail_id, "This trail")
        data = line.questions(trail, format)
    kind = "text/csv" if format == "csv" else "application/x-ndjson"
    name = f"questions-{trail_id}.{format}"
    return Response(data, media_type=kind, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@api.post("/versions/{version_id}/runs", status_code=202)
def run(version_id: str, body: RunIn, line: Line, work: Work) -> dict[str, bool]:
    """Pin the approved version as a test set and let agents answer it."""
    with line.store.session() as session:
        version = get(session, Version, version_id, "This version")
        if version.verdict not in USABLE or version.origin == "damaged":
            raise TrailError("Only a version that passed the gate can be used.", code="conflict", status=409)

    def go(say: Callable[[str], None], _: Any) -> None:
        pin = line.pin(version_id)
        run_id = line.start_run(pin, body.agents, body.trials)
        say("AgentOps runs the agents")
        line.finish_run(run_id, say)

    work.start(_trail_of(line, version_id), "AgentOps stores the test set", go)
    return {"started": True}


@api.post("/runs/{run_id}/stop", status_code=202)
def stop(run_id: str, line: Line) -> dict[str, bool]:
    """Stop a run. AgentOps keeps the answers that came in, but nothing of it is counted here."""
    line.stop(run_id)
    return {"stopping": True}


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
        work: Jobs = app.state.jobs
        for trail_id, run_id in work.interrupted:  # AgentOps went on while DataTrail was away
            work.start(trail_id, "AgentOps runs the agents", partial(_resume, line, run_id))
        work.interrupted.clear()
        yield
        work.close()

    app = FastAPI(
        title="DataTrail", version=__version__, lifespan=life, docs_url="/api/docs", openapi_url="/api/openapi.json"
    )
    app.state.pipeline, app.state.jobs, app.state.practice = line, Jobs(store), Practice(line)

    # There is no sign-in, so only this computer may ask, and no website that points its name at it.
    here = {"127.0.0.1", "localhost", "[::1]", urlsplit(settings.public_url).hostname or "localhost", *settings.hosts}
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=sorted(here))

    @app.middleware("http")
    async def guard(request: Request, call: Callable[[Request], Awaitable[Response]]) -> Response:
        # AgentOps calls the test agents, and it does not send our header. They change nothing.
        free = request.url.path.startswith("/practice/")
        if request.method not in {"GET", "HEAD", "OPTIONS"} and GUARD not in request.headers and not free:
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

    @app.post("/practice/{trail_id}/{kind}", include_in_schema=False)
    def practice(trail_id: str, kind: str, body: AskedIn, request: Request) -> dict[str, str]:
        found: Practice = request.app.state.practice
        return {"output": found.answer(trail_id, kind, body.input)}

    app.add_middleware(GZipMiddleware, minimum_size=2000)
    app.include_router(api)
    app.mount("/", StaticFiles(directory=STATIC, html=True), name="pages")
    return app


__all__ = ["Run", "create_app"]
