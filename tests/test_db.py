import subprocess

import pytest

from amcr_import_validation.db import DbError, PsqlDocker


class FakeRunner:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr
        self.argv, self.stdin = None, None

    def __call__(self, argv, stdin):
        self.argv, self.stdin = argv, stdin
        return subprocess.CompletedProcess(argv, self.returncode, self.stdout, self.stderr)


def test_query_wraps_in_read_only_json(tmp_path):
    fake = FakeRunner(stdout='[{"a": 1}]\n')
    rows = PsqlDocker("db1", "aiscr", runner=fake).query("SELECT 1 AS a;")
    assert rows == [{"a": 1}]
    assert fake.argv[:4] == ["docker", "exec", "-i", "db1"]
    assert "BEGIN READ ONLY" in fake.stdin and "ROLLBACK" in fake.stdin
    assert "json_agg" in fake.stdin and "SELECT 1 AS a)" in fake.stdin  # trailing ; stripped


def test_query_error_raises():
    with pytest.raises(DbError, match="syntax"):
        PsqlDocker("db1", "aiscr", runner=FakeRunner(returncode=3, stderr="ERROR: syntax error")).query("x")


def test_empty_result_is_empty_list():
    assert PsqlDocker("db1", "aiscr", runner=FakeRunner(stdout="[]\n")).query("SELECT 1") == []


@pytest.mark.live
def test_live_query():
    assert PsqlDocker("aiscr-webamcr-db-1", "aiscrrestore").query("SELECT 1 AS one") == [{"one": 1}]


def test_multiline_json_agg_output():
    fake = FakeRunner(stdout='[{"a":1}, \n {"a":2}]\n')
    assert PsqlDocker("db1", "aiscr", runner=fake).query("SELECT a FROM t") == [{"a": 1}, {"a": 2}]


def test_ensure_readonly_role_sql():
    from amcr_import_validation.db import READONLY_ROLE, ensure_readonly_role

    fake = FakeRunner(stdout="")
    ensure_readonly_role("db1", "aiscr", runner=fake)
    assert fake.argv[:4] == ["docker", "exec", "-i", "db1"] and "postgres" in fake.argv
    assert f"CREATE ROLE {READONLY_ROLE} LOGIN NOSUPERUSER" in fake.stdin
    assert f"GRANT pg_read_all_data TO {READONLY_ROLE}" in fake.stdin
    assert "default_transaction_read_only" in fake.stdin


def test_ensure_readonly_role_error_raises():
    from amcr_import_validation.db import ensure_readonly_role

    with pytest.raises(DbError):
        ensure_readonly_role("db1", "aiscr", runner=FakeRunner(returncode=1, stderr="denied"))


@pytest.mark.live
def test_live_readonly_role_cannot_write():
    from amcr_import_validation.db import READONLY_ROLE, ensure_readonly_role

    ensure_readonly_role("aiscr-webamcr-db-1", "aiscrrestore")
    ro = ["docker", "exec", "-i", "aiscr-webamcr-db-1", "psql", "-U", READONLY_ROLE, "-d", "aiscrrestore",
          "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c"]
    ok = subprocess.run(ro + ["SELECT count(*) FROM dokument"], capture_output=True, text=True)
    assert ok.returncode == 0, ok.stderr
    for sql in ("SET default_transaction_read_only = off; UPDATE dokument SET poznamka = poznamka WHERE false",
                "SET default_transaction_read_only = off; CREATE TABLE public.zz_agent_probe (x int)",
                "COPY (SELECT 1) TO PROGRAM 'true'"):
        bad = subprocess.run(ro + [sql], capture_output=True, text=True)
        assert bad.returncode != 0, sql
