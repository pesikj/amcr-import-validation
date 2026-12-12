"""Headless CLI backends (Claude Code, Codex) that return a validated pydantic model."""

import json
import logging
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from amcr_import_validation.config import RoleConfig
from amcr_import_validation.db import READONLY_ROLE

Runner = Callable[[list[str], str, Path], subprocess.CompletedProcess]

log = logging.getLogger(__name__)

DB_CONTAINER = "aiscr-webamcr-db-1"
AGENT_TIMEOUT_S = 3600


class AgentError(Exception):
    def __init__(self, message: str, stdout: str = "", stderr: str = "", returncode: int | None = None):
        super().__init__(message)
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


class AgentCall(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    prompt: str
    workdir: Path
    output_model: type[BaseModel]
    read_dirs: list[Path] = []
    allow_db_shell: bool = False

    @field_validator("workdir", "read_dirs")
    @classmethod
    def _absolute(cls, value):
        # CLIs are started with cwd=workdir, so relative paths would resolve twice.
        if isinstance(value, list):
            return [Path(v).resolve() for v in value]
        return Path(value).resolve()


class AgentBackend(Protocol):
    def run(self, call: AgentCall) -> BaseModel: ...


def default_runner(argv: list[str], stdin: str, cwd: Path) -> subprocess.CompletedProcess:
    started = time.monotonic()
    log.debug("running %s in %s", " ".join(argv[:2]), cwd)
    proc = subprocess.run(argv, input=stdin, cwd=cwd, capture_output=True, text=True, timeout=AGENT_TIMEOUT_S)
    log.debug("%s finished in %.0fs (exit %d)", " ".join(argv[:2]), time.monotonic() - started, proc.returncode)
    return proc


def _validate(model: type[BaseModel], data: object, proc: subprocess.CompletedProcess) -> BaseModel:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise AgentError(f"agent output does not match {model.__name__}: {exc}", proc.stdout, proc.stderr) from exc


def _check_exit(proc: subprocess.CompletedProcess, name: str) -> None:
    if proc.returncode != 0:
        raise AgentError(f"{name} exited with {proc.returncode}", proc.stdout, proc.stderr, proc.returncode)


class ClaudeCli:
    def __init__(self, model: str, runner: Runner = default_runner, db_container: str = DB_CONTAINER):
        self.model, self.runner, self.db_container = model, runner, db_container

    def command(self, call: AgentCall) -> list[str]:
        # Read anywhere; write only inside the working (round) directory. Unscoped Write/Edit
        # rules would allow writing anywhere, including the system under test.
        tools = ["Read", "Grep", "Glob", "Write(./**)", "Edit(./**)"]
        if call.allow_db_shell:
            tools.append(f"Bash(docker exec {self.db_container} psql -U {READONLY_ROLE}:*)")
        argv = [
            "claude", "-p",
            "--model", self.model,
            "--output-format", "json",
            "--json-schema", json.dumps(call.output_model.model_json_schema()),
            "--permission-mode", "default",
            "--allowedTools", ",".join(tools),
        ]
        return argv

    def run(self, call: AgentCall) -> BaseModel:
        proc = self.runner(self.command(call), call.prompt, call.workdir)
        _check_exit(proc, "claude")
        try:
            envelope = json.loads(proc.stdout)
            data = envelope.get("structured_output")
            if data is None:
                data = json.loads(envelope["result"])
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
            raise AgentError(f"unparsable claude output: {exc}", proc.stdout, proc.stderr) from exc
        return _validate(call.output_model, data, proc)


class CodexCli:
    def __init__(self, model: str, runner: Runner = default_runner):
        self.model, self.runner = model, runner

    def run(self, call: AgentCall) -> BaseModel:
        schema_path = call.workdir / ".output_schema.json"
        last_path = call.workdir / ".last_message.json"
        schema_path.write_text(json.dumps(call.output_model.model_json_schema()))
        last_path.unlink(missing_ok=True)
        argv = [
            "codex", "exec",
            "-m", self.model,
            "--sandbox", "read-only",
            "--skip-git-repo-check",
            "-C", str(call.workdir),
            "--output-schema", str(schema_path),
            "-o", str(last_path),
            "-",
        ]
        proc = self.runner(argv, call.prompt, call.workdir)
        _check_exit(proc, "codex")
        try:
            data = json.loads(last_path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise AgentError(f"unparsable codex output: {exc}", proc.stdout, proc.stderr) from exc
        return _validate(call.output_model, data, proc)


def make_backend(role: RoleConfig, db_container: str = DB_CONTAINER) -> AgentBackend:
    if role.cli == "claude":
        return ClaudeCli(role.model, db_container=db_container)
    return CodexCli(role.model)
