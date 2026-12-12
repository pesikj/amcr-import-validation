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
    assert cfg.base_url == "https://localhost:8000"
    assert cfg.fedora_base_url == "http://localhost:8081/rest/AMCR"
    assert cfg.db_name == "aiscrrestore"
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


def test_read_env_file(tmp_path):
    from amcr_import_validation.config import read_env_file

    p = tmp_path / ".env"
    p.write_text('# comment\nAMCR_ADMIN_USER=a@b.cz\nexport AMCR_ADMIN_PASSWORD="p=w"\n\nBROKEN\n')
    assert read_env_file(p) == {"AMCR_ADMIN_USER": "a@b.cz", "AMCR_ADMIN_PASSWORD": "p=w"}
    assert read_env_file(tmp_path / "missing") == {}


def test_process_env_overrides_env_file(tmp_path, monkeypatch):
    from amcr_import_validation.config import read_env_file  # noqa: F401

    (tmp_path / ".env").write_text("AMCR_ADMIN_USER=file@x\nAMCR_ADMIN_PASSWORD=f\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AMCR_ADMIN_USER", "proc@x")
    monkeypatch.delenv("AMCR_ADMIN_PASSWORD", raising=False)
    cfg = load_config(write_toml(tmp_path))
    assert cfg.admin_user == "proc@x" and cfg.admin_password == "f"
