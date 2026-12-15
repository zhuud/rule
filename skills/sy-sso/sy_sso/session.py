"""One system's working state and the login / status entry points behind sy_sso.auth."""

import os
import re

from . import legacy
from .appauth import AppSession
from .common import GATEWAY, ORIGIN, Failure, _require
from .gateway import _Gateway, _Http, account
from .legacy import _Legacy
from .protocol import Client
from .qr import wait_for_scan
from .store import Store


SCAN_INTERVAL = 1
SCAN_TIMEOUT = 180
_ORIGIN = re.compile(r"https://[a-z0-9.-]+(?::[0-9]{1,5})?|http://127\.0\.0\.1:([1-9][0-9]{0,4})")


def _spec(system, registry):
    _require(isinstance(system, str) and system in registry, "INVALID_INPUT")
    return registry[system]


def _env_origin(name, default):
    value = os.environ.get(name)
    if not value:
        return default
    match = _ORIGIN.fullmatch(value)
    _require(match and (value.startswith("https://") or int(match[1]) <= 65535), "LOCAL_ERROR")
    return value


def protocol_origin(system, registry):
    gateway = _spec(system, registry)["protocol"] == "gateway"
    return _env_origin("SY_SSO_GATEWAY_ORIGIN", GATEWAY) if gateway else _env_origin("SY_SSO_ORIGIN", ORIGIN)


def system_origin(system, registry):
    spec = _spec(system, registry)
    value = _env_origin(spec["env"], spec["app_origin"])
    if value.startswith("http://"):
        _require(protocol_origin(system, registry).startswith("http://127.0.0.1:"), "LOCAL_ERROR")
    return value


def _cookie_for_path(cookies, path, name):
    for row in cookies:
        if row["name"] == name and row["value"] and (path == row["path"] or path.startswith(row["path"].removesuffix("/") + "/")):
            return row
    return None


class _Session:
    """One system's working state: protocol jars plus the application jar, all bound to the negotiated origins."""

    def __init__(self, system, registry, *, protocol_record=None, app_record=None):
        self.system, self.spec, self.registry = system, _spec(system, registry), registry
        self.key = (system, system_origin(system, registry), protocol_origin(system, registry))
        self.protocol_record = protocol_record
        self.app_record = app_record
        auth_cookies = [n for n in self.spec["app_cookies"] if n in ("sy_sso_token", "secgate_token")]
        self.app = _Http(self.key[1], app_record["cookies"] if app_record else (),
                         managed=self.spec["app_cookies"], auth=auth_cookies, referer=self.key[1] + self.spec["entry_path"])
        if self.spec["protocol"] == "gateway":
            self.gateway = _Http(self.key[2], protocol_record["cookies"] if protocol_record else (),
                                 managed=("sy_sso_token",), auth=("sy_sso_token",))
            self.sso = None
        else:
            self.gateway = None
            self.sso = Client(self.key[2], protocol_record["cookies"] if protocol_record else ())

    def flow(self):
        if self.gateway:
            return _Gateway(self.system, self.spec, self.app, self.gateway)
        return _Legacy(self.spec, self.app, self.sso, self.protocol_record)

    def verify(self):
        """Call the application's own identity endpoint; returns the verified account (or "" for page systems)."""
        verify = self.spec["verify"]
        app = AppSession(self.key[1], entry_path=self.spec["entry_path"], cookies=self.app.cookies(), app_cookies=self.spec["app_cookies"])
        raw = app.post_json(verify["path"], verify["body"]) if verify["method"] == "POST" else app.get(verify["path"])
        user = account(self.spec, raw)
        self.app.restore(app.cookies())
        _require(all(app.has_cookies(n) for n in self.spec["required"]), "AUTH_REQUIRED")
        if "path_required" in self.spec:
            path, names = self.spec["path_required"]
            _require(all(_cookie_for_path(app.cookies(), path, n) for n in names), "AUTH_REQUIRED")
        return user or (self.app_record["user"] if self.app_record else "")

    def protocol_snapshot(self):
        if self.gateway:
            return self.flow().snapshot()
        saved = dict(self.protocol_record or {})
        saved.update({"version": 1, "origin": self.key[2], "cookies": self.sso.cookies()})
        return saved


def _save_app(session, store, user):
    record = {"version": 1, "origin": session.key[1], "system": session.system, "user": user, "cookies": session.app.managed()}
    if record != session.app_record:
        store.save(session.system, record, expected=session.app_record)
    return record


def _open(system, registry):
    spec = _spec(system, registry)
    store = Store()
    store.__enter__()
    try:
        protocol_record = store.load("gateway" if spec["protocol"] == "gateway" else "sso")
        app_record = store.load(system)
        return store, _Session(system, registry, protocol_record=protocol_record, app_record=app_record)
    except BaseException:
        store.__exit__(None, None, None)
        raise


def _ensure(system, registry, *, interactive, interval, timeout, output):
    """Reuse the saved application session, otherwise authorize silently; scanning only when interactive."""
    spec = _spec(system, registry)
    store, session = _open(system, registry)
    try:
        if session.app_record:
            try:
                user = session.verify()
            except Failure as exc:
                if exc.code != "AUTH_REQUIRED":
                    raise
            else:
                return _save_app(session, store, user)
        # Authorization always starts from empty application cookies; only the protocol session is reused.
        session.app.restore(())
        if spec["protocol"] == "gateway":
            flow = session.flow()
            login = flow.begin()
            reused = flow.logged_in()
            if reused or interactive:
                if not reused:
                    _require(not login.get("callback"), "AUTH_REQUIRED")
                    url, state, expire = flow.generate_qr()

                    def poll():
                        outcome = flow.poll(state)
                        # An expired QR is a retryable wait outcome, not an auth failure: report AUTH_TIMEOUT so the
                        # caller issues a fresh code instead of being told to log in again.
                        _require(outcome != "expired", "AUTH_TIMEOUT")
                        return outcome if outcome == "ok" else None

                    wait_for_scan(url, output, poll, interval=interval, timeout=min(timeout, expire))
                flow.exchange(login)
                _require(flow.logged_in(), "AUTH_REQUIRED")
                # A confirmed gateway authorization survives a later application verification failure (gateway.go:63-73).
                _save_gateway(session, store)
                flow.bootstrap()
        else:
            record = legacy.identity(session, interactive=interactive, interval=interval, timeout=timeout, output=output,
                                     confirm=lambda updated, expected: store.save("sso", updated, expected=expected))
            flow = session.flow()
            flow.exchange(flow.authorize(record["token"]))
        record = _save_app(session, store, session.verify())
        if session.sso:
            store.save("sso", session.protocol_snapshot(), expected=session.protocol_record)
        return record
    finally:
        store.__exit__(None, None, None)


def _save_gateway(session, store):
    expected = session.protocol_record
    session.protocol_record = snapshot = session.flow().snapshot()
    store.save("gateway", snapshot, expected=expected)


def _check(system, registry):
    """Verify the saved application session without invoking either authorization protocol."""
    store, session = _open(system, registry)
    try:
        _require(session.app_record is not None, "AUTH_REQUIRED")
        return _save_app(session, store, session.verify())["user"]
    finally:
        store.__exit__(None, None, None)


def _bind(system, registry, record):
    spec = _spec(system, registry)
    return AppSession(record["origin"], entry_path=spec["entry_path"], cookies=record["cookies"],
                      app_cookies=spec["app_cookies"], user=record["user"])

