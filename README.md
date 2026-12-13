# amcr-import-validation

Agents that try to break the bulk import ("Hromadný import") of
[aiscr-webamcr](../aiscr-webamcr) and prove whether they did.

Each round:

1. **Generator** (Claude Opus via `claude -p`) reads the import code and the export SQL,
   queries the database read-only, and writes an attack batch (`batch/*.csv`), the
   hypothesis (`attack.md`) and the correct outcome (`expected.json`).
2. **Static evaluator** (Codex via `codex exec`, read-only sandbox) traces the batch through
   the code and decides whether it is worth running.
3. The orchestrator snapshots Postgres and Fedora, uploads the batch through the admin
   endpoints, approves it, waits for the job to finish (or detects that it is stuck and
   cancels it), downloads the report, collects logs and snapshots again.
4. **Live evaluator** (Codex) compares the expected and actual outcome and returns
   `code_bug`, `unclear_intent`, `wrong_expectation` or `ok`.

Results feed back into the next round. Design: `docs/superpowers/specs/`.

## Prerequisites

- The aiscr-webamcr docker-compose stack is running (web on `https://localhost:8000`,
  `aiscr-webamcr-db-1`, Redis, Celery worker, Fedora on `localhost:8081`).
- **Maintenance mode is switched on** in webamcr (an active outage record). The import only
  works during maintenance; the tool checks it and stops if it is off.
- `claude` and `codex` CLIs are installed and logged in.
- `../amcr-import-test/import_export_dotazy/` exists (column spec for the batches).
- Python 3.15 and uv.

## Configuration

Environment variables:

| Variable | Default | |
|---|---|---|
| `AMCR_ADMIN_USER` | — (required) | webamcr **superuser** e-mail |
| `AMCR_ADMIN_PASSWORD` | — (required) | |
| `AMCR_FEDORA_USER` / `AMCR_FEDORA_PASSWORD` | empty | Fedora credentials (local: `FEDORA_ADMIN_USER*` in webamcr secrets) |
| `AMCR_BASE_URL` | `https://localhost:8000` | |
| `AMCR_DB_NAME` | `aiscrrestore` | queried via `docker exec aiscr-webamcr-db-1 psql`; the generator uses the SELECT-only role `amcr_import_readonly`, created automatically on first run |
| `AMCR_FEDORA_BASE_URL` | `http://localhost:8081/rest/AMCR` | |
| `AMCR_WEBAMCR_DIR`, `AMCR_EXPORT_SQL_DIR`, `AMCR_RUNS_DIR` | sibling repos, `runs` | |

`config.toml` assigns a CLI and model to each role (`generator`, `static_evaluator`,
`live_evaluator`) and sets `stuck_timeout_s` / `poll_interval_s`.

## Usage

```bash
uv run amcr-import-validation run --rounds 5 --max-minutes 240
uv run amcr-import-validation run --rounds 5 --resume runs/20261212-170000   # continue a run
uv run amcr-import-validation run --rounds 1 -v   # debug: every poll, agent CLI timings
```

Progress is logged to the terminal (stderr), e.g.:

```
17:56:02 INFO    Round 3 [   0s]: generating attack (claude opus) …
17:59:40 INFO    Round 3 [ 218s]: attack 'dup-delete-rows' — DELETE batch lists the same record twice
17:59:40 INFO    Round 3 [ 218s]: static evaluation (codex gpt-6.1-terra) …
18:01:12 INFO    Round 3 [ 310s]: static verdict run (confidence 0.70): …
18:01:21 INFO    Uploaded batch.zip, job AbCd…
18:01:21 INFO      job AbCd…: phase validating
18:01:30 INFO      job AbCd…: approved
18:01:52 INFO    Round 3 [ 350s]: live verdict code_bug / validation_gap: …
```

`-q` shows only warnings and errors.

Exit code 2 means a precondition failed (missing env, maintenance off, login failed,
another import running).

## Output

```
runs/<timestamp>/
  findings.md          # bugs, items needing human judgement, counts
  history.jsonl        # one line per round
  round-001/
    batch/*.csv batch.zip attack.md expected.json generator_result.json
    static_verdict.json
    pre_snapshot.json post_snapshot.json db_diff.json
    pre_fedora.json post_fedora.json fedora_diff.json
    job.json report.xlsx report.txt logs.txt live_verdict.json
    error.txt          # only when the round failed
```

The database and Fedora are **not** reset between rounds.

## Tests

```bash
uv run pytest            # unit tests
uv run pytest -m live    # checks against the running stack
```
