import pytest

from amcr_import_validation.db import DbError
from amcr_import_validation.snapshot import db_snapshot, diff_snapshots, find_export_sql


class FakeDb:
    """Answers record queries from a {sql_marker: rows} table; counts query returns fixed counts."""

    def __init__(self, rows_by_marker, counts=None, fail_marker=None):
        self.rows_by_marker, self.counts, self.fail_marker = rows_by_marker, counts or [], fail_marker
        self.sql: list[str] = []

    def query(self, sql):
        self.sql.append(sql)
        if "query_to_xml" in sql:
            return self.counts
        if self.fail_marker and self.fail_marker in sql:
            raise DbError("boom")
        for marker, rows in self.rows_by_marker.items():
            if marker in sql:
                return rows
        return []


def sql_dir(tmp_path, names):
    for n in names:
        (tmp_path / f"{n}.sql").write_text(f"SELECT 1 /*{n}*/ ;\n")
    return tmp_path


def test_find_export_sql_case_insensitive(tmp_path):
    d = sql_dir(tmp_path, ["AZ_akce"])
    assert find_export_sql(d, "az_akce").name == "AZ_akce.sql"
    assert find_export_sql(d, "nope") is None


def test_snapshot_groups_rows_by_first_column(tmp_path):
    d = sql_dir(tmp_path, ["dokumenty_autori"])
    db = FakeDb({"dokumenty_autori": [{"dokument": "D1", "autor": "a"}, {"dokument": "D1", "autor": "b"}]},
                counts=[{"table_name": "dokument", "n": 5}])
    snap = db_snapshot(db, d, {"dokumenty_autori": ["D1"]})
    assert snap["records"]["dokumenty_autori"]["D1"] == [{"dokument": "D1", "autor": "a"}, {"dokument": "D1", "autor": "b"}]
    assert snap["table_counts"] == {"dokument": 5}


def test_snapshot_missing_ident_is_empty_list(tmp_path):
    d = sql_dir(tmp_path, ["dokumenty"])
    snap = db_snapshot(FakeDb({"dokumenty": [{"ident_cely": "D1"}]}), d, {"dokumenty": ["D1", "NOPE"]})
    assert snap["records"]["dokumenty"]["NOPE"] == []


def test_snapshot_missing_sql_recorded_in_errors(tmp_path):
    snap = db_snapshot(FakeDb({}), sql_dir(tmp_path, []), {"weird": ["X"]})
    assert "weird" in snap["errors"]


def test_snapshot_sql_error_recorded_not_raised(tmp_path):
    d = sql_dir(tmp_path, ["dokumenty"])
    snap = db_snapshot(FakeDb({}, fail_marker="dokumenty"), d, {"dokumenty": ["D1"]})
    assert "boom" in snap["errors"]["dokumenty"]


def test_snapshot_idents_with_quotes_are_escaped(tmp_path):
    d = sql_dir(tmp_path, ["dokumenty"])
    db = FakeDb({})
    db_snapshot(db, d, {"dokumenty": ["it's", "nul\x00l"]})
    record_sql = next(s for s in db.sql if "dokumenty" in s)
    assert "it''s" in record_sql and "\x00" not in record_sql


def test_diff_reports_changed_fields():
    pre = {"records": {"dokumenty": {"D1": [{"ident_cely": "D1", "popis": "a", "rok": 1}]}}, "table_counts": {}}
    post = {"records": {"dokumenty": {"D1": [{"ident_cely": "D1", "popis": "b", "rok": 1}]}}, "table_counts": {}}
    d = diff_snapshots(pre, post)
    assert d["records"]["dokumenty"]["D1"]["changed_fields"] == ["popis"]


def test_diff_created_and_deleted():
    pre = {"records": {"k": {"A": [], "B": [{"x": 1}]}}, "table_counts": {}}
    post = {"records": {"k": {"A": [{"x": 1}], "B": []}}, "table_counts": {}}
    d = diff_snapshots(pre, post)["records"]["k"]
    assert d["A"]["change"] == "created" and d["B"]["change"] == "deleted"


def test_diff_unchanged_omitted_and_table_counts_only_changed():
    pre = {"records": {"k": {"A": [{"x": 1}]}}, "table_counts": {"t1": 1, "t2": 2}}
    post = {"records": {"k": {"A": [{"x": 1}]}}, "table_counts": {"t1": 1, "t2": 3}}
    d = diff_snapshots(pre, post)
    assert d["records"] == {}
    assert d["table_counts"] == {"t2": {"before": 2, "after": 3}}


@pytest.mark.live
def test_live_snapshot_dokumenty():
    from pathlib import Path

    from amcr_import_validation.db import PsqlDocker

    db = PsqlDocker("aiscr-webamcr-db-1", "aiscrrestore")
    idents = [r["ident_cely"] for r in db.query("SELECT ident_cely FROM dokument ORDER BY id LIMIT 2")]
    snap = db_snapshot(db, Path("/Users/jiripesik/repositories/amcr-import-test/import_export_dotazy"),
                       {"dokumenty": idents})
    assert all(len(snap["records"]["dokumenty"][i]) == 1 for i in idents), snap["errors"]
    assert snap["table_counts"]["dokument"] > 0
