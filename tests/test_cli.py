"""The command line: connecting the applications, and the gate for scripts."""

from __future__ import annotations

import json
import sys
from contextlib import nullcontext
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from datatrail import cli
from datatrail.config import Settings

from .conftest import spoil, weather

HTTP = httpx.Client


class Servers:
    """The sign-in parts of DataSentinel and AgentOps."""

    def __init__(self) -> None:
        self.accounts = {"8101": {}, "8103": {}}
        self.projects: list[dict[str, Any]] = []
        self.settings = {"execution": {"require_verdict": False, "max_benchmark_runs": 5000}}
        self.scopes: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, port = request.url.path.removeprefix("/api/v1"), str(request.url.port)
        body = json.loads(request.content or b"{}")
        accounts = self.accounts[port]
        me = {"workspaces": [{"projects": self.projects}]}
        if path == "/auth/login":
            if accounts.get(body["email"]) != body["password"]:
                return httpx.Response(401, json={"error": {"message": "wrong"}})
            return httpx.Response(200, json=me)
        if path in {"/auth/register", "/auth/signup"}:
            if body["email"] in accounts:
                return httpx.Response(409, json={"error": {"message": "exists"}})
            accounts[body["email"]] = body["password"]
            return httpx.Response(201, json=me)
        if path == "/workspaces":
            return httpx.Response(201, json={"id": "w1"})
        if path == "/projects":
            self.projects.append({"id": f"p{len(self.projects) + 1}", "name": body["name"]})
            return httpx.Response(201, json=self.projects[-1])
        if path.endswith("/api-keys"):
            self.scopes = body.get("scopes", self.scopes)
            return httpx.Response(201, json={"token": "aok_1", "key": "dsk_" + "x" * 40, "id": "1"})
        if request.method == "PATCH":
            self.settings = body["settings"]
        return httpx.Response(200, json={"settings": self.settings})


@pytest.fixture
def servers(monkeypatch):
    found = Servers()
    monkeypatch.setattr(cli.httpx, "Client", lambda **kw: HTTP(**kw, transport=httpx.MockTransport(found)))
    return found


def test_setup_can_be_repeated_without_a_second_project(servers):
    settings = Settings(_env_file=None)
    keys = cli.connect(settings, "a@example.com", "long password")
    again = cli.connect(settings, "a@example.com", "long password")
    assert keys["DATATRAIL_AGENTOPS_KEY"] == again["DATATRAIL_AGENTOPS_KEY"] == "aok_1"
    assert [p["name"] for p in servers.projects] == ["DataTrail"]
    assert servers.settings["execution"] == {"require_verdict": True, "max_benchmark_runs": 20_000}
    assert set(servers.scopes) == {"agents", "datasets", "read", "run"}


def test_a_wrong_password_is_called_that(servers):
    settings = Settings(_env_file=None)
    cli.connect(settings, "a@example.com", "long password")
    with pytest.raises(SystemExit, match="not its password"):
        cli.connect(settings, "a@example.com", "another password")


@pytest.fixture
def gate(lab, monkeypatch, tmp_path, capsys):
    def run(text: str, *more: str) -> tuple[int, str]:
        file = tmp_path / "weather.csv"
        file.write_text(text)
        monkeypatch.setattr(sys, "argv", ["datatrail", "check", str(file), "--url", "http://127.0.0.1:8100", *more])
        with pytest.raises(SystemExit) as stopped:
            cli.main()
        shown = capsys.readouterr()
        return int(stopped.value.code or 0), shown.out + shown.err

    monkeypatch.setattr(
        cli.httpx,
        "Client",
        lambda **kw: nullcontext(TestClient(lab.app, base_url=kw["base_url"], headers=kw["headers"])),
    )
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    return run


def test_the_gate_answers_scripts_with_an_exit_code(gate, lab):
    code, shown = gate(weather(), "--key", "day")
    assert (code, shown.split()[0]) == (0, "PASS")
    trail = shown.strip().rsplit("/", 1)[1]
    code, shown = gate(spoil(weather(), [4], "fogg"), "--dataset", trail)
    assert (code, shown.split()[0]) == (1, "BLOCK")
    sunny = next(i for i, x in enumerate(weather().splitlines()) if x.endswith("sun"))
    code, shown = gate(spoil(weather(), [sunny], "rain"), "--dataset", trail, "--strict", "--json")
    assert (code, json.loads(shown)["version"]["verdict"]) == (1, "WARNING")
    code, shown = gate("a\n", "--dataset", trail)
    assert (code, "no rows" in shown) == (2, True)
    code, shown = gate(weather(), "--dataset", "nothing")
    assert code == 2
