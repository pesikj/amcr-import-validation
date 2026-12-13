"""The round loop: generate -> static evaluate -> run live -> live evaluate -> record."""

import json
import logging
import subprocess
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from amcr_import_validation.agents import AgentError, make_backend
from amcr_import_validation.batch import RoundDir, batch_idents, round_dir, zip_batch
from amcr_import_validation.config import Config
from amcr_import_validation.db import PsqlDocker, ensure_readonly_role
from amcr_import_validation.fedora import diff_fedora, fedora_snapshot
from amcr_import_validation.maintenance import is_maintenance_on
from amcr_import_validation.models import Expected, HistoryEntry, LiveVerdict
from amcr_import_validation.roles import run_generator, run_live, run_static
from amcr_import_validation.snapshot import db_snapshot, diff_snapshots
from amcr_import_validation.webamcr import PreconditionError, UploadRejected, WebamcrClient

log = logging.getLogger(__name__)

LOG_CONTAINERS = ("aiscr-webamcr-web-1", "aiscr-webamcr-celery_worker-1")
LOG_TAIL_LINES = 3000


class Deps(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    cfg: Config
    generator: Any
    static_evaluator: Any
    live_evaluator: Any
    client: Any
    snapshot_fn: Callable[[dict[str, list[str]]], dict]
    fedora_fn: Callable[[list[str]], dict]
    maintenance_fn: Callable[[], bool]
    logs_fn: Callable[[datetime], str]


def docker_logs(since: datetime) -> str:
    parts = []
    for container in LOG_CONTAINERS:
        proc = subprocess.run(
            ["docker", "logs", "--since", since.isoformat(), "--tail", str(LOG_TAIL_LINES), container],
            capture_output=True, text=True, timeout=120,
        )
        parts.append(f"===== {container} =====\n{proc.stdout}{proc.stderr}")
    return "\n".join(parts)


def default_deps(cfg: Config) -> Deps:
    db = PsqlDocker(cfg.db_container, cfg.db_name)
    ensure_readonly_role(cfg.db_container, cfg.db_name)
    auth = (cfg.fedora_user, cfg.fedora_password) if cfg.fedora_user else None
    client = WebamcrClient(cfg.base_url, cfg.admin_user, cfg.admin_password)
    client.login()
    return Deps(
        cfg=cfg,
        generator=make_backend(cfg.roles["generator"], cfg.db_container),
        static_evaluator=make_backend(cfg.roles["static_evaluator"], cfg.db_container),
        live_evaluator=make_backend(cfg.roles["live_evaluator"], cfg.db_container),
        client=client,
        snapshot_fn=lambda idents: db_snapshot(db, cfg.export_sql_dir, idents),
        fedora_fn=lambda idents: fedora_snapshot(cfg.fedora_base_url, auth, idents),
        maintenance_fn=lambda: is_maintenance_on(db),
        logs_fn=docker_logs,
    )


def _dump(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def _fail(rd: RoundDir, entry: HistoryEntry, exc: BaseException) -> HistoryEntry:
    text = "".join(traceback.format_exception(exc))
    if isinstance(exc, AgentError):
        text += f"\n----- agent stdout -----\n{exc.stdout}\n----- agent stderr -----\n{exc.stderr}\n"
    rd.error_txt.write_text(text)
    log.warning("Round %d: %s — %s (details: %s)", entry.round, entry.stage, entry.reason, rd.error_txt)
    return entry


def run_round(n: int, run_dir: Path, deps: Deps, history: list[HistoryEntry],
              earlier: list[tuple[str, HistoryEntry]] = ()) -> HistoryEntry:
    cfg, rd = deps.cfg, round_dir(run_dir, n)
    rd.path.mkdir(parents=True, exist_ok=True)
    attack_id = title = None
    t0 = time.monotonic()

    def step(msg: str, *args) -> None:
        log.info("Round %d [%4.0fs]: " + msg, n, time.monotonic() - t0, *args)

    try:
        step("generating attack (%s %s) …", cfg.roles["generator"].cli, cfg.roles["generator"].model)
        gen = run_generator(deps.generator, cfg, rd, history, earlier)
        attack_id, title = gen.attack_id, gen.title
        zip_batch(rd)
        step("attack '%s' — %s", attack_id, title)
        step("static evaluation (%s %s) …", cfg.roles["static_evaluator"].cli, cfg.roles["static_evaluator"].model)
        static = run_static(deps.static_evaluator, cfg, rd)
        step("static verdict %s (confidence %.2f): %s", static.verdict, static.confidence, static.predicted_failure)
        if static.verdict == "reject":
            step("skipping live run")
            return HistoryEntry(round=n, attack_id=attack_id, title=title, stage="static_rejected",
                                reason=static.predicted_failure or static.reasoning)

        if not deps.maintenance_fn():
            raise PreconditionError("maintenance mode is off: switch it on in webamcr before running live rounds")
        expected = Expected.model_validate_json(rd.expected_json.read_text())
        idents = batch_idents(rd)
        all_idents = sorted({i for values in idents.values() for i in values})
        step("snapshot before (%d idents in %d files) …", len(all_idents), len(idents))
        pre, pre_fedora = deps.snapshot_fn(idents), deps.fedora_fn(all_idents)
        _dump(rd.pre_snapshot_json, pre)
        _dump(rd.pre_fedora_json, pre_fedora)

        started = datetime.now(UTC)
        step("running import (%s, continue_on_error=%s) …", expected.performed_action, expected.continue_on_error)
        try:
            job = deps.client.run_job(rd.zip_path, expected.performed_action, expected.null_values,
                                      expected.continue_on_error, cfg.stuck_timeout_s, cfg.poll_interval_s)
        except UploadRejected as exc:
            return _fail(rd, HistoryEntry(round=n, attack_id=attack_id, title=title, stage="upload_rejected",
                                          reason=str(exc)), exc)
        step("import ended: phase %s%s%s", job.final_phase, ", STUCK" if job.stuck else "",
             f", start error: {job.start_error}" if job.start_error else "")
        if job.job_id:
            deps.client.download_report(job.job_id, rd.report_xlsx)
        step("snapshot after …")

        post, post_fedora = deps.snapshot_fn(idents), deps.fedora_fn(all_idents)
        _dump(rd.post_snapshot_json, post)
        _dump(rd.post_fedora_json, post_fedora)
        rd.logs_txt.write_text(deps.logs_fn(started))

        step("live evaluation (%s %s) …", cfg.roles["live_evaluator"].cli, cfg.roles["live_evaluator"].model)
        live = run_live(deps.live_evaluator, cfg, rd, diff_snapshots(pre, post), diff_fedora(pre_fedora, post_fedora),
                        job)
        step("live verdict %s / %s: %s", live.outcome, live.category, live.summary)
        return HistoryEntry(round=n, attack_id=attack_id, title=title, stage="live", outcome=live.outcome,
                            category=live.category, summary=live.summary)
    except PreconditionError:
        raise
    except AgentError as exc:
        return _fail(rd, HistoryEntry(round=n, attack_id=attack_id, title=title, stage="agent_error",
                                      reason=str(exc)[:500]), exc)
    except Exception as exc:
        return _fail(rd, HistoryEntry(round=n, attack_id=attack_id, title=title, stage="tool_error",
                                      reason=f"{type(exc).__name__}: {exc}"[:500]), exc)


def _read_history(path: Path) -> list[HistoryEntry]:
    if not path.exists():
        return []
    return [HistoryEntry.model_validate_json(line) for line in path.read_text().splitlines() if line.strip()]


def read_earlier_runs(runs_dir: Path, exclude: Path) -> list[tuple[str, HistoryEntry]]:
    """History entries of every run in ``runs_dir`` except ``exclude``, oldest run first.

    Unreadable lines are skipped (with a warning): an old run must not stop a new one.
    """
    entries: list[tuple[str, HistoryEntry]] = []
    if not runs_dir.is_dir():
        return entries
    for path in sorted(runs_dir.glob("*/history.jsonl")):
        if path.parent.resolve() == exclude.resolve():
            continue
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            try:
                entries.append((path.parent.name, HistoryEntry.model_validate_json(line)))
            except ValueError as exc:
                log.warning("Skipping unreadable line in %s: %s", path, exc)
    return entries


def write_findings(run_dir: Path, history: list[HistoryEntry]) -> None:
    def verdict(e: HistoryEntry) -> LiveVerdict | None:
        p = round_dir(run_dir, e.round).live_verdict_json
        return LiveVerdict.model_validate_json(p.read_text()) if p.exists() else None

    def table(entries: list[HistoryEntry]) -> list[str]:
        rows = ["| Round | Category | Attack | Summary |", "|---|---|---|---|"]
        for e in entries:
            v = verdict(e)
            link = f"[round-{e.round:03d}](round-{e.round:03d}/)"
            rows.append(f"| {link} | {e.category} | {e.title} | {(v.summary if v else e.summary) or ''} |")
        return rows

    bugs = [e for e in history if e.outcome == "code_bug"]
    unclear = [e for e in history if e.outcome == "unclear_intent"]
    counts: dict[str, int] = {}
    for e in history:
        key = e.stage if e.stage != "live" else f"live: {e.outcome}"
        counts[key] = counts.get(key, 0) + 1

    lines = [f"# Import break-testing findings — {run_dir.name}", "", f"Rounds: {len(history)}", "",
             f"## Bugs ({len(bugs)})", ""]
    lines += table(bugs) if bugs else ["None yet."]
    lines += ["", f"## Needs human judgement ({len(unclear)})", ""]
    lines += table(unclear) if unclear else ["None."]
    lines += ["", "## Rounds by outcome", ""] + [f"- {k}: {v}" for k, v in sorted(counts.items())]
    (run_dir / "findings.md").write_text("\n".join(lines) + "\n")


def run(cfg: Config, rounds: int, max_minutes: float, run_dir: Path | None = None, deps: Deps | None = None,
        clock: Callable[[], float] = time.monotonic) -> Path:
    """Run up to ``rounds`` rounds or ``max_minutes``; returns the run directory.

    Raises ``PreconditionError`` (after writing findings.md) when the stack is not ready.
    """
    run_dir = run_dir or cfg.runs_dir / datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    history_path = run_dir / "history.jsonl"
    history = _read_history(history_path)
    earlier = read_earlier_runs(cfg.runs_dir, run_dir)
    log.info("Run directory %s (%d previous rounds, %d rounds in earlier runs)", run_dir, len(history), len(earlier))
    deps = deps or default_deps(cfg)
    start = clock()
    first = max((int(p.name.removeprefix("round-")) for p in run_dir.glob("round-*")), default=0) + 1
    try:
        for n in range(first, first + rounds):
            if clock() - start > max_minutes * 60:
                log.info("Time budget of %s min reached, stopping", max_minutes)
                break
            entry = run_round(n, run_dir, deps, history, earlier)
            history.append(entry)
            with history_path.open("a") as fh:
                fh.write(entry.model_dump_json() + "\n")
            write_findings(run_dir, history)
            bugs = sum(1 for e in history if e.outcome == "code_bug")
            log.info("Round %d done: %s%s — %d bug(s) so far", n, entry.stage,
                     f" / {entry.outcome}" if entry.outcome else "", bugs)
    finally:
        write_findings(run_dir, history)
    return run_dir
