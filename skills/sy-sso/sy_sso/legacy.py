"""Wharf over the general SSO: identity, /authorize, application callback (reference internal/wharf/client.go:280-384)."""

import secrets
from urllib.parse import urlencode

from .common import Failure, _count, _parts, _query, _require, _same_origin, _single, _url
from .protocol import Client
from .qr import wait_for_scan

AUTH_CLIENT = "wharf_sy_soyoung_com"
MAX_POLL_FAILURES = 2


class _Legacy:
    def __init__(self, spec, app, sso, record):
        self.spec = spec
        self.app, self.sso, self.record = app, sso, record
        self.base = app.origin

    def authorize(self, token):
        status, location = self.sso.redirect("/authorize?" + urlencode({
            "response_type": "code", "client_id": AUTH_CLIENT, "score": "read",
            "redirect_uri": _url(self.base, self.spec["callback_path"]), "state": _url(self.base, self.spec["entry_path"])}),
            {"Oauth_token": token})
        if status == 401:
            raise Failure("AUTH_REQUIRED")
        _require(status == 302 and isinstance(location, str) and location, "REQUEST_ERROR")
        if _same_origin(self.sso.origin, location) and _parts(location).path == "/user/login":
            raise Failure("AUTH_REQUIRED")
        return location

    def exchange(self, callback):
        pairs = _query(callback)
        _require(_same_origin(self.base, callback) and _parts(callback).path == self.spec["callback_path"]
                 and _single(pairs, "code") and _count(pairs, "code") == 1 and len(pairs) <= 2 and _count(pairs, "error") == 0
                 and all(k in ("code", "state") for k, _ in pairs)
                 and (_count(pairs, "state") == 0 or _single(pairs, "state") == _url(self.base, self.spec["entry_path"])),
                 "REQUEST_ERROR")
        status, location, _ = self.app.step("GET", callback)
        _require(status == 302 and isinstance(location, str) and _same_origin(self.base, location)
                 and _parts(location).path == self.spec["entry_path"] and not _parts(location).query
                 and any(c["name"] == "secgate_token" and c["value"] for c in self.app.managed()), "AUTH_REQUIRED")


def scan(sso, record, *, interval, timeout, output, confirm):
    """First-time general-SSO login: QR over the existing protocol, then identity; the record lands in sso.json.

    A poll failure (429/5xx/network) is tolerated twice before it surfaces, as the reference does (sso/login.go:22-31).
    """
    client = Client(sso.origin)
    url, instance = client.start()
    failures = 0

    def poll():
        nonlocal failures
        try:
            grant = client.poll(instance)
        except Failure as exc:
            if exc.code != "REQUEST_ERROR" or failures >= MAX_POLL_FAILURES:
                raise
            failures += 1
            return None
        failures = 0
        return grant

    grant = wait_for_scan(url, output, poll, interval=interval, timeout=timeout)
    visitor = record["visitor"] if record else secrets.token_hex(16)
    expected, issued = client.exchange(grant, visitor)
    user, rotated = client.identity(issued)
    _require(not expected or user == expected, "IDENTITY_MISMATCH")
    saved = {"version": 1, "origin": client.origin, "visitor": visitor, "user": user,
             "token": rotated or issued, "cookies": client.cookies()}
    confirm(saved, record)
    return saved


def identity(session, *, interactive, interval, timeout, output, confirm):
    """Resume or establish the general SSO session; returns the validated record."""
    record = session.protocol_record
    client = session.sso
    if record:
        try:
            user, rotated = client.identity(record["token"])
            _require(user == record["user"], "IDENTITY_MISMATCH")
            updated = dict(record, token=rotated or record["token"], cookies=client.cookies())
            if updated != record:
                confirm(updated, record)
            session.protocol_record = updated
            return updated
        except Failure as exc:
            if exc.code != "AUTH_REQUIRED":
                raise
    _require(interactive, "AUTH_REQUIRED")
    session.protocol_record = scan(client, record, interval=interval, timeout=timeout, output=output, confirm=confirm)
    session.sso = Client(session.key[2], session.protocol_record["cookies"])
    return session.protocol_record
