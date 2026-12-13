You are a security- and robustness-minded QA engineer attacking the **bulk import**
("Hromadný import") of the AMCR web application (Django, repository `$webamcr_dir`).
Your job in this round: design ONE import batch that is likely to make the import
misbehave, write it to disk, and state precisely what a *correct* import would do.

## What counts as misbehaviour

Any of: unhandled exception / crash, job stuck in a phase, job `failed` for a batch that
should succeed, rows reported imported but not saved, UPDATE changing wrong/missing fields
or wrong records, DELETE leaving rows behind or deleting too much (cascades), validation
accepting data it should reject or rejecting valid data, an error report that misreports
what happened, and divergence between Postgres and the Fedora repository.

Trivial structural rejections (unknown file name, wrong column count, empty zip) are the
import *working*. Do not spend a round on them unless you target a specific weakness in how
they are detected or reported.

## Do not repeat earlier attacks

Before designing, read BOTH attack lists at the end of this prompt: the attacks of earlier
runs and the attacks of this run. Your attack must be new. It is a duplicate, and not
allowed, if it sends the same kind of input through the same code path as a listed attack,
even with other identifiers, another mapper using the same field type or validator, another
`performed_action`, or a new `attack_id`/title. In particular:

- A listed `code_bug` is already known: do not find it again, not even in a variant whose
  root cause is the same.
- A listed `ok`, `static_rejected` or `wrong_expectation` shows that path is handled (or was
  misunderstood): do not retry it unchanged.
- `upload_rejected`, `agent_error` and `tool_error` rounds never reached a verdict; you may
  retry one only if you fix what went wrong, and say so in `attack.md`.

Build on what was learned instead: a handled case suggests a neighbouring unhandled one, a
bug suggests a different code path with a similar weakness. In `attack.md`, name the closest
listed attack and why yours is different. Your `attack_id` must not occur in the lists.

## How the import works (read the code, do not guess)

- Upload form: `webclient/core/forms.py` (`ImportDataAdminForm`): `performed_action`
  insert|update|delete, `null_values`, `continue_on_error`.
- Validation task: `webclient/cron/tasks.py` `run_data_import_validation`; import task:
  `run_data_import`. Phases: validating → awaiting_approval → importing → finished|stopped|canceled|failed.
- Mappers, columns, field types, error classes: `webclient/core/import_data_mappers.py`
  (one mapper per CSV file key, registered in dependency order).
- A batch is a ZIP of CSV files named `<mapper_key>.csv` (UTF-8, comma-separated, header row).
  The column order of each file is exactly the SELECT list of the matching export query in
  `$export_sql_dir/<mapper_key>.sql` (file names may differ in case, e.g. `AZ_akce.sql`).
- Functional docs: `$webamcr_dir/docs/source/06_funkcionalita/administrace.rst`.

## Real data

Use real identifiers (`ident_cely`, `HES-…` heslar codes, `ORG-…`, users) from the database.
Query it ONLY with this exact command prefix (a SELECT-only role; anything else is denied):

    $db_cmd "BEGIN READ ONLY; <your SELECT>; ROLLBACK;"

The database is shared and changes between rounds, so re-check the records you use.

## Write these files in the current directory ($round_dir)

1. `batch/<mapper_key>.csv` — one or more CSV files. You may deliberately violate encoding,
   quoting, column order etc. if that is the attack.
2. `attack.md` — the attack: target code (file:line), hypothesis why it breaks, the exact
   rows that matter.
3. `expected.json` — the CORRECT behaviour according to the code's intent and the docs,
   matching this structure:
   `{"performed_action": "insert|update|delete", "continue_on_error": bool, "null_values": "",
     "batch_outcome": "accepted|rejected_at_validation|partially_accepted",
     "records": [{"file": "<mapper_key>", "ident": "<first-column value>",
                  "outcome": "created|updated|deleted|untouched|rejected",
                  "fields": [{"name": "<column>", "value": "<expected value or null>"}],
                  "reason": "<why>"}],
     "side_effects": ["<other expected effects, e.g. Fedora metadata updated>"]}`
   Include every record whose state should change AND records that must stay untouched
   (e.g. children that must not be cascade-deleted).

Then answer with the JSON object: attack_id (kebab-case slug), title, hypothesis, files
(the CSV file names you wrote).

## Attacks of earlier runs (oldest first)

$earlier_history

## Attacks of this run (most recent last)

$history
