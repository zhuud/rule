"""The only source of login state for business Skills: one registry, two authorization protocols."""

import sys

from .common import CALLBACK, _require
from .common import Failure as Failure
from .session import SCAN_INTERVAL, SCAN_TIMEOUT, _bind, _check, _ensure


SYSTEMS = ("pm", "sqlquery", "wharf")
SYSTEMS_REGISTRY = {
    "pm": {"protocol": "gateway", "app_origin": "https://pm.sy.soyoung.com", "entry_path": "/pages/project/main/list/index",
           "callback_path": CALLBACK, "app_cookies": ("sy_sso_token", "secgate_token"), "required": ("sy_sso_token", "secgate_token"),
           "env": "SY_PM_ORIGIN",
           # "Please log in" is a business code with no data: 302 observed on a fresh session, -999 from PM's login
           # middleware (pm-server AuthIssueToken.php:49-65); see gateway.account.
           "verify": {"method": "POST", "path": "/api/issue/const", "body": {"project": "PM"},
                      "pointer": ("current_user", "nick_name"), "auth_codes": (302, -999)}},
    "sqlquery": {"protocol": "gateway", "app_origin": "https://sqlquery.sy.soyoung.com", "entry_path": "/sqlquery/",
                 "callback_path": CALLBACK, "app_cookies": ("sy_sso_token", "secgate_token", "sessionid", "csrftoken"),
                 "required": ("sessionid", "csrftoken"), "path_required": ("/query/", ("sessionid", "csrftoken")),
                 "env": "SY_SQLQUERY_ORIGIN",
                 "verify": {"method": "GET", "path": "/sqlquery/", "html": True, "user": "title"},
                 # The gateway callback alone does not open the application session: SQLQuery then bounces
                 # /login/ -> /authenticate?token=... -> /sqlquery/, and only that chain sets sessionid/csrftoken.
                 "bootstrap": {"login_path": "/login/", "auth_path": ("/authenticate", "/authenticate/"),
                               "param": "token", "landing": ("/", "/sqlquery/")}},
    "wharf": {"protocol": "legacy", "app_origin": "https://wharf.sy.soyoung.com", "entry_path": "/dev/mp",
              "callback_path": CALLBACK, "app_cookies": ("secgate_token", "sy_infra_token"), "required": ("secgate_token",),
              "env": "SY_WHARF_ORIGIN",
              # Wharf keeps business code 403 apart as a rejection (response.go:23-32); PM treats 403 as re-authorise.
              "verify": {"method": "GET", "path": "/api/user/profile", "envelope": ("errorCode", "responseData"),
                         "pointer": ("uid",), "denied_codes": (403,)}},
}


def _validated(system):
    _require(isinstance(system, str) and system in SYSTEMS, "INVALID_INPUT")
    return SYSTEMS_REGISTRY


def login(system, *, interactive=True):
    registry = _validated(system)
    _ensure(system, registry, interactive=interactive, interval=SCAN_INTERVAL, timeout=SCAN_TIMEOUT, output=sys.stderr)
    return {"ok": True, "code": "AUTHENTICATED", "system": system}


def status(system):
    registry = _validated(system)
    return {"ok": True, "code": "AUTHENTICATED", "system": system, "user": _check(system, registry)}


def app_session(system):
    registry = _validated(system)
    record = _ensure(system, registry, interactive=False, interval=SCAN_INTERVAL, timeout=SCAN_TIMEOUT, output=sys.stderr)
    return _bind(system, registry, record)
