"""Maintenance-mode check, replicating ``core.utils.is_maintenance_in_progress`` in aiscr-webamcr.

Note: webamcr caches the maintenance record for up to 600 s, so a freshly enabled
maintenance may not be visible to the app yet; the upload page then reports it
and ``WebamcrClient`` raises ``PreconditionError``.
"""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from amcr_import_validation.db import PsqlDocker

PRAGUE = ZoneInfo("Europe/Prague")

QUERY = """
SELECT datum_odstavky, cas_odstavky FROM odstavky_systemu
WHERE info_od <= CURRENT_DATE AND status
ORDER BY datum_odstavky DESC, cas_odstavky DESC LIMIT 1"""


def _is_active(datum: date, cas: time, now: datetime) -> bool:
    return datetime.combine(datum, cas, tzinfo=PRAGUE) <= now


def is_maintenance_on(db: PsqlDocker, now: datetime | None = None) -> bool:
    rows = db.query(QUERY)
    if not rows:
        return False
    row = rows[0]
    return _is_active(date.fromisoformat(row["datum_odstavky"]), time.fromisoformat(row["cas_odstavky"]),
                      now or datetime.now(PRAGUE))
