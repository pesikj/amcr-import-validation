from pathlib import Path

import pytest

from amcr_import_validation.config import RoleConfig, load_config

CREDS = {"AMCR_ADMIN_USER": "a@b.cz", "AMCR_ADMIN_PASSWORD": "x"}


def write_toml(tmp_path: Path, generator_cli: str = "claude") -> Path:
    p = tmp_path / "config.toml"
    p.write_text(
        f"""
[roles.generator]
cli = "{generator_cli}"
model = "opus"
[roles.static_evaluator]
cli = "codex"
model = "terra"
[roles.live_evaluator]
cli = "codex"
model = "terra"
"""
    )
    return p


def test_load_config_defaults(tmp_path):
    cfg = load_config(write_toml(tmp_path), CREDS)
    assert cfg.base_url == "http://localhost:8000"
    assert cfg.fedora_base_url == "http://localhost:8081/rest/AMCR"
    assert cfg.db_dsn == "postgresql://postgres@localhost:5432/aiscrrestore"
    assert cfg.roles["generator"] == RoleConfig(cli="claude", model="opus")
    assert cfg.stuck_timeout_s == 600
    assert cfg.admin_user == "a@b.cz"


def test_env_overrides_default(tmp_path):
    cfg = load_config(write_toml(tmp_path), {**CREDS, "AMCR_BASE_URL": "http://x:1"})
    assert cfg.base_url == "http://x:1"


def test_load_config_missing_credentials(tmp_path):
    with pytest.raises(ValueError, match="AMCR_ADMIN_USER.*AMCR_ADMIN_PASSWORD"):
        load_config(write_toml(tmp_path), {})


def test_unknown_cli_rejected(tmp_path):
    with pytest.raises(ValueError):
        load_config(write_toml(tmp_path, generator_cli="gpt"), CREDS)
