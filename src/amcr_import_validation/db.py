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
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        try:
            return json.loads(lines[-1]) if lines else []
        except json.JSONDecodeError as exc:
            raise DbError(f"unparsable psql output: {proc.stdout[:300]}") from exc
