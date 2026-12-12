import json
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import httpx
import pytest

from amcr_import_validation.maintenance import _is_active
from amcr_import_validation.webamcr import PreconditionError, UploadRejected, WebamcrClient

JOB = "AbCdEfGhIjKlMnOpQrSt"
LOGIN_PAGE = '<form id="login-form"><input type="hidden" name="csrfmiddlewaretoken" value="tok"></form>'
UPLOAD_FORM = (
    '<form method="post" enctype="multipart/form-data">'
    '<input type="hidden" name="csrfmiddlewaretoken" value="tok2"></form>'
)
POLLING_UI = f'<script>const downloadReportUrl = "/data-import-progress-report/{JOB}"</script>'
NOT_MAINTENANCE = "<p>Import je možný pouze během odstávky.</p>"
# webamcr re-renders the bare form on validation errors (field errors are not rendered)
FORM_ERROR = UPLOAD_FORM


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Server:
    """Scripted fake of the webamcr endpoints."""

    def __init__(self, progress_phases, upload_response=POLLING_UI, import_page=UPLOAD_FORM, login_ok=True):
        self.progress_phases = list(progress_phases)
        self.upload_response = upload_response
        self.import_page = import_page
        self.login_ok = login_ok
        self.calls: list[tuple[str, str]] = []
        self.start_headers = None
        self.upload_body = b""
        self.after_stop: list[str] | None = None
        self.fail_progress_times = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if path == "/admin/login/":
            if request.method == "GET":
                return httpx.Response(200, text=LOGIN_PAGE, headers={"set-cookie": "csrftoken=ck; Path=/"})
            if self.login_ok:
                return httpx.Response(302, headers={"location": "/admin/", "set-cookie": "sessionid=s; Path=/"})
            return httpx.Response(200, text=LOGIN_PAGE)
        if path == "/admin/import-data/":
            if request.method == "GET":
                return httpx.Response(200, text=self.import_page)
            self.upload_body = request.content
            return httpx.Response(200, text=self.upload_response)
        if path == f"/data-import-progress/{JOB}" and self.fail_progress_times:
            self.fail_progress_times -= 1
            raise httpx.ConnectError("runserver reloading")
        if path == f"/data-import-progress/{JOB}":
            phase = self.progress_phases.pop(0) if len(self.progress_phases) > 1 else self.progress_phases[0]
            return httpx.Response(200, json={"phase": phase, "status": "x", "finished_record_count": 0})
        if path == f"/data-import-start/{JOB}":
            self.start_headers = request.headers
            return httpx.Response(200, json={"result": "ok"})
        if path == f"/data-import-cancel/{JOB}":
            return httpx.Response(200, json={"result": "ok"})
        if path == f"/data-import-stop/{JOB}" and request.method == "GET":
            if self.after_stop:
                self.progress_phases = list(self.after_stop)
            return httpx.Response(200, json={"result": "ok"})
        if path == f"/data-import-progress-report/{JOB}":
            return httpx.Response(200, content=b"PK-xlsx")
        return httpx.Response(404)


def client(server, clock=None):
    clock = clock or FakeClock()
    c = WebamcrClient("https://web", "a@b.cz", "pw", transport=httpx.MockTransport(server), clock=clock.now, sleep=clock.sleep)
    c.login()
    return c


def test_happy_path_approves_and_finishes(tmp_path):
    srv = Server(["validating", "awaiting_approval", "importing", "finished"])
    zip_path = tmp_path / "b.zip"
    zip_path.write_bytes(b"zip")
    res = client(srv).run_job(zip_path, "update", "", False, stuck_timeout_s=600, poll_interval_s=1)
    assert res.job_id == JOB
    assert res.final_phase == "finished"
    assert res.approved is True
    assert srv.calls.count(("POST", f"/data-import-start/{JOB}")) == 1
    assert srv.start_headers["x-csrftoken"] == "ck"
    assert b'name="performed_action"' in srv.upload_body and b"update" in srv.upload_body
    assert b'name="continue_on_error"' not in srv.upload_body


def test_continue_on_error_sent_when_true(tmp_path):
    srv = Server(["finished"])
    (tmp_path / "b.zip").write_bytes(b"zip")
    client(srv).run_job(tmp_path / "b.zip", "insert", "NULL", True, 600, 1)
    assert b'name="continue_on_error"' in srv.upload_body and b"NULL" in srv.upload_body


def test_validation_failed_no_approval(tmp_path):
    srv = Server(["validating", "failed"])
    (tmp_path / "b.zip").write_bytes(b"zip")
    res = client(srv).run_job(tmp_path / "b.zip", "insert", "", False, 600, 1)
    assert res.approved is False
    assert res.final_phase == "failed"


def test_stuck_cancels(tmp_path):
    srv = Server(["validating", "awaiting_approval", "importing"])  # importing forever
    (tmp_path / "b.zip").write_bytes(b"zip")
    res = client(srv).run_job(tmp_path / "b.zip", "insert", "", False, stuck_timeout_s=600, poll_interval_s=10)
    assert res.stuck is True
    assert res.final_phase == "importing"  # never reached a terminal phase within the grace period
    assert ("GET", f"/data-import-stop/{JOB}") in srv.calls


def test_upload_maintenance_off_raises_precondition(tmp_path):
    srv = Server(["finished"], import_page=NOT_MAINTENANCE)
    (tmp_path / "b.zip").write_bytes(b"zip")
    with pytest.raises(PreconditionError, match="odstávky"):
        client(srv).run_job(tmp_path / "b.zip", "insert", "", False, 600, 1)


