# AMCR Import Break-Testing Agents Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local Python tool that loops: Claude Opus generates an import batch meant to break the `aiscr-webamcr` bulk import, Codex Terra statically evaluates it, the tool runs promising batches against the local stack, snapshots Postgres + Fedora before/after, and Codex Terra judges whether the import misbehaved.

**Architecture:** Deterministic Python orchestrator (`src/amcr_import_validation/`) owns all I/O with the stack (HTTP admin, Postgres, Fedora; no direct Redis access). LLM roles are invoked through headless CLIs (`claude -p`, `codex exec`) behind one `AgentBackend` interface returning schema-validated JSON. Every round writes its artifacts into `runs/<ts>/round-NNN/`.

**Tech Stack:** Python 3.15, uv, pydantic 2 + pydantic-settings, httpx, psycopg[binary] 3, pytest, pytest-httpx not used (use `httpx.MockTransport`).

**Spec:** `docs/superpowers/specs/2026-12-12-import-break-agents-design.md`

## Global Constraints

- All data/config types are pydantic v2 `BaseModel`s (no `dataclasses`); JSON in/out via `model_validate_json` / `model_dump_json`; agent output schemas generated with `model_json_schema()`.
- Python `>=3.15`; package `amcr_import_validation` under `src/`; console script `amcr-import-validation`.
- Webamcr base URL default `http://localhost:8000`; login `POST /accounts/login/` with fields `username` (the user's email — `USERNAME_FIELD = "email"`), `password`, `csrfmiddlewaretoken`.
- Upload `POST /admin/import-data/` multipart: `data_file` (zip), `performed_action` ∈ `insert|update|delete`, `null_values` (str, ≤200 chars, optional), `continue_on_error` (checkbox: send `"on"` or omit), `csrfmiddlewaretoken`.
- Progress `GET /data-import-progress/<job_id>` → JSON with `phase`, `status`, `status_message`, `failure_reason`, `invalid_records`, `validation_results`, `serialized_results`, `report_saved_path`, … ; approve `POST /data-import-start/<job_id>`; cancel `POST /data-import-cancel/<job_id>`; report `GET /data-import-progress-report/<job_id>` (xlsx). AJAX POSTs need header `X-CSRFToken`.
- Phases: `validating`, `awaiting_approval`, `importing`, terminal = `finished|stopped|canceled|failed`.
- Credentials and endpoints come only from env: `AMCR_BASE_URL`, `AMCR_ADMIN_USER`, `AMCR_ADMIN_PASSWORD`, `AMCR_DB_DSN` (default `postgresql://postgres@localhost:5432/aiscrrestore`), `AMCR_FEDORA_BASE_URL` (default `http://localhost:8081/rest/AMCR`), `AMCR_FEDORA_USER`, `AMCR_FEDORA_PASSWORD`. Never write secrets into `runs/`.
- Paths: `AMCR_WEBAMCR_DIR` default `/Users/jiripesik/repositories/aiscr-webamcr`, `AMCR_EXPORT_SQL_DIR` default `/Users/jiripesik/repositories/amcr-import-test/import_export_dotazy`.
- Models via config (`config.toml`, `[roles.generator] cli="claude" model="opus"`, `[roles.static_evaluator] cli="codex" model="<Codex Terra id>"`, `[roles.live_evaluator]` same). Any role may use either CLI.
- Orchestrator never resets DB, Redis, or Fedora; never toggles maintenance.
- Generator DB access is read-only: `docker exec aiscr-webamcr-db-1 psql -U postgres -d aiscrrestore -v ON_ERROR_STOP=1 -c "BEGIN READ ONLY; ...; ROLLBACK;"`. Codex evaluators run `--sandbox read-only`, no network.
- `runs/` is gitignored.

## Review Focus

1. **Stuck job** — phase unchanged past `stuck_timeout_s` (default 600) → recorded as `stuck`, job cancelled, round continues to snapshot + live evaluation (not a crash of the tool). Test in Task 4.
2. **Agent returns invalid / non-JSON output or exits non-zero** → round marked `agent_error`, artifacts kept, loop continues to next round. Test in Task 2 and Task 7.
3. **Upload rejected before a job exists** (maintenance off, lock busy, form error) → no job id parsed; tool raises `PreconditionError` for maintenance/lock (stops the run with message) and records `upload_rejected` for form errors. Test in Task 4.
4. **Batch references idents that do not exist / CSV first column empty** → snapshot handles missing keys (records `null`) instead of crashing. Test in Task 5.
5. **Fedora object absent before and created after (or vice versa)** → diff reports `added`/`removed`, not an exception on 404. Test in Task 6.

---

## File Structure

```
src/amcr_import_validation/
  __init__.py          main() -> cli.main
  config.py            Config (pydantic-settings), load from env + config.toml
  agents.py            AgentBackend, ClaudeCli, CodexCli, AgentError
  models.py            pydantic models for agent outputs + history: Expected, GeneratorResult, StaticVerdict, LiveVerdict, HistoryEntry
  batch.py             RoundDir paths, read batch CSVs, collect idents per file
  webamcr.py           WebamcrClient, JobResult, PreconditionError
  maintenance.py       is_maintenance_on(dsn) SQL check
  snapshot.py          db_snapshot(), diff_snapshots()
  fedora.py            fedora_snapshot()
  prompts/             generator.md, static_evaluator.md, live_evaluator.md
  roles.py             run_generator(), run_static(), run_live()
  orchestrator.py      run_round(), run(), history + findings.md
  cli.py               argparse entry
tests/                 one test file per module
config.toml            default role config
```

---

### Task 1: Project scaffold and config

**Files:**
- Modify: `pyproject.toml`, `.gitignore`, `src/amcr_import_validation/__init__.py`
- Create: `src/amcr_import_validation/config.py`, `config.toml`, `tests/test_config.py`

**Interfaces:**
- Produces:
  - `class RoleConfig(BaseModel, frozen=True): cli: Literal["claude","codex"]; model: str`
  - `class Config(BaseSettings, frozen=True)` with env prefix `AMCR_` and fields `(base_url: str, admin_user: str, admin_password: str, db_dsn: str, fedora_base_url: str, fedora_user: str, fedora_password: str, webamcr_dir: Path, export_sql_dir: Path, runs_dir: Path, roles: dict[str, RoleConfig], stuck_timeout_s: int = 600, poll_interval_s: float = 3.0, db_container: str = "aiscr-webamcr-db-1")`
  - `load_config(config_path: Path, env: Mapping[str, str]) -> Config` — roles and tuning values from TOML, the rest from `env`; raises `ValueError` naming each missing required env var (`AMCR_ADMIN_USER`, `AMCR_ADMIN_PASSWORD`) (convert pydantic `ValidationError`).

- [ ] **Step 1:** Add deps with `uv add pydantic pydantic-settings httpx "psycopg[binary]"` and `uv add --dev pytest`; add `runs/` and `.env` to `.gitignore`. Write `config.toml` with roles `generator` (claude/opus), `static_evaluator` and `live_evaluator` (codex/`codex-terra` placeholder — user fills exact id).
- [ ] **Step 2: Write failing tests**

```python
def test_load_config_defaults(tmp_path):
    cfg = load_config(write_toml(tmp_path), {"AMCR_ADMIN_USER": "a@b.cz", "AMCR_ADMIN_PASSWORD": "x"})
    assert cfg.base_url == "http://localhost:8000"
    assert cfg.fedora_base_url == "http://localhost:8081/rest/AMCR"
    assert cfg.roles["generator"] == RoleConfig(cli="claude", model="opus")
    assert cfg.stuck_timeout_s == 600

def test_load_config_missing_credentials(tmp_path):
    with pytest.raises(ValueError, match="AMCR_ADMIN_USER.*AMCR_ADMIN_PASSWORD"):
        load_config(write_toml(tmp_path), {})

def test_unknown_cli_rejected(tmp_path): ...  # roles.generator.cli = "gpt" -> ValueError
```

- [ ] **Step 3:** Run `uv run pytest tests/test_config.py -v` → FAIL (import error).
- [ ] **Step 4:** Implement `load_config` with `tomllib`.
- [ ] **Step 5:** Run → PASS. Commit `feat: project scaffold and config`.

---

### Task 2: Agent backends

**Files:**
- Create: `src/amcr_import_validation/agents.py`, `tests/test_agents.py`

**Interfaces:**
- Consumes: `RoleConfig`.
- Produces:
  - `class AgentError(Exception)` (carries `stdout`, `stderr`, `returncode`).
  - `class AgentCall(BaseModel): prompt: str; workdir: Path; output_model: type[BaseModel]; read_dirs: list[Path] = []; allow_db_shell: bool = False`
  - `class AgentBackend(Protocol): def run(self, call: AgentCall) -> BaseModel` (returns an instance of `call.output_model`)
  - `ClaudeCli(model: str, runner: Callable[[list[str], str | None, Path], CompletedProcess] = default_runner)` — command: `claude -p --model <model> --output-format json --json-schema <json.dumps(output_model.model_json_schema())> --permission-mode acceptEdits --add-dir <each read_dir> --allowedTools "Read,Grep,Glob,Write,Edit" [+ "Bash(docker exec <db_container> psql:*)" when allow_db_shell]`, prompt on stdin, `cwd=workdir`. Parse stdout JSON; structured result is in `structured_output` (fallback: parse `result` as JSON).
  - `CodexCli(model: str, runner=...)` — command: `codex exec -m <model> --sandbox read-only --skip-git-repo-check -C <workdir> --output-schema <workdir>/.output_schema.json (written from `output_model.model_json_schema()`) -o <workdir>/.last_message.json -` (prompt on stdin; `read_dirs` passed as `--add-dir` is *not* used because sandbox is read-only — instead the prompt names absolute paths, readable under read-only sandbox). Parse `.last_message.json`.
  - `make_backend(role: RoleConfig) -> AgentBackend`
  - Both parse with `output_model.model_validate(...)`; non-zero exit, unparsable output, or pydantic `ValidationError` → `AgentError`.

- [ ] **Step 1: Write failing tests** using a fake `runner` that records argv and returns canned stdout:

```python
def test_claude_command_and_parse(tmp_path):
    fake = FakeRunner(stdout=json.dumps({"structured_output": {"verdict": "run"}}))
    out = ClaudeCli("opus", runner=fake).run(AgentCall("p", tmp_path, schema(tmp_path), [Path("/x")], allow_db_shell=True))
    assert out == {"verdict": "run"}
    argv = fake.argv
    assert argv[:2] == ["claude", "-p"] and "--model" in argv and "opus" in argv
    assert any("Bash(docker exec aiscr-webamcr-db-1 psql:*)" in a for a in argv)

def test_codex_command_reads_last_message(tmp_path): ...  # fake writes .last_message.json; asserts "--sandbox","read-only", "-m", model
def test_nonzero_exit_raises(tmp_path): ...                # returncode=1 -> AgentError
def test_schema_violation_raises(tmp_path): ...            # {"verdict": 5} -> AgentError
```

- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5: Manual smoke** (not in CI): `uv run python -c "..."` calling each backend with `output_model` `class Ok(BaseModel): ok: bool` and prompt "Return ok=true". Expected: `Ok(ok=True)` from both. Adjust flag spelling if a CLI rejects one, and record the fix in the test.
- [ ] **Step 6:** Commit `feat: claude and codex CLI backends`.

---

### Task 3: Output models and batch/round directory model

**Files:**
- Create: `src/amcr_import_validation/models.py`, `src/amcr_import_validation/batch.py`, `tests/test_models.py`, `tests/test_batch.py`

**Interfaces:**
- Produces:
  - Pydantic models in `models.py`, all with `model_config = ConfigDict(extra="forbid")` (enums as `Literal`):
    - `Expected`: `{performed_action: insert|update|delete, continue_on_error: bool, null_values: string, batch_outcome: "accepted"|"rejected_at_validation"|"partially_accepted", records: [{file: str, ident: str, outcome: "created"|"updated"|"deleted"|"untouched"|"rejected", fields?: object, reason?: str}], side_effects?: [str]}`
    - `GeneratorResult`: `{attack_id: str (slug), title: str, hypothesis: str, files: [str]}` (the generator also writes files to disk, see Task 7)
    - `StaticVerdict`: `{verdict: "run"|"reject", confidence: number 0..1, predicted_failure: str, reasoning: str, code_refs: [str]}`
    - `LiveVerdict`: `{outcome: "code_bug"|"wrong_expectation"|"unclear_intent"|"ok", category: "crash"|"stuck"|"not_saved"|"wrong_update"|"wrong_delete"|"validation_gap"|"false_rejection"|"report_wrong"|"db_fedora_divergence"|"other", summary: str, evidence: [str], expected_vs_actual: str, code_refs: [str]}`
  - `class RoundDir(BaseModel, frozen=True): path: Path` with properties `batch_dir`, `zip_path`, `attack_md`, `expected_json`, `static_verdict_json`, `pre_snapshot_json`, `post_snapshot_json`, `pre_fedora_json`, `post_fedora_json`, `job_json`, `report_xlsx`, `logs_txt`, `live_verdict_json` (filenames as in spec), `round_dir(run_dir: Path, n: int) -> RoundDir` → `round-001` etc.
  - `zip_batch(rd: RoundDir) -> Path` — zips `batch_dir/*.csv` flat into `batch.zip`.
  - `batch_idents(rd: RoundDir) -> dict[str, list[str]]` — mapper key (csv stem) → values of the **first column** of each row (raw bytes decoded with `errors="replace"`, since attacks may use bad encoding); empty values skipped.

- [ ] **Step 1: Failing tests**: `test_round_dir_naming` (`round-007`), `test_zip_batch_flat` (zip namelist == `["a.csv","b.csv"]`), `test_batch_idents_first_column`, `test_batch_idents_bad_encoding_does_not_crash` (write `b"\xff\xfe..."`), `test_batch_idents_skips_empty` (Review Focus 4), `test_models_reject_bad_enum` (`StaticVerdict(verdict="maybe", …)` → `ValidationError`), `test_models_reject_extra_fields`, `test_model_json_schema_is_closed_object` (each model's `model_json_schema()` has `type: object` and `additionalProperties: false`, which `codex --output-schema` requires).
- [ ] **Step 2–4:** fail → implement → pass. **Step 5:** Commit `feat: round artifacts and schemas`.

---

### Task 4: Webamcr HTTP client and maintenance check

**Files:**
- Create: `src/amcr_import_validation/webamcr.py`, `src/amcr_import_validation/maintenance.py`, `tests/test_webamcr.py`, `tests/test_maintenance.py`

**Interfaces:**
- Consumes: `Config`.
- Produces:
  - `class PreconditionError(Exception)` (maintenance off, lock busy, login failed — stops the run)
  - `class UploadRejected(Exception)` (form/validation error before a job exists — round-level)
  - `class JobResult(BaseModel): job_id: str | None; final_phase: str | None; stuck: bool = False; upload_rejected: bool = False; upload_error: str | None = None; approved: bool = False; progress_history: list[dict] = []; last_progress: dict | None = None` (persist with `model_dump_json`).
  - `class WebamcrClient(base_url, user, password, transport: httpx.BaseTransport | None = None, clock=time.monotonic, sleep=time.sleep)`:
    - `login() -> None` — GET login page, extract `csrfmiddlewaretoken`, POST; failure (still on login page) → `PreconditionError("login failed")`.
    - `upload(zip_path, performed_action, null_values, continue_on_error) -> str` — GET `/admin/import-data/` for CSRF, POST multipart; extract job id from response HTML (regex for `data-import-progress/<id>`; the polling UI embeds it). If no job id: if page indicates lock busy or maintenance off → `PreconditionError`; otherwise raise `UploadRejected(message)` with the form error text.
    - `progress(job_id) -> dict`, `start(job_id) -> None` (non-2xx → record in `JobResult`, no raise), `cancel(job_id) -> None`, `download_report(job_id, dest: Path) -> bool`.
    - `run_job(zip_path, expected: dict, stuck_timeout_s, poll_interval_s) -> JobResult` — upload; poll until `awaiting_approval` → `start`; poll until terminal phase. Track time since last change of `(phase, finished_record_count, validation_cursor)`; if > `stuck_timeout_s` → `cancel`, `stuck=True`. If validation ends in a terminal phase without approval, return that.
  - `is_maintenance_on(dsn: str, now: datetime) -> bool` — replicates `core/utils.py:1664`: latest `odstavky_systemu` row with `info_od <= today AND status` ordered by `datum_odstavky DESC, cas_odstavky DESC`; true iff `datum_odstavky + cas_odstavky <= now` (Europe/Prague). Note in docstring: webamcr caches this for up to 600 s, so a freshly enabled maintenance may not be visible yet — the upload's own precondition error covers that.

- [ ] **Step 1: Failing tests** with `httpx.MockTransport` scripting responses and a fake clock:
  - `test_happy_path_approves_and_finishes`: progress sequence `validating → awaiting_approval → importing → finished`; assert `start` called once with `X-CSRFToken`, `final_phase == "finished"`, `approved`.
  - `test_validation_failed_no_approval`: `validating → failed` → `approved is False`, `final_phase == "failed"`.
  - `test_stuck_cancels` (Review Focus 1): phase stays `importing` with unchanged cursor while fake clock passes 601 s → `stuck is True`, cancel endpoint hit.
  - `test_upload_maintenance_off_raises_precondition` (Review Focus 3).
  - `test_upload_form_error_rejected`: response without job id containing an errorlist → `UploadRejected`.
  - `test_login_failure`.
  - `test_is_maintenance_on` — mark `@pytest.mark.live` (needs DB); unit-test the pure `_is_active(datum, cas, now)` helper instead for both branches.
- [ ] **Step 2–4:** fail → implement → pass.
- [ ] **Step 5: Live check** (with stack up, maintenance on, env set): `uv run python -m amcr_import_validation.webamcr --smoke` logs in and fetches `/admin/import-data/`; expected: prints `login ok, maintenance=<bool>`. Before writing the job-id regex, confirm against the real polling page HTML (`templates/admin/import_data/`) and adjust the test fixture to that real markup.
- [ ] **Step 6:** Commit `feat: webamcr import client`.

---

### Task 5: Postgres snapshot and diff

**Files:**
- Create: `src/amcr_import_validation/snapshot.py`, `tests/test_snapshot.py`

**Interfaces:**
- Consumes: `batch_idents()`, `Config.db_dsn`, `Config.export_sql_dir`.
- Produces:
  - `db_snapshot(dsn: str, export_sql_dir: Path, idents: dict[str, list[str]]) -> dict` → `{"records": {mapper_key: {ident: row_dict | None}}, "table_counts": {table: int}, "errors": {mapper_key: str}}`.
    - Records: for each mapper key with `<key>.sql` present, run `SELECT * FROM (<export sql without trailing ;>) q WHERE q.<first column> = ANY(%s)` in a READ ONLY transaction; idents not returned → `None`. Missing SQL file or SQL error → entry in `errors`, never raise.
    - Table counts: exact `count(*)` for every table in schema `public` (catches cascades and stray rows).
    - Values JSON-serialised (`default=str`).
  - `diff_snapshots(pre: dict, post: dict) -> dict` → `{"records": {key: {ident: {"before": .., "after": .., "changed_fields": [..]}}}, "table_counts": {table: {"before": n, "after": m}}}` containing only differences.

- [ ] **Step 1: Failing tests** (pure, no DB): `test_diff_reports_changed_fields`, `test_diff_created_and_deleted` (`None` ↔ row), `test_diff_table_counts_only_changed`, `test_snapshot_missing_ident_is_none` and `test_snapshot_missing_sql_recorded_in_errors` (Review Focus 4) using a fake query function injected via `db_snapshot(..., query=fake)`.
- [ ] **Step 2–4:** fail → implement → pass.
- [ ] **Step 5: Live check** `@pytest.mark.live` `test_live_snapshot_dokumenty`: pick 2 real `dokumenty` idents from DB, snapshot, assert both non-null. Run `uv run pytest -m live tests/test_snapshot.py`.
- [ ] **Step 6:** Commit `feat: postgres snapshot and diff`.

---

### Task 6: Fedora snapshot

**Files:**
- Create: `src/amcr_import_validation/fedora.py`, `tests/test_fedora.py`

**Interfaces:**
- Produces:
  - `fedora_snapshot(base_url: str, auth: tuple[str, str] | None, idents: Iterable[str], transport=None) -> dict` → `{ident: None | {"container_etag": str, "metadata_sha256": str | None, "children": sorted list of child paths (from LDP `ldp:contains`, `Accept: application/ld+json`)}}` for `{base}/record/{ident}` and `{base}/record/{ident}/metadata`. 404 → `None`; other errors → `{"error": "<status/text>"}`.
  - `diff_fedora(pre: dict, post: dict) -> dict` → `{ident: {"change": "added"|"removed"|"modified", "before": .., "after": ..}}`.
  - Snapshot idents = union of all values of `batch_idents()` (non-record idents simply 404).

- [ ] **Step 1: Failing tests** with `MockTransport`: `test_absent_then_present_is_added` (Review Focus 5), `test_removed`, `test_metadata_change_is_modified`, `test_server_error_recorded_not_raised`.
- [ ] **Step 2–4:** fail → implement → pass.
- [ ] **Step 5: Live check**: snapshot one known `dokument` ident from local Fedora; expected non-null with `metadata_sha256`. Get Fedora credentials from `aiscr-webamcr/secrets*.json` keys `FEDORA_ADMIN_USER`/`FEDORA_ADMIN_USER_PASSWORD` into env (do not copy into repo).
- [ ] **Step 6:** Commit `feat: fedora snapshot`.

---

### Task 7: Role prompts and role runners

**Files:**
- Create: `src/amcr_import_validation/prompts/{generator,static_evaluator,live_evaluator}.md`, `src/amcr_import_validation/roles.py`, `tests/test_roles.py`

**Interfaces:**
- Consumes: `AgentBackend`, `AgentCall`, `RoundDir`, schemas, `Config`.
- Produces:
  - `run_generator(backend, cfg, rd: RoundDir, history: list[HistoryEntry]) -> GeneratorResult` — prompt from `generator.md` with placeholders `{webamcr_dir}`, `{export_sql_dir}`, `{round_dir}`, `{history}` (last 30 history lines as JSON), `{db_cmd}`. Calls with `allow_db_shell=True`, `read_dirs=[webamcr_dir, export_sql_dir]`, workdir `rd.path`. After return, asserts `batch/*.csv`, `attack.md`, `expected.json` exist and `Expected.model_validate_json` succeeds; else `AgentError`.
  - `run_static(backend, cfg, rd) -> StaticVerdict` — writes `static_verdict.json`.
  - `run_live(backend, cfg, rd, db_diff: dict, fedora_diff: dict, job: JobResult) -> LiveVerdict` — orchestrator first writes `db_diff.json`, `fedora_diff.json`, `job.json`; prompt points at them plus `pre_*`/`post_*`, `report.xlsx`, `logs.txt`; writes `live_verdict.json`.
  - Prompt content requirements (the implementer writes the prose):
    - **generator:** goal = make the import crash, hang, lose/miswrite/mis-delete data, accept invalid data, or misreport; one attack per round, different from history; batch = CSVs named `<mapper_key>.csv` with columns exactly as the export SQL (unless the attack is about columns); use real idents/heslar codes from DB via `{db_cmd}` (read-only, `BEGIN READ ONLY`); write `expected.json` describing the *correct* behaviour per the code and `docs/source/06_funkcionalita/administrace.rst`; anti-goal: trivial structural rejections already seen in history.
    - **static evaluator:** trace batch through `core/import_data_mappers.py` and `cron/tasks.py`; `run` only if a misbehaviour is plausible; cite `file:line`.
    - **live evaluator:** first judge if `expected.json` is right (→ `wrong_expectation`); `code_bug` requires concrete evidence from diffs/job/report/logs; ambiguous intended behaviour → `unclear_intent`; consider DB/Fedora divergence.
- [ ] **Step 1: Failing tests** with a fake backend: `test_generator_missing_files_raises_agent_error` (Review Focus 2), `test_generator_prompt_contains_history_and_paths`, `test_static_writes_verdict_file`, `test_live_writes_inputs_before_call` (fake asserts `db_diff.json` exists when invoked).
- [ ] **Step 2–4:** fail → implement → pass. **Step 5:** Commit `feat: role prompts and runners`.

---

### Task 8: Orchestrator, history, findings, CLI

**Files:**
- Create: `src/amcr_import_validation/orchestrator.py`, `src/amcr_import_validation/cli.py`, `tests/test_orchestrator.py`, `README.md` (replace)
- Modify: `src/amcr_import_validation/__init__.py` (`main = cli.main`)

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `class HistoryEntry(BaseModel)` in `models.py`: `round: int; attack_id: str | None; title: str | None; stage: Literal["static_rejected","live","agent_error","upload_rejected"]; outcome: str | None = None; category: str | None = None; summary: str | None = None; reason: str | None = None` — one `model_dump_json()` line per entry in `history.jsonl`.
  - `run_round(n: int, run_dir: Path, deps: Deps) -> HistoryEntry` where `Deps` is a `BaseModel` (`model_config = ConfigDict(arbitrary_types_allowed=True)`) bundling `cfg`, three backends, `client: WebamcrClient`, `snapshot_fn`, `fedora_fn`, `maintenance_fn`, `logs_fn: Callable[[datetime], str]` (default: `docker logs --since <iso> aiscr-webamcr-web-1` + `aiscr-webamcr-celery_worker-1`).
    Sequence: generate → zip → static (`reject` → entry `{"round": n, "attack_id", "title", "stage": "static_rejected", "reason"}`) → maintenance check (off → `PreconditionError`) → pre snapshots → `client.run_job` → report download → post snapshots → diffs → logs → live verdict → entry `{"round", "attack_id", "title", "stage": "live", "outcome", "category", "summary"}`. `AgentError` at any stage → entry `stage: "agent_error"`; `UploadRejected` → `stage: "upload_rejected"` with the message; not sent to the live evaluator, fed back to the generator via history.
  - `run(cfg, rounds: int, max_minutes: int, run_dir: Path | None) -> Path` — creates `runs/<YYYYmmdd-HHMMSS>/`, logs in once, loops until rounds or time exhausted, appends each entry to `history.jsonl`, regenerates `findings.md` after each round. `PreconditionError` stops the loop with the message printed; exit code 2.
  - `findings.md`: table of `code_bug` rounds (round, category, title, summary, link to round dir), then a section "Needs human judgement" for `unclear_intent`, then counts per stage/outcome.
  - CLI: `amcr-import-validation run --rounds N [--max-minutes M] [--config config.toml] [--resume RUN_DIR]` (resume = continue numbering and history in an existing run dir).
- [ ] **Step 1: Failing tests** with all-fake deps: `test_static_reject_skips_live` (client never called), `test_full_round_records_code_bug_in_findings`, `test_agent_error_continues_loop` (round 1 raises, round 2 runs), `test_precondition_stops_run` (exit code 2, history has completed rounds only), `test_stuck_job_still_evaluated` (Review Focus 1: JobResult stuck → live evaluator called, entry recorded).
- [ ] **Step 2–4:** fail → implement → pass. Run full suite `uv run pytest -v` → all pass (live tests deselected by default via `addopts = "-m 'not live'"`).
- [ ] **Step 5:** README: purpose, prerequisites (stack up, **maintenance switched on manually**, env vars, both CLIs logged in), usage, output layout, roles config.
- [ ] **Step 6: End-to-end live run**: with maintenance on, `uv run amcr-import-validation run --rounds 2`. Expected: `runs/<ts>/round-001/` contains generator artifacts and `static_verdict.json`; any `run` verdict round also contains snapshots, `job.json`, `live_verdict.json`; `findings.md` exists. Report the actual outcome to the user, including failures.
- [ ] **Step 7:** Commit `feat: orchestrator loop and CLI`.
