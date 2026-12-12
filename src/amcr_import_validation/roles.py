"""The three agent roles: build the prompt, run the backend, persist and check the output."""

import json
from importlib.resources import files
from pathlib import Path
from string import Template

import openpyxl
from pydantic import ValidationError

from amcr_import_validation.agents import AgentBackend, AgentCall, AgentError
from amcr_import_validation.batch import RoundDir
from amcr_import_validation.config import Config
from amcr_import_validation.db import READONLY_ROLE
from amcr_import_validation.models import Expected, GeneratorResult, HistoryEntry, LiveVerdict, StaticVerdict
from amcr_import_validation.webamcr import JobResult

HISTORY_LIMIT = 30
REPORT_MAX_ROWS = 2000


def _prompt(name: str, cfg: Config, rd: RoundDir, **extra: str) -> str:
    template = Template(files("amcr_import_validation.prompts").joinpath(f"{name}.md").read_text())
    return template.safe_substitute(
        webamcr_dir=str(cfg.webamcr_dir), export_sql_dir=str(cfg.export_sql_dir), round_dir=str(rd.path), **extra
    )


def db_command(cfg: Config) -> str:
    return f"docker exec {cfg.db_container} psql -U {READONLY_ROLE} -d {cfg.db_name} -X -A -c"


def run_generator(backend: AgentBackend, cfg: Config, rd: RoundDir, history: list[HistoryEntry]) -> GeneratorResult:
    recent = history[-HISTORY_LIMIT:]
    history_text = "\n".join(h.model_dump_json(exclude_none=True) for h in recent) or "(no previous rounds)"
    prompt = _prompt("generator", cfg, rd, history=history_text, db_cmd=db_command(cfg))
    result = backend.run(AgentCall(prompt=prompt, workdir=rd.path, output_model=GeneratorResult,
                                   read_dirs=[cfg.webamcr_dir, cfg.export_sql_dir], allow_db_shell=True))
    rd.generator_result_json.write_text(result.model_dump_json(indent=2))
    if not list(rd.batch_dir.glob("*.csv")):
        raise AgentError("generator wrote no batch/*.csv")
    if not rd.attack_md.exists():
        raise AgentError("generator wrote no attack.md")
    try:
        Expected.model_validate_json(rd.expected_json.read_text())
    except (OSError, ValidationError) as exc:
        raise AgentError(f"generator wrote no valid expected.json: {exc}") from exc
    return result


def run_static(backend: AgentBackend, cfg: Config, rd: RoundDir) -> StaticVerdict:
    verdict = backend.run(AgentCall(prompt=_prompt("static_evaluator", cfg, rd), workdir=rd.path,
                                    output_model=StaticVerdict))
    rd.static_verdict_json.write_text(verdict.model_dump_json(indent=2))
    return verdict


def xlsx_to_text(path: Path) -> str:
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises many types for corrupt files
        return f"(report unreadable: {type(exc).__name__}: {exc})"
    out: list[str] = []
    for ws in wb.worksheets:
        out.append(f"## sheet: {ws.title}")
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= REPORT_MAX_ROWS:
                out.append(f"... (truncated after {REPORT_MAX_ROWS} rows)")
                break
            out.append("\t".join("" if v is None else str(v) for v in row))
    return "\n".join(out)


def run_live(backend: AgentBackend, cfg: Config, rd: RoundDir, db_diff: dict, fedora_diff: dict,
             job: JobResult) -> LiveVerdict:
    rd.db_diff_json.write_text(json.dumps(db_diff, indent=2, ensure_ascii=False, default=str))
    rd.fedora_diff_json.write_text(json.dumps(fedora_diff, indent=2, ensure_ascii=False, default=str))
    rd.job_json.write_text(job.model_dump_json(indent=2))
    if rd.report_xlsx.exists():
        (rd.path / "report.txt").write_text(xlsx_to_text(rd.report_xlsx))
    verdict = backend.run(AgentCall(prompt=_prompt("live_evaluator", cfg, rd), workdir=rd.path,
                                    output_model=LiveVerdict))
    rd.live_verdict_json.write_text(verdict.model_dump_json(indent=2))
    return verdict
