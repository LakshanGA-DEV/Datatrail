"""Start DataFindr, DataSentinel, AgentOps and DataTrail together, and stop them with Ctrl+C.

    uv run python scripts/start.py                     the four servers
    uv run python scripts/start.py --pages             also the pages of DataSentinel and AgentOps
    uv run python scripts/start.py --repos ~/code      if the other three are not next to this folder

The first start installs what each repository needs into that repository's own folder. DataSentinel needs PostgreSQL
and Redis: they are started in Docker, unless DS_DATABASE_URL and DS_REDIS_URL name running ones.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
GITHUB = "https://github.com/LakshanGA-DEV"
#: folder names to look for, a word in a file that this version of DataTrail needs, and where to clone from
REPOS = {
    "DataFindr": (
        ("dataset-retrieval",),
        ("backend/datafindr/data/library_updates.json", "seattle"),
        "dataset-retrieval",
    ),
    "DataSentinel": (("datasentiel",), ("backend/app/routers/datasets.py", "text_columns"), "datasentiel"),
    "AgentOps": (
        ("agentops", "Agentops"),
        ("backend/agentops_server/api/pipeline.py", '@router.put("/agents"'),
        "Agentops",
    ),
}
DATABASE = "postgresql+psycopg://datasentinel:datasentinel@127.0.0.1:5439/datasentinel"
REDIS = "redis://127.0.0.1:6389/0"
running: list[subprocess.Popen[bytes]] = []


def fail(text: str) -> None:
    raise SystemExit(text)


def find(folder: Path) -> dict[str, Path]:
    found = {}
    for app, (names, needed, repo) in REPOS.items():
        path = next((folder / n for n in names if (folder / n / "backend").is_dir()), None)
        if path is None:
            fail(f"{app} is not in {folder}. Get it with:\n  git clone {GITHUB}/{repo}.git {folder / names[0]}")
        elif not (path / needed[0]).exists() or needed[1] not in (path / needed[0]).read_text(encoding="utf-8"):
            fail(f"{path} is older than DataTrail needs. Update it with git pull, or see the README.")
        else:
            found[app] = path
    return found


def do(*command: str, cwd: Path, env: dict[str, str] | None = None) -> None:
    if subprocess.run(command, cwd=cwd, env=os.environ | (env or {}), check=False).returncode:
        fail(f"This failed in {cwd}:\n  {' '.join(command)}")


def start(name: str, *command: str, cwd: Path, env: dict[str, str] | None = None) -> None:
    logs = HERE / "data" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    with (logs / f"{name}.log").open("wb") as log:
        # A session of its own, so that everything a program starts can be stopped with it.
        running.append(
            subprocess.Popen(
                command, cwd=cwd, env=os.environ | (env or {}), stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        )  # fmt: skip


def stop() -> None:
    for signal_number in (signal.SIGTERM, signal.SIGKILL):
        for process in running:
            if process.poll() is None:
                os.killpg(process.pid, signal_number)
        end = time.monotonic() + 8
        while time.monotonic() < end and any(p.poll() is None for p in running):
            time.sleep(0.2)


def ready(name: str, url: str, seconds: int = 90) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            opener.open(url, timeout=3)
        except urllib.error.HTTPError:
            return  # it answers, that is enough here
        except OSError:
            if any(p.poll() is not None for p in running):
                break
            time.sleep(0.5)
        else:
            return
    fail(f"{name} did not start. Its log is in {HERE / 'data' / 'logs'}.")


def install(apps: dict[str, Path], pages: bool) -> None:
    for app in ("DataFindr", "AgentOps"):
        if not (apps[app] / "backend" / ".venv").exists():
            print(f"Installing {app}")
            do("uv", "sync", "-q", "--all-extras", cwd=apps[app] / "backend")
    sentinel = apps["DataSentinel"]
    python = sentinel / ".venv" / "bin" / "python"
    if not python.exists():
        print("Installing DataSentinel")
        do("uv", "venv", "-q", "--python", "3.12", ".venv", cwd=sentinel)
        do("uv", "pip", "install", "-q", "--python", str(python), "-r", "backend/requirements.lock", cwd=sentinel)
        do("uv", "pip", "install", "-q", "--python", str(python), "--no-deps", "-e", "backend", cwd=sentinel)
    for app in ("DataSentinel", "AgentOps"):
        if pages and not (apps[app] / "frontend" / "node_modules").exists():
            do("npm", "ci", "--no-fund", "--no-audit", cwd=apps[app] / "frontend")


def databases() -> dict[str, str]:
    env = {"DS_DATABASE_URL": os.environ.get("DS_DATABASE_URL", ""), "DS_REDIS_URL": os.environ.get("DS_REDIS_URL", "")}
    if all(env.values()):
        return env
    if not shutil.which("docker"):
        fail("DataSentinel needs PostgreSQL and Redis. Start Docker, or set DS_DATABASE_URL and DS_REDIS_URL.")
    for name, options in {
        "datatrail-postgres": [
            "-p", "127.0.0.1:5439:5432", "-e", "POSTGRES_USER=datasentinel", "-e", "POSTGRES_PASSWORD=datasentinel",
            "-e", "POSTGRES_DB=datasentinel", "-v", "datatrail-postgres:/var/lib/postgresql/data", "postgres:16-alpine",
        ],
        "datatrail-redis": ["-p", "127.0.0.1:6389:6379", "redis:8-alpine"],
    }.items():  # fmt: skip
        again = subprocess.run(["docker", "start", name], capture_output=True, check=False)
        if again.returncode:
            do("docker", "run", "-d", "--name", name, *options, cwd=HERE)
    for _ in range(60):
        check = ["docker", "exec", "datatrail-postgres", "pg_isready", "-U", "datasentinel"]
        if not subprocess.run(check, capture_output=True, check=False).returncode:
            break
        time.sleep(1)
    return {"DS_DATABASE_URL": DATABASE, "DS_REDIS_URL": REDIS}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repos", type=Path, default=HERE.parent, help="folder that holds the other three")
    parser.add_argument("--pages", action="store_true", help="also start the pages of DataSentinel and AgentOps")
    parser.add_argument("--email", help="account for DataSentinel and AgentOps, asked for on the first start")
    options = parser.parse_args()
    if not shutil.which("uv"):
        fail("uv is needed: https://docs.astral.sh/uv/")
    apps = find(options.repos.expanduser().resolve())
    install(apps, options.pages)
    data = HERE / "data"
    sentinel_env = databases() | {"DS_DATA_DIR": str(data / "datasentinel")}
    ops_env = {"AGENTOPS_DATA_DIR": str(data / "agentops"), "AGENTOPS_ALLOW_PRIVATE_ENDPOINTS": "true"}
    findr_env = {"DATAFINDR_DATABASE_URL": f"sqlite:///{data / 'datafindr.db'}"}
    for folder in ("datasentinel", "agentops"):
        (data / folder).mkdir(parents=True, exist_ok=True)

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        sentinel, ops, findr = apps["DataSentinel"], apps["AgentOps"], apps["DataFindr"]
        bin_ = str(sentinel / ".venv" / "bin")
        do(f"{bin_}/alembic", "upgrade", "head", cwd=sentinel / "backend", env=sentinel_env)
        start(
            "datasentinel",
            f"{bin_}/uvicorn",
            "app.main:app",
            "--port",
            "8101",
            cwd=sentinel / "backend",
            env=sentinel_env,
        )
        start("datasentinel-worker", f"{bin_}/python", "-m", "app.worker", cwd=sentinel / "backend", env=sentinel_env)
        start(
            "datafindr", ".venv/bin/python", "-m", "datafindr", "--port", "8102", cwd=findr / "backend", env=findr_env
        )
        start("agentops", ".venv/bin/agentops-server", "serve", "--port", "8103", cwd=ops / "backend", env=ops_env)
        if options.pages:
            for name, folder, api, port in (
                ("datasentinel-pages", sentinel, "8101", "3001"),
                ("agentops-pages", ops, "8103", "3003"),
            ):
                env = {k: f"http://127.0.0.1:{api}" for k in ("API_INTERNAL_URL", "AGENTOPS_API_URL")}
                command = ("node", "node_modules/next/dist/bin/next", "dev", "-H", "127.0.0.1", "-p", port)
                start(name, *command, cwd=folder / "frontend", env=env)
        for name, url in (
            ("DataSentinel", "http://127.0.0.1:8101/api/v1/openapi.json"),
            ("DataFindr", "http://127.0.0.1:8102/api/ready"),
            ("AgentOps", "http://127.0.0.1:8103/api/v1/health"),
        ):
            ready(name, url)
            print(f"{name} is ready")
        env_file = HERE / ".env"
        if not env_file.exists() or "DATATRAIL_AGENTOPS_KEY" not in env_file.read_text():
            print("One account for DataSentinel and AgentOps, on this computer only.")
            email = options.email or input("E-mail: ").strip()
            do(sys.executable, "-m", "datatrail.cli", "setup", "--email", email, cwd=HERE)
        start("datatrail", sys.executable, "-m", "datatrail.cli", "serve", cwd=HERE)
        ready("DataTrail", "http://127.0.0.1:8100/api/options")
        print("\nDataTrail:    http://127.0.0.1:8100")
        if options.pages:
            print("DataSentinel: http://127.0.0.1:3001\nAgentOps:     http://127.0.0.1:3003")
        print("Stop everything with Ctrl+C.", flush=True)
        while all(p.poll() is None for p in running):
            time.sleep(1)
        print(f"One of the programs has stopped. The logs are in {data / 'logs'}.")
    except KeyboardInterrupt:
        print()
    finally:
        stop()


if __name__ == "__main__":
    main()
