"""The three applications, each through its own HTTP API. Nothing here touches their databases or their code."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from pydantic import SecretStr

from .config import Settings
from .errors import AppUnavailable, TrailError


class App:
    name = ""

    def __init__(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        *,
        patience: float = 900,
        poll: float = 0.5,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.patience, self.poll = patience, poll
        self.http = httpx.Client(
            base_url=url.rstrip("/"),
            headers=headers or {},
            timeout=httpx.Timeout(30, read=300),
            transport=transport,
            # A proxy is for the internet. These three run next to us.
            trust_env=False,
        )

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        attempts = 3 if method == "GET" else 1
        for attempt in range(attempts):
            try:
                answer = self.http.request(method, path, **kwargs)
            except httpx.TransportError as error:
                if attempt + 1 < attempts:
                    time.sleep(0.3 * 2**attempt)
                    continue
                raise AppUnavailable(self.name, "it does not answer. Is it running?") from error
            if answer.status_code in {429, 502, 503, 504} and attempt + 1 < attempts:
                wait = answer.headers.get("retry-after", "")
                time.sleep(min(30.0, float(wait)) if wait.isdigit() else 0.3 * 2**attempt)
                continue
            break
        if answer.is_success:
            return answer.json() if answer.content else None
        raise self._refused(answer)

    def _refused(self, answer: httpx.Response) -> AppUnavailable:
        try:
            body = answer.json()
            found = body.get("error", body)
            text = found.get("message") or found.get("detail") if isinstance(found, dict) else None
        except (ValueError, AttributeError):
            text = None
        if answer.status_code == 401:
            text = "the API key is missing or not valid. Run `datatrail setup` again."
        if answer.status_code == 403 and "scope" in str(text):
            text = f"{text}. Run `datatrail setup` again to get a key that may do this."
        code = 409 if answer.status_code == 409 else 502
        return AppUnavailable(self.name, str(text or f"it answered with HTTP {answer.status_code}."), status=code)

    def wait(self, ask: Callable[[], Any], ready: Callable[[Any], bool], what: str) -> Any:
        """Waits as long as something moves. A long run is fine, one that stands still is not."""
        end, pause, last = time.monotonic() + self.patience, self.poll, None
        while True:
            state = ask()
            if ready(state):
                return state
            if state != last:
                end, last = time.monotonic() + self.patience, state
            if time.monotonic() > end:
                raise AppUnavailable(self.name, f"{what} made no progress for {self.patience:g} seconds.", status=504)
            time.sleep(pause)
            pause = min(pause * 1.3, 5 * self.poll)


class DataFindr(App):
    """Finds datasets. It keeps no files, so the link and the hash of what it inspected are taken over."""

    name = "DataFindr"

    def healthy(self) -> bool:
        return bool(self.request("GET", "/api/ready")["status"] == "ready")

    def search(self, title: str) -> dict[str, Any]:
        found: dict[str, Any] = self.request("POST", "/api/searches", json={"title": title})
        return found

    def search_state(self, search_id: str) -> dict[str, Any]:
        state: dict[str, Any] = self.request("GET", f"/api/searches/{quote(search_id)}")
        return state

    def results(self, search_id: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = self.request("GET", f"/api/searches/{quote(search_id)}/results")
        return rows

    def dataset(self, dataset_id: str) -> dict[str, Any]:
        item: dict[str, Any] = self.request("GET", f"/api/datasets/{quote(dataset_id)}")
        return item

    def inspect(self, dataset_id: str, url: str | None) -> dict[str, Any]:
        """Let DataFindr read the file, and return its profile."""
        body = {"url": url} if url else None
        job = self.request("POST", f"/api/datasets/{quote(dataset_id)}/inspect", json=body)
        done = self.wait(
            lambda: self.request("GET", f"/api/jobs/{job['id']}"),
            lambda j: j["status"] not in {"queued", "running"},
            "The inspection",
        )
        if done["status"] != "completed":
            raise TrailError(done.get("error") or "DataFindr could not read this file.", code="not_readable")
        profile: dict[str, Any] = self.dataset(dataset_id)["profile"]
        return profile


class DataSentinel(App):
    """Checks a version and decides PASS, WARNING or BLOCK."""

    name = "DataSentinel"

    def healthy(self) -> bool:
        self.request("GET", "/api/v1/policies")
        return True

    def upload(self, name: str, data: bytes, dataset_id: str | None, **form: str) -> dict[str, Any]:
        path = f"/api/v1/datasets/{dataset_id}/versions" if dataset_id else "/api/v1/datasets"
        fields = {k: v for k, v in form.items() if v}
        if dataset_id is None:
            fields["name"] = name
        body: dict[str, Any] = self.request("POST", path, files={"file": ("table.csv", data, "text/csv")}, data=fields)
        return body

    def save_contract(self, name: str, rules: list[dict[str, Any]], contract_id: str | None) -> str:
        """The contract with exactly these rules, as a new version when they changed."""
        if contract_id is None:
            made = self.request("POST", "/api/v1/contracts", json={"name": name, "body": {"rules": rules}})
            return str(made["id"])
        try:
            self.request("POST", f"/api/v1/contracts/{contract_id}/versions", json={"body": {"rules": rules}})
        except AppUnavailable as error:
            if "Nothing changed" not in error.message:
                raise
        return contract_id

    def analyse(self, version_id: str, contract_id: str, reference_id: str | None, label: str | None) -> dict[str, Any]:
        body = {
            "kind": "full",
            "dataset_version_id": version_id,
            "contract": contract_id,
            "reference_version_id": reference_id,
            "config": {"target_column": label, "check_labels": True} if label else None,
        }
        started = self.request("POST", "/api/v1/analyses", json={k: v for k, v in body.items() if v is not None})
        path = f"/api/v1/analyses/{started['id']}"
        done = self.wait(
            lambda: self.request("GET", path + "/status"),
            lambda a: a["status"] in {"completed", "failed", "cancelled"},
            "The analysis",
        )
        if done["status"] != "completed":
            raise AppUnavailable(self.name, done.get("error_message") or f"the analysis was {done['status']}.")
        result: dict[str, Any] = self.request("GET", path)
        return result

    def rows_breaking(self, analysis_id: str, rule_id: str) -> list[int]:
        rows: list[int] = []
        while True:
            page = self.request(
                "GET",
                f"/api/v1/analyses/{analysis_id}/rules/{quote(rule_id, safe='')}/rows",
                params={"limit": 10_000, "offset": len(rows)},
            )
            rows += page["rows"]
            if not page["rows"] or len(rows) >= page["total"]:
                return rows

    def link(self, version_id: str, kind: str, name: str, uri: str, note: str = "") -> None:
        body = {"kind": kind, "name": name[:200], "uri": uri[:500], "note": note[:2000]}
        self.request("POST", f"/api/v1/dataset-versions/{version_id}/links", json=body)


class AgentOps(App):
    """Holds the pinned test set and runs agents against it."""

    name = "AgentOps"

    def healthy(self) -> bool:
        self.request("GET", "/api/v1/ci/agents")
        return True

    def agents(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self.request("GET", "/api/v1/ci/agents")
        return found

    def pin(self, name: str, cases: list[dict[str, Any]], provenance: dict[str, Any], note: str) -> dict[str, Any]:
        body = {"name": name[:120], "cases": cases, "provenance": provenance, "note": note[:500]}
        made: dict[str, Any] = self.request("POST", "/api/v1/ci/datasets", json=body)
        return made

    def start(self, name: str, version_id: str, agents: list[dict[str, Any]], trials: int, seed: int) -> str:
        evaluator = self.request("PUT", "/api/v1/ci/evaluators", json={"name": "Expected answer"})
        body = {
            "name": name[:200],
            "dataset_version_id": version_id,
            "configurations": [
                {"agent_id": a["id"], "agent_version_id": a["version_id"], "label": a["label"]} for a in agents
            ],
            "evaluator_version_ids": [evaluator["version_id"]],
            "trials": trials,
            "seed": seed,
        }
        return str(self.request("POST", "/api/v1/ci/benchmarks", json=body)["id"])

    def state(self, benchmark_id: str) -> dict[str, Any]:
        state: dict[str, Any] = self.request("GET", f"/api/v1/ci/benchmarks/{benchmark_id}")
        return state

    def stop(self, benchmark_id: str) -> None:
        self.request("POST", f"/api/v1/ci/benchmarks/{benchmark_id}/cancel")

    def resume(self, benchmark_id: str) -> None:
        self.request("POST", f"/api/v1/ci/benchmarks/{benchmark_id}/resume")

    def connect(self, name: str, endpoint: str, description: str = "") -> dict[str, Any]:
        """Add an agent that answers over HTTP, or find the one with this name."""
        body = {"name": name[:120], "endpoint": endpoint, "description": description[:4000]}
        made: dict[str, Any] = self.request("PUT", "/api/v1/ci/agents", json=body)
        return made

    def results(self, benchmark_id: str) -> dict[str, Any]:
        found: dict[str, Any] = self.request("GET", f"/api/v1/ci/benchmarks/{benchmark_id}/results")
        return found

    def runs(self, benchmark_id: str) -> Iterator[dict[str, Any]]:
        seen = 0
        while True:
            params = {"limit": 1000, "offset": seen}
            page = self.request("GET", f"/api/v1/ci/benchmarks/{benchmark_id}/runs", params=params)
            yield from page["items"]
            seen += len(page["items"])
            if not page["items"] or seen >= page["total"]:
                return


def download(url: str, max_bytes: int, transport: httpx.BaseTransport | None = None) -> bytes:
    """Fetch the public file that DataFindr inspected. DataFindr has already checked its host against a list."""
    if urlsplit(url).scheme != "https":
        raise TrailError("Only https links are downloaded.")
    data = bytearray()
    try:
        with (
            httpx.Client(timeout=60, follow_redirects=True, max_redirects=5, transport=transport) as client,
            client.stream("GET", url) as answer,
        ):
            if answer.url.scheme != "https":
                raise TrailError("The link leads to an address without https.")
            if answer.status_code != 200:
                raise TrailError(f"The source did not return the file (HTTP {answer.status_code}).")
            for chunk in answer.iter_bytes():
                data += chunk
                if len(data) > max_bytes:
                    raise TrailError(f"The file is larger than {max_bytes // 1_000_000} MB.")
    except httpx.HTTPError as error:
        raise TrailError("The file could not be downloaded.") from error
    return bytes(data)


@dataclass
class Apps:
    datafindr: DataFindr
    sentinel: DataSentinel
    agentops: AgentOps

    @classmethod
    def connect(cls, settings: Settings) -> Apps:
        pace: dict[str, Any] = {"patience": settings.patience_s, "poll": settings.poll_s}

        def bearer(secret: SecretStr) -> dict[str, str]:
            return {"Authorization": f"Bearer {secret.get_secret_value()}"} if secret.get_secret_value() else {}

        return cls(
            DataFindr(settings.datafindr_url, **pace),
            DataSentinel(settings.sentinel_url, bearer(settings.sentinel_key), **pace),
            AgentOps(settings.agentops_url, bearer(settings.agentops_key), **pace),
        )

    def health(self) -> dict[str, dict[str, Any]]:
        out = {}
        for app in (self.datafindr, self.sentinel, self.agentops):
            try:
                out[app.name] = {"ok": app.healthy(), "message": ""}
            except TrailError as error:
                out[app.name] = {"ok": False, "message": error.message}
        return out
