"""Postgres snapshot of the records a batch touches, plus exact row counts of all tables.

Records are read through the export SQL of amcr-import-test (one file per mapper key), so
they come back in the same column shape as the import CSVs. Rows are grouped by the value
of their first column (the ident the CSV rows are keyed by).
"""

import json
from pathlib import Path
from typing import Protocol

from amcr_import_validation.db import DbError

TABLE_COUNTS_SQL = """
SELECT table_name,
       (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name),
                                            false, true, '')))[1]::text::bigint AS n
FROM information_schema.tables
WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
"""


class Queryable(Protocol):
    def query(self, sql: str) -> list[dict]: ...


def find_export_sql(export_sql_dir: Path, mapper_key: str) -> Path | None:
    for path in export_sql_dir.glob("*.sql"):
        if path.stem.lower() == mapper_key.lower():
            return path
    return None


def _records_sql(export_sql: str, idents: list[str]) -> str:
    inner = export_sql.strip().rstrip(";")
    literal = json.dumps([i.replace("\x00", "") for i in idents]).replace("'", "''")
    return (
        f"SELECT * FROM ({inner}) q "
        f"WHERE (SELECT value FROM json_each_text(row_to_json(q)) LIMIT 1) "
        f"IN (SELECT json_array_elements_text('{literal}'::json))"
    )


def db_snapshot(db: Queryable, export_sql_dir: Path, idents: dict[str, list[str]]) -> dict:
    records: dict[str, dict[str, list[dict]]] = {}
    errors: dict[str, str] = {}
    for key, key_idents in idents.items():
        sql_path = find_export_sql(export_sql_dir, key)
        if sql_path is None:
            errors[key] = f"no export SQL for mapper key {key!r}"
            continue
        if not key_idents:
            records[key] = {}
            continue
        try:
            rows = db.query(_records_sql(sql_path.read_text(), key_idents))
        except DbError as exc:
            errors[key] = str(exc)
            continue
        grouped: dict[str, list[dict]] = {i: [] for i in key_idents}
        for row in rows:
            first = next(iter(row.values()), None)
            grouped.setdefault(str(first), []).append(row)
        records[key] = grouped
    try:
        counts = {r["table_name"]: r["n"] for r in db.query(TABLE_COUNTS_SQL)}
    except DbError as exc:
        counts, errors["__table_counts__"] = {}, str(exc)
    return {"records": records, "table_counts": counts, "errors": errors}


def _row_diff(before: list[dict], after: list[dict]) -> dict:
    if not before:
        return {"change": "created", "before": before, "after": after}
    if not after:
        return {"change": "deleted", "before": before, "after": after}
    diff: dict = {"change": "modified", "before": before, "after": after}
    if len(before) == 1 and len(after) == 1:
        b, a = before[0], after[0]
        diff["changed_fields"] = sorted(k for k in set(b) | set(a) if b.get(k) != a.get(k))
    return diff


def diff_snapshots(pre: dict, post: dict) -> dict:
    records: dict = {}
    for key in set(pre.get("records", {})) | set(post.get("records", {})):
        b_key, a_key = pre["records"].get(key, {}), post["records"].get(key, {})
        changes = {
            ident: _row_diff(b_key.get(ident, []), a_key.get(ident, []))
            for ident in set(b_key) | set(a_key)
            if b_key.get(ident, []) != a_key.get(ident, [])
        }
        if changes:
            records[key] = changes
    b_counts, a_counts = pre.get("table_counts", {}), post.get("table_counts", {})
    counts = {
        t: {"before": b_counts.get(t), "after": a_counts.get(t)}
        for t in set(b_counts) | set(a_counts)
        if b_counts.get(t) != a_counts.get(t)
    }
    return {"records": records, "table_counts": counts}
