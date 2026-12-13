import json
import subprocess
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict

from amcr_import_validation.agents import AgentCall, AgentError, ClaudeCli, CodexCli, make_backend
from amcr_import_validation.config import RoleConfig


class Verdictish(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: str


class FakeRunner:
    def __init__(self, stdout: str = "", returncode: int = 0, last_message: str | None = None):
        self.stdout, self.returncode, self.last_message = stdout, returncode, last_message
        self.argv: list[str] = []
        self.stdin: str | None = None
        self.cwd: Path | None = None

    def __call__(self, argv, stdin, cwd):
        self.argv, self.stdin, self.cwd = argv, stdin, cwd
        if self.last_message is not None:
            Path(argv[argv.index("-o") + 1]).write_text(self.last_message)
        return subprocess.CompletedProcess(argv, self.returncode, self.stdout, "err")


def call(tmp_path, **kw):
    return AgentCall(prompt="do it", workdir=tmp_path, output_model=Verdictish, **kw)


def test_claude_command_and_parse(tmp_path):
    fake = FakeRunner(stdout=json.dumps({"structured_output": {"verdict": "run"}}))
    out = ClaudeCli("opus", runner=fake).run(call(tmp_path, read_dirs=[Path("/x")], allow_db_shell=True))
    assert out == Verdictish(verdict="run")
    argv = fake.argv
    assert argv[:2] == ["claude", "-p"]
    assert argv[argv.index("--model") + 1] == "opus"
    assert json.loads(argv[argv.index("--json-schema") + 1])["properties"]["verdict"]["type"] == "string"
    assert "--add-dir" not in argv
    tools = argv[argv.index("--allowedTools") + 1].split(",")
    assert "Bash(docker exec aiscr-webamcr-db-1 psql -U amcr_import_readonly:*)" in tools
    assert "Write(./**)" in tools and "Edit(./**)" in tools
    assert "Write" not in tools and "Edit" not in tools  # unscoped rules allow writing anywhere
    assert argv[argv.index("--permission-mode") + 1] == "default"
    assert fake.stdin == "do it" and fake.cwd == tmp_path


def test_claude_without_db_shell_has_no_bash(tmp_path):
    fake = FakeRunner(stdout=json.dumps({"structured_output": {"verdict": "run"}}))
    ClaudeCli("opus", runner=fake).run(call(tmp_path))
    assert not any("Bash" in a for a in fake.argv)


def test_claude_falls_back_to_result_text(tmp_path):
    fake = FakeRunner(stdout=json.dumps({"result": json.dumps({"verdict": "reject"})}))
    assert ClaudeCli("opus", runner=fake).run(call(tmp_path)) == Verdictish(verdict="reject")


def test_codex_command_reads_last_message(tmp_path):
    fake = FakeRunner(last_message=json.dumps({"verdict": "run"}))
    out = CodexCli("terra", runner=fake).run(call(tmp_path))
    assert out == Verdictish(verdict="run")
    argv = fake.argv
    assert argv[:2] == ["codex", "exec"]
    assert argv[argv.index("-m") + 1] == "terra"
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    schema = json.loads(Path(argv[argv.index("--output-schema") + 1]).read_text())
    assert schema["additionalProperties"] is False


def test_nonzero_exit_raises(tmp_path):
    with pytest.raises(AgentError):
        ClaudeCli("opus", runner=FakeRunner(stdout="", returncode=1)).run(call(tmp_path))


def test_unparsable_output_raises(tmp_path):
    with pytest.raises(AgentError):
        ClaudeCli("opus", runner=FakeRunner(stdout="not json")).run(call(tmp_path))


def test_schema_violation_raises(tmp_path):
    with pytest.raises(AgentError):
        CodexCli("terra", runner=FakeRunner(last_message=json.dumps({"verdict": 5}))).run(call(tmp_path))


def test_codex_missing_last_message_raises(tmp_path):
    with pytest.raises(AgentError):
        CodexCli("terra", runner=FakeRunner()).run(call(tmp_path))


def test_make_backend():
    assert isinstance(make_backend(RoleConfig(cli="claude", model="opus")), ClaudeCli)
    assert isinstance(make_backend(RoleConfig(cli="codex", model="t")), CodexCli)


def test_relative_workdir_is_made_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "rel").mkdir()
    fake = FakeRunner(last_message=json.dumps({"verdict": "run"}))
    CodexCli("terra", runner=fake).run(AgentCall(prompt="p", workdir=Path("rel"), output_model=Verdictish))
    argv = fake.argv
    for flag in ("-C", "--output-schema", "-o"):
        assert Path(argv[argv.index(flag) + 1]).is_absolute(), flag
    assert fake.cwd.is_absolute()
