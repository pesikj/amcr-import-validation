"""Read-only SQL against the webamcr Postgres via ``docker exec <container> psql``.

Host TCP access is not used: a host Postgres may shadow localhost:5432.
"""

import json
import subprocess
from collections.abc import Callable

Runner = Callable[[list[str], str], subprocess.CompletedProcess]


class DbError(Exception):
    pass


def default_runner(argv: list[str], stdin: str) -> subprocess.CompletedProcess:
    return subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=600)


class PsqlDocker:
    def __init__(self, container: str, dbname: str, user: str = "postgres", runner: Runner = default_runner):
        self.container, self.dbname, self.user, self.runner = container, dbname, user, runner

    def query(self, sql: str) -> list[dict]:
        """Run ``sql`` in a READ ONLY transaction; return rows as dicts (JSON-typed values)."""
        inner = sql.strip().rstrip(";")
        script = (
            "BEGIN READ ONLY;\n"
            f"SELECT coalesce(json_agg(q), '[]'::json) FROM ({inner}) q;\n"
            "ROLLBACK;\n"
        )
        argv = ["docker", "exec", "-i", self.container, "psql", "-U", self.user, "-d", self.dbname,
                "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1"]
        proc = self.runner(argv, script)
        if proc.returncode != 0:
            raise DbError(proc.stderr.strip() or f"psql exited with {proc.returncode}")
        out = proc.stdout.strip()
        try:
            return json.loads(out) if out else []
        except json.JSONDecodeError as exc:
            raise DbError(f"unparsable psql output: {proc.stdout[:300]}") from exc


READONLY_ROLE = "amcr_import_readonly"

_READONLY_ROLE_SQL = f"""
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{READONLY_ROLE}') THEN
    CREATE ROLE {READONLY_ROLE} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
  END IF;
END $$;
GRANT pg_read_all_data TO {READONLY_ROLE};
ALTER ROLE {READONLY_ROLE} SET default_transaction_read_only = on;
"""


def ensure_readonly_role(container: str, dbname: str, runner: Runner = default_runner) -> None:
    """Create (idempotently) the SELECT-only role the generator agent queries the database with."""
    argv = ["docker", "exec", "-i", container, "psql", "-U", "postgres", "-d", dbname,
            "-X", "-q", "-v", "ON_ERROR_STOP=1"]
    proc = runner(argv, _READONLY_ROLE_SQL)
    if proc.returncode != 0:
        raise DbError(proc.stderr.strip() or f"psql exited with {proc.returncode}")
