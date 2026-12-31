"""Settings from environment variables that start with DATATRAIL_, or from a local .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DATATRAIL_", env_file=".env", extra="ignore")

    data_dir: Path = Path("data")
    datafindr_url: str = "http://127.0.0.1:8102"
    sentinel_url: str = "http://127.0.0.1:8101"
    sentinel_key: SecretStr = SecretStr("")
    agentops_url: str = "http://127.0.0.1:8103"
    agentops_key: SecretStr = SecretStr("")
    #: Where people open DataTrail. Stored with every pinned test set, so AgentOps can link back.
    public_url: str = "http://127.0.0.1:8100"
    #: Other host names under which this server may be asked, for example inside a container.
    hosts: list[str] = Field(default_factory=list)
    max_file_mb: int = Field(50, ge=1, le=500)
    max_rows: int = Field(500_000, ge=100)
    #: How long to wait for one application to finish a job.
    patience_s: float = Field(900, gt=0)
    poll_s: float = Field(0.5, gt=0)


@lru_cache
def get_settings() -> Settings:
    return Settings()
