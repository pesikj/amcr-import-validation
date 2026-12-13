"""Configuration: roles and tuning from config.toml, connection settings from AMCR_* env vars."""

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

REQUIRED_ENV = ("AMCR_ADMIN_USER", "AMCR_ADMIN_PASSWORD")


class RoleConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    cli: Literal["claude", "codex"]
    model: str


class Config(BaseModel):
    model_config = ConfigDict(frozen=True)

    base_url: str = "https://localhost:8000"
    admin_user: str
    admin_password: str
    db_name: str = "aiscrrestore"
    fedora_base_url: str = "http://localhost:8081/rest/AMCR"
    fedora_user: str = ""
    fedora_password: str = ""
    webamcr_dir: Path = Path("/Users/jiripesik/repositories/aiscr-webamcr")
    export_sql_dir: Path = Path("/Users/jiripesik/repositories/amcr-import-test/import_export_dotazy")
    runs_dir: Path = Path("runs")
    roles: dict[str, RoleConfig]
    stuck_timeout_s: int = 600
    poll_interval_s: float = 3.0
    db_container: str = "aiscr-webamcr-db-1"


def read_env_file(path: Path) -> dict[str, str]:
    """Parse a simple KEY=VALUE .env file (comments, ``export`` prefix and quotes allowed)."""
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        values[key.strip()] = value.strip().strip("'\"")
    return values


def load_config(config_path: Path, env: Mapping[str, str] | None = None) -> Config:
    """Load config: TOML provides ``roles`` and ``[tuning]``; ``AMCR_<FIELD>`` env vars the rest.

    Without an explicit ``env``, ``./.env`` is read and the process environment overrides it.
    """
    if env is None:
        env = {**read_env_file(Path(".env")), **os.environ}
    missing = [name for name in REQUIRED_ENV if not env.get(name)]
    if missing:
        raise ValueError(f"Missing required environment variables: {', '.join(missing)}")

    data = tomllib.loads(Path(config_path).read_text())
    values: dict = {"roles": data.get("roles", {}), **data.get("tuning", {})}
    for field in Config.model_fields:
        key = f"AMCR_{field.upper()}"
        if key in env:
            values[field] = env[key]
    try:
        return Config.model_validate(values)
    except ValidationError as exc:
        raise ValueError(str(exc)) from exc
