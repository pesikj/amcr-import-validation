"""HTTP client for the aiscr-webamcr bulk import ("Hromadný import") admin endpoints."""

import html
import re
import time
from collections.abc import Callable
from pathlib import Path

import httpx
from pydantic import BaseModel

TERMINAL_PHASES = ("finished", "stopped", "canceled", "failed")
AWAITING_APPROVAL = "awaiting_approval"
JOB_ID_RE = re.compile(r"data-import-progress(?:-report)?/([A-Za-z0-9]{20})")
CSRF_RE = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')
PROGRESS_KEYS = ("phase", "status", "status_message", "finished_record_count", "validation_cursor",
                 "progress_cursor", "files_cursor", "failure_reason")


class PreconditionError(Exception):
    """The run cannot continue: maintenance off, import lock busy, own job pending, login failed."""


class UploadRejected(Exception):
    """The upload form was rejected before a job was created."""


class JobResult(BaseModel):
    job_id: str | None
    final_phase: str | None
    stuck: bool = False
    upload_rejected: bool = False
    upload_error: str | None = None
    approved: bool = False
    start_error: str | None = None
    progress_history: list[dict] = []
    last_progress: dict | None = None


def _text(markup: str, limit: int = 500) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", markup))).strip()[:limit]


class WebamcrClient:
    def __init__(
        self,
        base_url: str,
        user: str,
        password: str,
        transport: httpx.BaseTransport | None = None,
        verify_tls: bool = False,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.base_url = base_url.rstrip("/")
        self.user, self.password = user, password
        self.clock, self.sleep = clock, sleep
        self.http = httpx.Client(base_url=self.base_url, transport=transport, verify=verify_tls, timeout=120)

    # -- helpers -----------------------------------------------------------
    def _referer(self, path: str) -> dict[str, str]:
        return {"Referer": f"{self.base_url}{path}"}

    def _ajax_headers(self, path: str) -> dict[str, str]:
        return {"X-CSRFToken": self.http.cookies.get("csrftoken", ""), **self._referer(path)}

    @staticmethod
    def _csrf(markup: str) -> str:
        m = CSRF_RE.search(markup)
        return m.group(1) if m else ""

    # -- endpoints ---------------------------------------------------------
    def login(self) -> None:
        path = "/admin/login/"
        page = self.http.get(path)
        resp = self.http.post(
            path,
            data={"csrfmiddlewaretoken": self._csrf(page.text), "username": self.user,
                  "password": self.password, "next": "/admin/"},
            headers=self._referer(path),
        )
        if resp.status_code not in (301, 302):
            raise PreconditionError(f"login failed for {self.user} (HTTP {resp.status_code})")

    def upload(self, zip_path: Path, performed_action: str, null_values: str, continue_on_error: bool) -> str:
        path = "/admin/import-data/"
        page = self.http.get(path)
        if m := JOB_ID_RE.search(page.text):
            raise PreconditionError(f"a previous import job {m.group(1)} of this user is still active")
        if 'enctype="multipart/form-data"' not in page.text:
            raise PreconditionError(f"import upload form not available: {_text(page.text)}")
        data = {"csrfmiddlewaretoken": self._csrf(page.text), "performed_action": performed_action,
                "null_values": null_values}
        if continue_on_error:
            data["continue_on_error"] = "on"
        with open(zip_path, "rb") as fh:
            resp = self.http.post(path, data=data, files={"data_file": (zip_path.name, fh, "application/zip")},
                                  headers=self._referer(path))
        if m := JOB_ID_RE.search(resp.text):
            return m.group(1)
        errors = re.findall(r'<(?:ul class="errorlist"|p class="errornote")[^>]*>(.*?)</(?:ul|p)>', resp.text, re.S)
        if errors:
            raise UploadRejected(" | ".join(_text(e) for e in errors))
        raise PreconditionError(f"upload did not start a job: {_text(resp.text)}")

    def progress(self, job_id: str) -> dict:
        resp = self.http.get(f"/data-import-progress/{job_id}")
        try:
            return resp.json() | {"http_status": resp.status_code}
        except ValueError:
            return {"http_status": resp.status_code, "phase": None, "raw": resp.text[:500]}

    def _post_ajax(self, path: str) -> httpx.Response:
        return self.http.post(path, headers=self._ajax_headers("/admin/import-data/"))

    def start(self, job_id: str) -> httpx.Response:
        return self._post_ajax(f"/data-import-start/{job_id}")

    def cancel(self, job_id: str) -> httpx.Response:
        return self._post_ajax(f"/data-import-cancel/{job_id}")

    def download_report(self, job_id: str, dest: Path) -> bool:
        resp = self.http.get(f"/data-import-progress-report/{job_id}")
        if resp.status_code != 200:
            return False
        dest.write_bytes(resp.content)
        return True

    # -- whole job ---------------------------------------------------------
    def run_job(self, zip_path: Path, performed_action: str, null_values: str, continue_on_error: bool,
                stuck_timeout_s: float, poll_interval_s: float) -> JobResult:
        """Upload, wait for validation, approve, wait for a terminal phase; detect stuck jobs."""
        job_id = self.upload(zip_path, performed_action, null_values, continue_on_error)
        result = JobResult(job_id=job_id, final_phase=None)
        last_key, last_change = None, self.clock()
        while True:
            p = self.progress(job_id)
            result.last_progress = p
            phase = p.get("phase")
            key = tuple(p.get(k) for k in PROGRESS_KEYS)
            if key != last_key:
                result.progress_history.append({k: p.get(k) for k in PROGRESS_KEYS} | {"t": self.clock()})
                last_key, last_change = key, self.clock()
            if phase in TERMINAL_PHASES:
                result.final_phase = phase
                return result
            if phase == AWAITING_APPROVAL and not result.approved:
                resp = self.start(job_id)
                if resp.status_code >= 400:
                    result.start_error = f"HTTP {resp.status_code}: {resp.text[:500]}"
                    result.final_phase = phase
                    self.cancel(job_id)
                    return result
                result.approved = True
                last_change = self.clock()
            elif self.clock() - last_change > stuck_timeout_s:
                result.stuck = True
                result.final_phase = phase
                self.cancel(job_id)
                return result
            self.sleep(poll_interval_s)
