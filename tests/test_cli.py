from pathlib import Path

from amcr_import_validation import cli
from amcr_import_validation.webamcr import PreconditionError


def test_run_passes_arguments(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(cli, "load_config", lambda path: seen.setdefault("config", path) and "CFG")
    monkeypatch.setattr(cli, "run", lambda cfg, rounds, max_minutes, run_dir: seen.update(
        cfg=cfg, rounds=rounds, max_minutes=max_minutes, run_dir=run_dir) or tmp_path)
    code = cli.main(["run", "--rounds", "3", "--max-minutes", "15", "--config", "c.toml", "--resume", "runs/x"])
    assert code == 0
    assert seen == {"config": Path("c.toml"), "cfg": "CFG", "rounds": 3, "max_minutes": 15.0,
                    "run_dir": Path("runs/x")}


def test_precondition_exit_code_2(monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_config", lambda path: "CFG")

    def boom(*a, **k):
        raise PreconditionError("maintenance mode is off")

    monkeypatch.setattr(cli, "run", boom)
    assert cli.main(["run", "--rounds", "1"]) == 2
    assert "maintenance mode is off" in capsys.readouterr().err


def test_config_error_exit_code_2(monkeypatch, capsys):
    def bad(path):
        raise ValueError("Missing required environment variables: AMCR_ADMIN_USER")

    monkeypatch.setattr(cli, "load_config", bad)
    assert cli.main(["run"]) == 2
    assert "AMCR_ADMIN_USER" in capsys.readouterr().err


def test_verbosity_flags(monkeypatch):
    import logging

    monkeypatch.setattr(cli, "load_config", lambda path: "CFG")
    monkeypatch.setattr(cli, "run", lambda *a, **k: Path("r"))
    cli.main(["run", "-v"])
    assert logging.getLogger("amcr_import_validation").getEffectiveLevel() == logging.DEBUG
    cli.main(["run", "-q"])
    assert logging.getLogger("amcr_import_validation").getEffectiveLevel() == logging.WARNING
    cli.main(["run"])
    assert logging.getLogger("amcr_import_validation").getEffectiveLevel() == logging.INFO
