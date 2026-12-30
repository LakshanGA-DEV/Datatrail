"""datatrail setup | serve | agent"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from .config import Settings, get_settings
from .db import Store, Trail
from .pipeline import Pipeline


def _ok(answer: httpx.Response, app: str) -> dict[str, Any]:
    if answer.is_error:
        try:
            text = answer.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            text = f"HTTP {answer.status_code}"
        raise SystemExit(f"{app}: {text}")
    found: dict[str, Any] = answer.json()
    return found


def connect(settings: Settings, email: str, password: str, name: str = "DataTrail") -> dict[str, str]:
    """Sign in to DataSentinel and AgentOps, or make an account there, and create one API key in each."""
    keys = {}
    with httpx.Client(
        base_url=settings.sentinel_url, headers={"X-DataSentinel-Client": "datatrail"}, trust_env=False, timeout=30
    ) as http:
        answer = http.post("/api/v1/auth/login", json={"email": email, "password": password})
        if answer.is_error:
            body = {"name": name, "email": email, "password": password, "workspace": name}
            answer = http.post("/api/v1/auth/register", json=body)
        _ok(answer, "DataSentinel")
        made = _ok(http.post("/api/v1/api-keys", json={"name": name, "role": "editor"}), "DataSentinel")
        keys["DATATRAIL_SENTINEL_KEY"] = next(
            v for v in made.values() if isinstance(v, str) and v.startswith("dsk_") and len(v) > 30
        )
    with httpx.Client(
        base_url=settings.agentops_url, headers={"X-AgentOps-CSRF": "1"}, trust_env=False, timeout=30
    ) as http:
        answer = http.post("/api/v1/auth/login", json={"email": email, "password": password})
        if answer.is_error:
            answer = http.post("/api/v1/auth/signup", json={"name": name, "email": email, "password": password})
        _ok(answer, "AgentOps")
        space = _ok(http.post("/api/v1/workspaces", json={"name": name}), "AgentOps")
        project = _ok(http.post("/api/v1/projects", json={"workspace_id": space["id"], "name": name}), "AgentOps")
        root = f"/api/v1/projects/{project['id']}"
        config = _ok(http.get(root), "AgentOps")["settings"]
        # The second lock: this project refuses every test set without a verdict, also from its own pages.
        config["execution"]["require_verdict"] = True
        _ok(http.patch(root, json={"settings": config}), "AgentOps")
        made = _ok(
            http.post(root + "/api-keys", json={"name": name, "scopes": ["datasets", "read", "run"]}), "AgentOps"
        )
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


def register(
    settings: Settings, email: str, password: str, agents: dict[str, str], name: str = "DataTrail"
) -> list[str]:
    """Add HTTP agents to the project that `setup` made in AgentOps. Agents that are already there stay as they are."""
    with httpx.Client(
        base_url=settings.agentops_url, headers={"X-AgentOps-CSRF": "1"}, trust_env=False, timeout=30
    ) as http:
        _ok(http.post("/api/v1/auth/login", json={"email": email, "password": password}), "AgentOps")
        me = _ok(http.get("/api/v1/auth/me"), "AgentOps")
        projects = [p for w in me["workspaces"] for p in w["projects"]]
        project = next((p for p in projects if p["name"] == name), None)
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
    server = helper.serve(answers, port)
    links = {f"{title[:60]}, {name}": f"http://127.0.0.1:{port}/{name}" for name in answers}
    if email:
        added = register(settings, email, _password(), links)
        print(f"{len(added)} agents added to AgentOps, {len(links) - len(added)} were there. Leave this window open.")
    else:
        print("Add these as agents of kind HTTP in AgentOps, or start again with --email to have them added:")
        for title, link in links.items():
            print(f"  {title}: {link}")
    print("AgentOps must run with AGENTOPS_ALLOW_PRIVATE_ENDPOINTS=true to reach them.", flush=True)
    server.serve_forever()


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
    args = parser.parse_args()
    settings = get_settings()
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
