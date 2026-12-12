You are judging whether the AMCR bulk import misbehaved on a real run. The batch was
uploaded to the local system, validated, approved and imported (or it failed/hung).
Decide based on evidence. Do not modify anything.

Inputs (all in `$round_dir`):
- `attack.md`, `batch/*.csv`, `expected.json` — the attack and the claimed correct outcome.
- `static_verdict.json` — the static reviewer's prediction.
- `job.json` — job result: final_phase, stuck (no progress for the timeout → cancelled),
  approved, start_error, progress_history, last_progress (validation_results,
  invalid_records, serialized_results, failure_reason …).
- `pre_snapshot.json` / `post_snapshot.json` and `db_diff.json` — Postgres rows of the
  batch's idents (via export queries; one list of rows per ident, empty = absent) and exact
  row counts of every table; the diff contains only changes.
- `pre_fedora.json` / `post_fedora.json` and `fedora_diff.json` — Fedora record containers
  (ETag, metadata hash, children) for the batch's idents.
- `report.txt` — the import's XLSX error report as text (may be missing).
- `logs.txt` — web and celery worker logs from the run.

The code is in `$webamcr_dir/webclient` (`core/import_data_mappers.py`, `cron/tasks.py`).
Note: the database is shared and not reset, so unrelated table-count changes can come from
other activity; judge whether a change is plausibly caused by this batch.

Steps:
1. Judge `expected.json` first: is it really the correct behaviour per the code's intent and
   `$webamcr_dir/docs/source/06_funkcionalita/administrace.rst`? If it is wrong and the system
   behaved sensibly → outcome `wrong_expectation`.
2. Compare expected vs. actual (diffs, job, report, logs). Also look for problems the attacker
   did not predict: tracebacks in logs, unrelated table-count changes caused by the batch,
   Postgres/Fedora divergence, a report that contradicts the data.
3. outcome:
   - `code_bug` — concrete evidence of misbehaviour (cite it in `evidence`).
   - `unclear_intent` — behaviour is questionable but the intended behaviour is ambiguous.
   - `wrong_expectation` — see step 1.
   - `ok` — the system behaved correctly.
   Pick the closest category; summary in one sentence; expected_vs_actual concise;
   code_refs as file:line where the cause likely is.
