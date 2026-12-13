import hashlib

import httpx
import pytest

from amcr_import_validation.fedora import diff_fedora, fedora_snapshot

BASE = "http://f/rest/AMCR"


def fedora(records: dict[str, dict] , status_override: dict[str, int] | None = None):
    """records: ident -> {"etag": str, "metadata": bytes | None, "children": [str]}"""
    status_override = status_override or {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/rest/AMCR/record/")
        ident, _, rest = path.partition("/")
        if ident in status_override:
            return httpx.Response(status_override[ident], text="err")
        rec = records.get(ident)
        if rec is None:
            return httpx.Response(404)
        if rest == "":
            triples = "".join(
                f"<{BASE}/record/{ident}> <http://www.w3.org/ns/ldp#contains> <{BASE}/record/{ident}/{c}> .\n"
                for c in rec["children"]
            )
            return httpx.Response(200, text=triples, headers={"etag": rec["etag"]})
        if rest == "metadata":
            if rec["metadata"] is None:
                return httpx.Response(404)
            return httpx.Response(200, content=rec["metadata"])
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def snap(records, idents, **kw):
    return fedora_snapshot(BASE, ("u", "p"), idents, transport=fedora(records, **kw))


def test_snapshot_present_record():
    s = snap({"D1": {"etag": "e1", "metadata": b"<x/>", "children": ["metadata", "file"]}}, ["D1"])
    assert s["D1"] == {"container_etag": "e1", "metadata_sha256": hashlib.sha256(b"<x/>").hexdigest(),
                       "children": ["file", "metadata"]}


def test_snapshot_absent_is_none():
    assert snap({}, ["NOPE"]) == {"NOPE": None}


def test_server_error_recorded_not_raised():
    s = snap({}, ["D1"], status_override={"D1": 500})
    assert "500" in s["D1"]["error"]


def test_absent_then_present_is_added():
    pre = snap({}, ["D1"])
    post = snap({"D1": {"etag": "e", "metadata": b"m", "children": []}}, ["D1"])
    assert diff_fedora(pre, post)["D1"]["change"] == "added"


def test_removed():
    pre = snap({"D1": {"etag": "e", "metadata": b"m", "children": []}}, ["D1"])
    assert diff_fedora(pre, snap({}, ["D1"]))["D1"]["change"] == "removed"


def test_metadata_change_is_modified_and_unchanged_omitted():
    pre = snap({"D1": {"etag": "e", "metadata": b"m", "children": []},
                "D2": {"etag": "e", "metadata": b"m", "children": []}}, ["D1", "D2"])
    post = snap({"D1": {"etag": "e2", "metadata": b"m2", "children": []},
                 "D2": {"etag": "e", "metadata": b"m", "children": []}}, ["D1", "D2"])
    d = diff_fedora(pre, post)
    assert d["D1"]["change"] == "modified" and "D2" not in d


def test_weird_idents_are_url_quoted():
    s = snap({}, ["a b/../c"])
    assert s == {"a b/../c": None}


@pytest.mark.live
def test_live_fedora_record():
    import json
    import os

    secrets = json.load(open("/Users/jiripesik/repositories/aiscr-webamcr/secrets.alternative.json"))
    auth = (os.environ.get("AMCR_FEDORA_USER", "AMCRAdmin"),
            os.environ.get("AMCR_FEDORA_PASSWORD", secrets["FEDORA_ADMIN_USER_PASSWORD"]))
    s = fedora_snapshot("http://localhost:8081/rest/AMCR", auth, ["C-DT-209900201"])
    assert s["C-DT-209900201"]["metadata_sha256"]
