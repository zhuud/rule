"""Shared public outcomes of the sy-sso Skill plus the URL and JSON helpers every protocol module needs."""

import json
import os
import re
import ssl
from urllib.parse import parse_qsl, urlencode, urlsplit


ORIGIN = "https://sso.sy.soyoung.com"
GATEWAY = "https://security.soyoung.com"
CALLBACK = "/_/auth/callback"
MAX_BODY = 1 << 20
MESSAGES = {
    "AUTH_REQUIRED": "没有有效登录态；请先运行 sy-sso login --system <系统>",
    "AUTH_TIMEOUT": "本次扫码未在有效期内完成",
    "CANCELED": "操作已取消",
    "INVALID_INPUT": "参数不正确",
    "CONFIG_ERROR": "配置无效",
    "DEPENDENCY_MISSING": "缺少必需的第三方依赖",
    "IDENTITY_MISMATCH": "当前业务账号与预期不一致",
    "PERMISSION_DENIED": "应用拒绝当前账号的请求",
    "SESSION_CONFLICT": "同一会话目录已有命令在验证或登录",
    "REQUEST_ERROR": "网络不可达、服务端拒绝或协议响应异常",
    "LOCAL_ERROR": "本地会话目录、权限或存储不可用",
}


class Failure(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def tls_context():
    """The interpreter's own trust store, independent of caller overrides."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    paths = ssl.get_default_verify_paths()
    cafile, capath = paths.openssl_cafile, paths.openssl_capath
    cafile = cafile if cafile and os.path.isfile(cafile) else None
    capath = capath if capath and os.path.isdir(capath) else None
    _require(cafile or capath, "LOCAL_ERROR")
    ctx.load_verify_locations(cafile=cafile, capath=capath)
    return ctx


def _url(base, path, params=None):
    return base + path + ("?" + urlencode(params) if params else "")


def _parts(url):
    try:
        return urlsplit(url)
    except (ValueError, TypeError):
        raise Failure("REQUEST_ERROR") from None


def _same_origin(base, url):
    p = _parts(url) if isinstance(url, str) else None
    return p is not None and p.scheme + "://" + p.netloc == base and not p.username and not p.fragment


def _query(url):
    p = _parts(url)
    # parse_qsl keeps malformed escapes; the reference's ParseQuery rejects them before decoding.
    if re.search(r"%(?![0-9a-fA-F]{2})", p.query):
        raise Failure("REQUEST_ERROR")
    try:
        return parse_qsl(p.query, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=32)
    except ValueError:
        raise Failure("REQUEST_ERROR") from None


def _single(pairs, key):
    values = [v for k, v in pairs if k == key]
    return values[0] if len(values) == 1 else None


def _count(pairs, key):
    return len([1 for k, _ in pairs if k == key])


def _json(raw):
    def hook(pairs):
        obj = dict(pairs)
        _require(len(obj) == len(pairs))
        return obj

    def reject(_):
        raise ValueError()

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=hook, parse_constant=reject)
    except (ValueError, UnicodeError, RecursionError):
        raise Failure("REQUEST_ERROR") from None


def _envelope(raw, code_key, data_key):
    envelope = _json(raw)
    _require(isinstance(envelope, dict) and type(envelope.get(code_key)) is int, "REQUEST_ERROR")
    return envelope[code_key], envelope.get(data_key)


def _require(condition, code="REQUEST_ERROR"):
    if not condition:
        raise Failure(code)