def test_existing_job_raises_precondition(tmp_path):
    srv = Server(["finished"], import_page=POLLING_UI)
    (tmp_path / "b.zip").write_bytes(b"zip")
    with pytest.raises(PreconditionError, match=JOB):
        client(srv).run_job(tmp_path / "b.zip", "insert", "", False, 600, 1)


def test_upload_form_error_rejected(tmp_path):
    srv = Server(["finished"], upload_response=FORM_ERROR)
    (tmp_path / "b.zip").write_bytes(b"zip")
    with pytest.raises(UploadRejected, match="form"):
        client(srv).run_job(tmp_path / "b.zip", "insert", "", False, 600, 1)


def test_login_failure():
    with pytest.raises(PreconditionError, match="login"):
        client(Server(["finished"], login_ok=False))


def test_download_report(tmp_path):
    srv = Server(["finished"])
    assert client(srv).download_report(JOB, tmp_path / "r.xlsx") is True
    assert (tmp_path / "r.xlsx").read_bytes() == b"PK-xlsx"


def test_job_result_json_roundtrip(tmp_path):
    srv = Server(["finished"])
    (tmp_path / "b.zip").write_bytes(b"zip")
    res = client(srv).run_job(tmp_path / "b.zip", "insert", "", False, 600, 1)
    assert json.loads(res.model_dump_json())["final_phase"] == "finished"


PRAGUE = ZoneInfo("Europe/Prague")


def test_is_active_past_start():
    assert _is_active(date(2026, 12, 1), time(8, 0), datetime(2026, 12, 12, 9, 0, tzinfo=PRAGUE)) is True


def test_is_active_future_start():
    assert _is_active(date(2026, 12, 13), time(8, 0), datetime(2026, 12, 12, 9, 0, tzinfo=PRAGUE)) is False


@pytest.mark.live
def test_live_is_maintenance_on():
    from amcr_import_validation.db import PsqlDocker
    from amcr_import_validation.maintenance import is_maintenance_on

    assert isinstance(is_maintenance_on(PsqlDocker("aiscr-webamcr-db-1", "aiscrrestore")), bool)


def test_stuck_while_importing_uses_stop_and_waits_for_terminal(tmp_path):
    srv = Server(["validating", "awaiting_approval", "importing"])
    srv.after_stop = ["importing", "stopped"]
    (tmp_path / "b.zip").write_bytes(b"zip")
    res = client(srv).run_job(tmp_path / "b.zip", "insert", "", False, stuck_timeout_s=600, poll_interval_s=10)
    assert ("GET", f"/data-import-stop/{JOB}") in srv.calls
    assert ("POST", f"/data-import-cancel/{JOB}") not in srv.calls
    assert res.stuck is True and res.stuck_phase == "importing" and res.final_phase == "stopped"


def test_stuck_while_validating_uses_cancel(tmp_path):
    srv = Server(["validating"])
    (tmp_path / "b.zip").write_bytes(b"zip")
    res = client(srv).run_job(tmp_path / "b.zip", "insert", "", False, stuck_timeout_s=600, poll_interval_s=10)
    assert ("POST", f"/data-import-cancel/{JOB}") in srv.calls
    assert res.stuck_phase == "validating"


def test_transient_progress_error_is_tolerated(tmp_path):
    srv = Server(["validating", "awaiting_approval", "importing", "finished"])
    srv.fail_progress_times = 2
    (tmp_path / "b.zip").write_bytes(b"zip")
    res = client(srv).run_job(tmp_path / "b.zip", "insert", "", False, 600, 1)
    assert res.final_phase == "finished"


def test_non_dict_progress_json_is_tolerated():
    def handler(request):
        if request.url.path.startswith("/data-import-progress/"):
            return httpx.Response(200, json=["not", "a", "dict"])
        return Server(["finished"])(request)

    c = WebamcrClient("https://web", "u", "p", transport=httpx.MockTransport(handler))
    assert c.progress(JOB)["phase"] is None


def test_start_transport_error_recorded_and_job_cancelled(tmp_path):
    srv = Server(["validating", "awaiting_approval"])

    def handler(request):
        if request.url.path == f"/data-import-start/{JOB}":
            raise httpx.ReadTimeout("slow")
        return srv(request)

    (tmp_path / "b.zip").write_bytes(b"zip")
    clock = FakeClock()
    c = WebamcrClient("https://web", "u", "p", transport=httpx.MockTransport(handler), clock=clock.now, sleep=clock.sleep)
    c.login()
    res = c.run_job(tmp_path / "b.zip", "insert", "", False, 600, 1)
    assert "ReadTimeout" in res.start_error
    assert ("POST", f"/data-import-cancel/{JOB}") in srv.calls


def test_phase_transitions_logged(tmp_path, caplog):
    caplog.set_level("INFO", logger="amcr_import_validation")
    srv = Server(["validating", "validating", "awaiting_approval", "importing", "finished"])
    (tmp_path / "b.zip").write_bytes(b"zip")
    client(srv).run_job(tmp_path / "b.zip", "insert", "", False, 600, 1)
    text = caplog.text
    assert f"job {JOB}" in text and "approved" in text
    assert text.count("phase validating") == 1  # only on change
    assert "phase finished" in text
