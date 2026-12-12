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
