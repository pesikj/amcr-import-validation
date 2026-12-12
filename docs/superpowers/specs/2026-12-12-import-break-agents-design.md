# AMCR import break-testing agents — design

Date: 2026-12-12
Status: draft for approval

## Intent

Find bugs in the bulk import ("Hromadný import") of `aiscr-webamcr` by having AI
agents deliberately construct import batches that should break it, and then
proving whether they did. Two model vendors are combined on purpose: Claude Opus
generates attacks, Codex Terra judges them, so the judge does not share the
attacker's assumptions about what "worked".

"Broken" means any suspicious or unexpected behaviour, including:

- crash / unhandled exception, job stuck in a phase, job ends `failed`
- rows reported as imported but not saved
- UPDATE changing wrong fields, missing fields, or wrong records
- DELETE leaving rows behind or deleting too much (e.g. cascades)
- validation accepting data it should reject, or rejecting valid data
- error report that misreports what happened

## Goals

- An automated loop: generate batch → static evaluation → live evaluation → finding.
- Every finding is reproducible: the batch ZIP, the expected outcome, the observed
  outcome and the relevant code locations are saved together.
- Generator learns from previous rounds (what was already tried, what was handled).

## Non-goals

- Fixing bugs in `aiscr-webamcr`.
- Resetting the database or Fedora between runs (the user explicitly allows drift).
- Switching maintenance mode on/off — the user does that manually.
- Covering the admin "helper" single-file uploads — only the ZIP bulk import.
- CI integration; this is a locally run tool.

## Anti-goals (failure even if it "works")

- Findings that are really the agent misunderstanding expected behaviour, reported
  as bugs without evidence. Every live finding must cite observed DB/job state.
- Batches rejected at validation for trivial reasons (wrong file name, wrong column
  count) repeated over and over — that is the import working, not a finding, unless
  the error report itself is wrong.

## Constraints and environment

- Target: local docker-compose stack of `aiscr-webamcr` (already running):
  web on `localhost:8000`, Postgres `aiscr-webamcr-db-1` on `:5432`, DB `aiscrrestore`,
  Redis on `:6379`, Celery worker, Fedora on `:8081`.
- Code under test: `/Users/jiripesik/repositories/aiscr-webamcr/webclient/`.
  Key places: `core/admin_sites.py:476` (upload view), `core/forms.py:710` (form:
  `data_file`, `performed_action` INSERT/UPDATE/DELETE, `null_values`,
  `continue_on_error`), `core/views.py` `DataImportProgress/Start/Stop/Cancel`
  (URLs `core/urls.py:108-125`), `cron/tasks.py:1587` validation task,
  `cron/tasks.py:2074` import task, phases `cron/tasks.py:138-144`,
  `core/import_data_mappers.py` (46 mappers, column definitions, error classes).
- Batch format: one ZIP of CSVs, each named `<mapper_key>.csv`; processing order =
  mapper registration order. Column spec is effectively the export SQL in
  `/Users/jiripesik/repositories/amcr-import-test/import_export_dotazy/*.sql`.
- Only one import can run at a time (Redis lock), so live runs are serial.
- Upload and approval only work during maintenance (`is_maintenance_in_progress`,
  `core/utils.py:1677`, reads the outage record `datum_odstavky`/`cas_odstavky`).
  **The user switches maintenance on manually.** The orchestrator only checks it at
  startup and before each live run, and stops with a clear message if it is off.
- Import endpoints require `is_superuser`; only the job owner can poll/start/cancel
  and download the report. One superuser account (env vars
  `AMCR_ADMIN_USER` / `AMCR_ADMIN_PASSWORD`) is used for the whole run.
- Fedora is in scope: the import writes to Fedora in separate transactions
  (`cron/tasks.py` ~2363–3353), so DB/Fedora divergence counts as broken.
- Database may be modified freely; no reset between runs.
- This repo: Python ≥3.15, uv project (`src/amcr_import_validation`).
- Both CLIs are installed: `claude` and `codex` (0.174, `codex exec`).

## Approaches considered

1. **Static only** — evaluator reasons from code + batch. Cheap, broad, but cannot
   prove silent data bugs, which the user cares about most.
2. **Live only** — every batch is run against the local stack and DB state is diffed.
   Proves everything, but slow and wastes runs on weak batches.
3. **Static then live (chosen by user)** — static evaluation ranks and filters; only
   promising batches run live. Combines breadth with proof.

Agent runtime: drive both models through their headless CLIs (`claude -p`,
`codex exec`) behind one Python interface, rather than the Claude Agent SDK, so
the two vendors are symmetric and roles can be reassigned by config. (My call.)

Submission path: HTTP through the real admin endpoints with a staff login,
including the approval step, rather than calling the Celery task directly — this
tests the path real users take. (My call.)

## Design

### Roles

