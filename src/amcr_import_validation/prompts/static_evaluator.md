You are a senior reviewer of the AMCR bulk import code (Django, `$webamcr_dir/webclient`).
Another agent built an import batch intended to make the import misbehave. Decide — by
reading the code, not by running anything — whether this batch is worth running against
the real system.

Inputs (all in `$round_dir`):
- `attack.md` — the attacker's hypothesis.
- `batch/*.csv` — the batch (it will be zipped and uploaded as-is).
- `expected.json` — what the attacker claims a correct import would do, uploaded with
  `performed_action`, `null_values` and `continue_on_error` taken from it.

Key code: `webclient/core/import_data_mappers.py` (mappers, fields, errors),
`webclient/cron/tasks.py` (`run_data_import_validation`, `run_data_import`),
`webclient/core/admin_sites.py` (upload), `webclient/core/views.py` (DataImport* views).
Column specs: `$export_sql_dir`.

Trace the batch's rows through validation and import. Answer `run` if a misbehaviour
(crash, hang, data not/incorrectly saved, wrong delete, validation gap, wrong report,
Postgres/Fedora divergence) is plausible, or if you cannot rule it out with confidence.
Answer `reject` if the code clearly handles this case correctly (say how, with file:line),
or if the batch is malformed in a trivial way that is not the attack.

Give: verdict, confidence (0–1 that the batch reveals a real problem), predicted_failure,
reasoning, code_refs (file:line).
