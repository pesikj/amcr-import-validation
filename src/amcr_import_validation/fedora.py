"""Fedora (fcrepo) snapshot of record containers: existence, ETag, metadata hash, children."""

import hashlib
import re
from collections.abc import Iterable
from urllib.parse import quote

import httpx

CONTAINS_RE = re.compile(r"<[^>]+> <http://www\.w3\.org/ns/ldp#contains> <([^>]+)>")


def _record(http: httpx.Client, base_url: str, ident: str) -> dict | None:
    url = f"{base_url}/record/{quote(ident, safe='')}"
    try:
        resp = http.get(url, headers={"Accept": "application/n-triples"})
        if resp.status_code in (404, 410):
            return None
        if resp.status_code != 200:
            return {"error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
        children = sorted(c.removeprefix(f"{url}/") for c in CONTAINS_RE.findall(resp.text))
        meta = http.get(f"{url}/metadata")
        meta_hash = hashlib.sha256(meta.content).hexdigest() if meta.status_code == 200 else None
        return {"container_etag": resp.headers.get("etag"), "metadata_sha256": meta_hash, "children": children}
    except httpx.HTTPError as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def fedora_snapshot(base_url: str, auth: tuple[str, str] | None, idents: Iterable[str],
                    transport: httpx.BaseTransport | None = None) -> dict:
    base_url = base_url.rstrip("/")
    with httpx.Client(auth=auth, transport=transport, timeout=60) as http:
        return {ident: _record(http, base_url, ident) for ident in sorted(set(idents))}


def diff_fedora(pre: dict, post: dict) -> dict:
    diff: dict = {}
    for ident in set(pre) | set(post):
        before, after = pre.get(ident), post.get(ident)
        if before == after:
            continue
        change = "added" if before is None else "removed" if after is None else "modified"
        diff[ident] = {"change": change, "before": before, "after": after}
    return diff