| Role | Model | Input | Output |
|---|---|---|---|
| Generator | Claude Opus (`claude -p`) | mapper code, export SQL, read-only DB access, history of prior rounds | batch dir + ZIP, `attack.md` (hypothesis), `expected.json` |
| Static evaluator | Codex Terra (`codex exec`) | batch, `attack.md`, `expected.json`, mapper code | `static_verdict.json`: `{verdict: run|reject, confidence, predicted_failure, reasoning, code_refs}` |
| Live evaluator | Codex Terra (`codex exec`) | batch, expected outcome, pre-snapshot, post-snapshot (DB + Fedora), job status/progress, XLSX error report, celery/web logs | `live_verdict.json`: `{outcome: code_bug|wrong_expectation|unclear_intent|ok, category, evidence, expected_vs_actual, code_refs}` |

Model identifiers live in a config file; any role can be pointed at either CLI.

**Expectation check (my call).** The generator defines "correct" in `expected.json`,
and it can be wrong. The live evaluator first judges the expectation against the
code and `docs/source/06_funkcionalita/administrace.rst`. Only `code_bug` becomes a
finding; `unclear_intent` is listed separately in `findings.md` as "needs human
judgement"; `wrong_expectation` is fed back to the generator.

**Agent access (my call).**
- Generator (Claude): reads both repos; queries Postgres via
  `docker exec aiscr-webamcr-db-1 psql` inside read-only transactions
  (`--allowedTools` restricted accordingly); writes only into its round directory.
- Evaluators (Codex): read-only sandbox, no network. They read the webamcr code and
  the files the orchestrator prepared in the round directory. All DB/Fedora/HTTP
  access is done by deterministic orchestrator code, not by the evaluators.

### Loop (one round)

1. **Generate.** Orchestrator gives the generator the history summary and asks
   for one new attack. Generator queries the DB (read-only) for real
   `ident_cely`/heslar values, writes CSVs, the ZIP, `attack.md` (what it attacks
   and why it should break) and `expected.json`: the chosen `performed_action`,
   form options, and the *correct* outcome per affected record (created / updated
   fields with values / deleted / untouched / whole batch rejected with reason).
2. **Static evaluate.** Codex reads the batch and traces it through the mappers.
   `reject` → round ends, verdict fed back to the generator as history.
0. **Pre-check** (each live run): maintenance in progress, no import lock held,
   login works. Otherwise stop with a clear message.
3. **Snapshot.** Orchestrator (deterministic code, not an agent) dumps the rows of
   the tables touched by the batch, keyed by `ident_cely`, plus dependants it can
   resolve, to `pre_snapshot.json`, and the Fedora objects for the same
   `ident_cely` values (existence, metadata, binary checksums) to
   `pre_fedora.json`.
4. **Run live.** Orchestrator logs into admin, uploads the ZIP with the form
   options, polls `data-import-progress/<job_id>` until `awaiting_approval`,
   calls `start`, polls until a terminal phase. A phase that does not change within
   a timeout = **stuck** (recorded, job cancelled). Collects the XLSX report and
   recent web/celery container logs.
5. **Snapshot again** → `post_snapshot.json`, `post_fedora.json`.
6. **Live evaluate.** Codex compares expected vs. pre/post diff, job result and
   report, and decides whether it is broken.
7. **Record.** If broken → `findings/<id>/` with everything. Either way append a
   one-line summary to `history.jsonl` for the generator's next round.

The orchestrator stops after N rounds or a wall-clock limit (CLI flags). No money
budget: Codex does not reliably report cost. (My call.)

### Output layout

```
runs/<timestamp>/
  round-001/
    batch/*.csv  batch.zip  attack.md  expected.json
    static_verdict.json
    pre_snapshot.json  post_snapshot.json  pre_fedora.json  post_fedora.json
    job.json  report.xlsx  logs.txt
    live_verdict.json
  history.jsonl
  findings.md          # summary table of broken rounds
```

`runs/` is gitignored.

### Code structure (proposal)

- `agents.py` — `AgentBackend` with `ClaudeCli` and `CodexCli` implementations
  (prompt in, working dir, structured JSON out).
- `prompts/` — generator, static evaluator, live evaluator prompts.
- `webamcr_client.py` — login, upload, progress polling, start/cancel, report download.
- `snapshot.py` — DB snapshot of rows referenced by a batch.
- `fedora.py` — Fedora client (local `localhost:8081`) and object snapshot.
- `orchestrator.py` — the loop, budgets, history.
- `cli.py` — `amcr-import-validation run --rounds N ...`.

## Left to the builder

- Exact prompts, JSON schemas and how agents are told where the code lives.
- How snapshot resolves "affected rows" per mapper (start with direct
  `ident_cely` match on the mapper's table, extend as needed).
- Stuck timeout values and poll intervals.
- How the app maps `ident_cely` to Fedora paths and which credentials it uses
  (read from the webamcr settings/secrets; local only).
