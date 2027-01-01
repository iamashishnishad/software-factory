import re
import tomllib
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FACTORY_", env_file=".env", extra="ignore")

    anthropic_api_key: str = Field(default="", validation_alias="ANTHROPIC_API_KEY", repr=False)
    api_token: str = Field(default="", repr=False)
    database_url: str = "postgresql+psycopg://factory:factory@127.0.0.1:5433/factory"
    repos_root: Path = Path("var/repos")
    work_root: Path = Path("var/work")
    model: str = "sonnet"
    job_budget_usd: float = Field(default=5, gt=0)
    step_budget_usd: float = Field(default=2, gt=0)
    max_attempts: int = Field(default=3, ge=1, le=10)
    max_turns: int = Field(default=60, ge=1)
    agent_timeout_s: int = 1800
    check_timeout_s: int = 600
    lease_s: int = 60


@lru_cache
def get_settings() -> Settings:
    return Settings()


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    command: str


class RunApp(BaseModel):
    """How to start the app, so that the user can try it."""

    model_config = ConfigDict(extra="forbid")
    command: str
    port: int = Field(default=8000, ge=1, le=65535)


class RepoConfig(BaseModel):
    """The target repo's factory.toml. Always read from the base commit, never the agent's copy."""

    model_config = ConfigDict(extra="forbid")
    image: str = "factory-sandbox:latest"
    protected: list[str] = []
    checks: list[Check] = Field(min_length=1)
    run: RunApp | None = None

    @classmethod
    def parse(cls, text: str) -> "RepoConfig":
        return cls.model_validate(tomllib.loads(text))


def resolve_repo(root: Path, name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        raise ValueError("Repo must be a plain folder name inside FACTORY_REPOS_ROOT")
    path = (root / name).resolve()
    if path.parent != root.resolve() or not path.is_dir():
        raise ValueError(f"No repo called {name!r} in {root}")
    return path
