"""datatrail setup | serve | check | agent"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from .config import Settings, get_settings
from .db import Store, Trail
from .pipeline import Pipeline

PROJECT = "DataTrail"
SCOPES = ["agents", "datasets", "read", "run"]


def _message(answer: httpx.Response) -> str:
    try:
        return str(answer.json()["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return f"HTTP {answer.status_code}"


def _ok(answer: httpx.Response, app: str) -> dict[str, Any]:
    if answer.is_error:
        raise SystemExit(f"{app}: {_message(answer)}")
    found: dict[str, Any] = answer.json()
    return found


def _enter(http: httpx.Client, app: str, email: str, password: str, name: str) -> dict[str, Any]:
    """Sign in, or make the account when there is none with this address."""
    answer = http.post("/api/v1/auth/login", json={"email": email, "password": password})
    if answer.status_code != 401:
        return _ok(answer, app)
    path, more = ("register", {"workspace": name}) if app == "DataSentinel" else ("signup", {})
    made = http.post(f"/api/v1/auth/{path}", json={"name": name, "email": email, "password": password} | more)
    if made.status_code == 409:
        raise SystemExit(f"{app}: there is an account for {email}, and this is not its password.")
    return _ok(made, app)


def _project(http: httpx.Client, me: dict[str, Any], name: str) -> dict[str, Any] | None:
    """The project that an earlier `setup` made. The oldest one, if somebody made more."""
    return next((p for w in me["workspaces"] for p in w["projects"] if p["name"] == name), None)


def connect(settings: Settings, email: str, password: str, name: str = PROJECT) -> dict[str, str]:
    """Sign in to DataSentinel and AgentOps, or make an account there, and create one API key in each. Doing it again
    keeps the project with everything in it, and makes new keys."""
    keys = {}
    with httpx.Client(
        base_url=settings.sentinel_url, headers={"X-DataSentinel-Client": "datatrail"}, trust_env=False, timeout=30
    ) as http:
        _enter(http, "DataSentinel", email, password, name)
        made = _ok(http.post("/api/v1/api-keys", json={"name": name, "role": "editor"}), "DataSentinel")
        keys["DATATRAIL_SENTINEL_KEY"] = next(
            v for v in made.values() if isinstance(v, str) and v.startswith("dsk_") and len(v) > 30
        )
    with httpx.Client(
        base_url=settings.agentops_url, headers={"X-AgentOps-CSRF": "1"}, trust_env=False, timeout=30
    ) as http:
        project = _project(http, _enter(http, "AgentOps", email, password, name), name)
        if project is None:
            space = _ok(http.post("/api/v1/workspaces", json={"name": name}), "AgentOps")
            body = {"workspace_id": space["id"], "name": name}
            project = _ok(http.post("/api/v1/projects", json=body), "AgentOps")
        root = f"/api/v1/projects/{project['id']}"
        config = _ok(http.get(root), "AgentOps")["settings"]
        # The second lock: this project refuses every test set without a verdict, also from its own pages.
        config["execution"]["require_verdict"] = True
        # 2,000 questions for several agents, each asked more than once, are more than the usual limit.
        config["execution"]["max_benchmark_runs"] = 20_000
        _ok(http.patch(root, json={"settings": config}), "AgentOps")
        made = _ok(http.post(root + "/api-keys", json={"name": name, "scopes": SCOPES}), "AgentOps")
        keys["DATATRAIL_AGENTOPS_KEY"] = str(made["token"])
    return keys


def write_env(path: Path, settings: Settings, keys: dict[str, str]) -> None:
    values = {
        "DATATRAIL_DATAFINDR_URL": settings.datafindr_url,
        "DATATRAIL_SENTINEL_URL": settings.sentinel_url,
        "DATATRAIL_AGENTOPS_URL": settings.agentops_url,
        **keys,
    }
    old = path.read_text().splitlines() if path.exists() else []
    kept = [line for line in old if line.split("=", 1)[0] not in values]
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w") as file:
        file.write("\n".join([*kept, *(f"{k}={v}" for k, v in values.items())]) + "\n")
    path.chmod(0o600)


def register(settings: Settings, email: str, password: str, agents: dict[str, str], name: str = PROJECT) -> list[str]:
    """Add HTTP agents to the project that `setup` made in AgentOps. Agents that are already there stay as they are."""
    with httpx.Client(
        base_url=settings.agentops_url, headers={"X-AgentOps-CSRF": "1"}, trust_env=False, timeout=30
    ) as http:
        me = _ok(http.post("/api/v1/auth/login", json={"email": email, "password": password}), "AgentOps")
        project = _project(http, me, name)
        if project is None:
            raise SystemExit(f"AgentOps: this account has no project called {name}. Run `datatrail setup` first.")
        path = f"/api/v1/projects/{project['id']}/agents"
        found: Any = _ok(http.get(path), "AgentOps")
        there = {a["name"] for a in found}
        for title, endpoint in agents.items():
            if title not in there:
                body = {"name": title, "kind": "http", "config": {"provider": "http", "endpoint": endpoint}}
                _ok(http.post(path, json=body), "AgentOps")
        return [title for title in agents if title not in there]


def agent(settings: Settings, trail_id: str, port: int, rules: list[str], email: str | None = None) -> None:
    from . import agent as helper

    store = Store(settings.data_dir)
    with store.session() as session:
        trail = session.get(Trail, trail_id)
        if trail is None or not trail.plan:
            raise SystemExit("There is no trail with this id, or it has no plan yet.")
        plan = Pipeline.plan(trail)
        data, title = store.get(trail.versions[0].sha256), trail.title
    from .table import read_table

    table = read_table("table.csv", data, max_bytes=10**9, max_rows=10**9)
    answers = {kind: helper.learned(table, plan, kind) for kind in ("forest", "tree")}
    answers |= {f"rule-{i}": helper.rule(text) for i, text in enumerate(rules, 1)}
    # The address names the dataset. Otherwise an agent of one dataset would answer the questions of another.
    server = helper.serve({f"{trail_id}/{name}": found for name, found in answers.items()}, port, plan.inputs)
    links = {f"{title[:60]}, {name}": f"http://127.0.0.1:{port}/{trail_id}/{name}" for name in answers}
    if email:
        added = register(settings, email, _password(), links)
        print(f"{len(added)} agents added to AgentOps, {len(links) - len(added)} were there. Leave this window open.")
    else:
        print("Add these as agents of kind HTTP in AgentOps, or start again with --email to have them added:")
        for title, link in links.items():
            print(f"  {title}: {link}")
    print("AgentOps must run with AGENTOPS_ALLOW_PRIVATE_ENDPOINTS=true to reach them.", flush=True)
    server.serve_forever()


def check(url: str, file: Path, options: argparse.Namespace) -> int:
    """Put one file through the gate of a running DataTrail. 0 when it may be used, 1 when it is blocked."""
    with httpx.Client(
        base_url=url.rstrip("/") + "/api", headers={"X-DataTrail": "1"}, trust_env=False, timeout=120
    ) as http:

        def ask(method: str, path: str, **more: Any) -> Any:
            try:
                answer = http.request(method, path, **more)
            except httpx.HTTPError as error:
                raise SystemExit(f"DataTrail does not answer at {url}. Start it with `datatrail serve`.") from error
            return _ok(answer, "DataTrail") if answer.content else None

        files = {"file": (file.name, file.read_bytes())}
        if options.dataset:
            trail = options.dataset
            form = {"exact_copy": "true"} if options.exact else {}
            version = ask("POST", f"/trails/{trail}/versions/upload", files=files, data=form)["version_id"]
        else:
            trail, version = ask("POST", "/trails/upload", files=files)["id"], None
            proposal = ask("GET", f"/trails/{trail}")["proposal"]
            plan = {k: proposal[k] for k in ("label", "inputs", "key", "cases")}
            if options.label:
                plan["inputs"] = [c for c in [*plan["inputs"], plan["label"]] if c != options.label]
                plan["label"] = options.label
            if options.key:
                plan["key"] = options.key
            plan["key"] = [k for k in plan["key"] if k != plan["label"]]
            rules = [{"expression": r, "blocks": True} for r in options.rule]
            ask("PUT", f"/trails/{trail}/plan", json=plan | {"rules": rules})
        while (view := ask("GET", f"/trails/{trail}"))["working"]:
            time.sleep(0.5)
    found = next((v for v in view["versions"] if v["id"] == version), view["versions"][0])
    if not found["verdict"]:
        raise SystemExit(view["problem"] or "The file was not checked.")
    if options.json:
        print(json.dumps({"trail_id": trail, "version": found}, indent=2, ensure_ascii=False))
    else:
        print(f"{found['verdict']}  v{found['number']}  {found['rows']:,} rows  sha256 {found['sha256']}")
        for line in found["gate"]["checks"]:
            if line["state"] != "pass":
                print(f"  {line['state']:<6}{line['text']}")
        print(f"  {url.rstrip('/')}/#/trail/{trail}")
    return int(found["verdict"] == "BLOCK" or (options.strict and found["verdict"] == "WARNING"))


def _password() -> str:
    return os.environ.get("DATATRAIL_SETUP_PASSWORD") or getpass.getpass(
        "Password for DataSentinel and AgentOps (10 or more characters): "
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="datatrail", description="Agent, or data?")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup", help="connect DataSentinel and AgentOps, and store the keys in .env")
    setup.add_argument("--email", required=True)
    setup.add_argument("--env-file", type=Path, default=Path(".env"))
    serve = commands.add_parser("serve", help="start the web application")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8100)
    helper = commands.add_parser("agent", help="start free test agents for one trail")
    helper.add_argument("trail_id")
    helper.add_argument("--port", type=int, default=8104)
    helper.add_argument("--email", help="add the agents to AgentOps with this account")
    helper.add_argument("--rule", action="append", default=[], help="for example 'rain > 0 => wet; else => dry'")
    gate = commands.add_parser(
        "check", help="put one file through the gate of a running DataTrail, for scripts and automatic tests",
        epilog="Exit code 0: it may be used. 1: it is blocked. 2: it could not be checked.",
    )  # fmt: skip
    gate.add_argument("file", type=Path)
    gate.add_argument("--dataset", metavar="ID", help="compare with a dataset that DataTrail has (ID from its address)")
    gate.add_argument("--exact", action="store_true", help="it should be an exact copy of the trusted version")
    gate.add_argument("--label", help="the column with the right answer, when the proposal is wrong")
    gate.add_argument("--key", action="append", default=[], help="a column that identifies a row, may be repeated")
    gate.add_argument("--rule", action="append", default=[], help="an expression that must be true for every row")
    gate.add_argument("--strict", action="store_true", help="also exit with 1 for a warning")
    gate.add_argument("--json", action="store_true", help="print the whole result as JSON")
    gate.add_argument("--url", help="address of DataTrail")
    args = parser.parse_args()
    settings = get_settings()
    if args.command == "check":
        try:
            if not args.file.is_file():
                raise SystemExit(f"There is no file {args.file}.")
            sys.exit(check(args.url or settings.public_url, args.file, args))
        except SystemExit as stopped:
            if isinstance(stopped.code, str):
                print(stopped.code, file=sys.stderr)
                sys.exit(2)
            raise
    if args.command == "setup":
        write_env(args.env_file, settings, connect(settings, args.email, _password()))
        print(f"Connected. The keys are in {args.env_file}, which only you can read.")
    elif args.command == "agent":
        try:
            agent(settings, args.trail_id, args.port, args.rule, args.email)
        except KeyboardInterrupt:
            sys.exit(0)
    else:
        # One process: background work and its state live in memory.
        uvicorn.run("datatrail.main:create_app", factory=True, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
