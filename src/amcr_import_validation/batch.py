"""Per-round artifact paths, batch zipping and ident extraction."""

import csv
import io
import sys
import zipfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class RoundDir(BaseModel):
    model_config = ConfigDict(frozen=True)
    path: Path

    def _f(self, name: str) -> Path:
        return self.path / name

    batch_dir = property(lambda self: self._f("batch"))
    zip_path = property(lambda self: self._f("batch.zip"))
    attack_md = property(lambda self: self._f("attack.md"))
    expected_json = property(lambda self: self._f("expected.json"))
    generator_result_json = property(lambda self: self._f("generator_result.json"))
    static_verdict_json = property(lambda self: self._f("static_verdict.json"))
    pre_snapshot_json = property(lambda self: self._f("pre_snapshot.json"))
    post_snapshot_json = property(lambda self: self._f("post_snapshot.json"))
    pre_fedora_json = property(lambda self: self._f("pre_fedora.json"))
    post_fedora_json = property(lambda self: self._f("post_fedora.json"))
    db_diff_json = property(lambda self: self._f("db_diff.json"))
    fedora_diff_json = property(lambda self: self._f("fedora_diff.json"))
    job_json = property(lambda self: self._f("job.json"))
    report_xlsx = property(lambda self: self._f("report.xlsx"))
    logs_txt = property(lambda self: self._f("logs.txt"))
    live_verdict_json = property(lambda self: self._f("live_verdict.json"))
    error_txt = property(lambda self: self._f("error.txt"))


def round_dir(run_dir: Path, n: int) -> RoundDir:
    return RoundDir(path=run_dir / f"round-{n:03d}")


def zip_batch(rd: RoundDir) -> Path:
    with zipfile.ZipFile(rd.zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for csv_path in sorted(rd.batch_dir.glob("*.csv")):
            zf.write(csv_path, arcname=csv_path.name)
    return rd.zip_path


csv.field_size_limit(sys.maxsize)


def batch_idents(rd: RoundDir) -> dict[str, list[str]]:
    """Mapper key (CSV stem) -> non-empty first-column values of data rows."""
    result: dict[str, list[str]] = {}
    for csv_path in sorted(rd.batch_dir.glob("*.csv")):
        text = csv_path.read_bytes().decode("utf-8-sig", errors="replace")
        rows: list[list[str]] = []
        try:
            rows = list(csv.reader(io.StringIO(text)))
        except csv.Error:
            # Malformed CSV is a legitimate attack: fall back to the text before the first comma per line.
            rows = [[line.split(",", 1)[0].strip('"')] for line in text.splitlines()]
        result[csv_path.stem] = [row[0].strip() for row in rows[1:] if row and row[0].strip()]
    return result
