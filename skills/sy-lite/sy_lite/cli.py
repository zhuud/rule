"""sy-lite 命令行：status / login / get。"""

import argparse
import sys
from pathlib import Path
from urllib.parse import urlsplit

from sy_sso.bridge import EXIT_CODES as BASE_EXIT_CODES, output

from .auth import HINT, PROBE_PATH, REDIRECTS, Session, logged_out
from .common import MAX_OUTPUT, MESSAGES, LiteError
from .http import Client, Jar, absolute, resolve

EXIT_CODES = {**BASE_EXIT_CODES, "HTTP_ERROR": 1, "OUTPUT_LIMIT": 1}
MAX_HOPS = 3


class Parser(argparse.ArgumentParser):
    def error(self, _):
        raise LiteError("INVALID_INPUT", "参数不合法，请查阅对应子命令的 --help")


def parser():
    root = Parser(prog="sy-lite", description="读取新氧 Lite 原型页面与静态资源")
    subs = root.add_subparsers(dest="command", required=True)
    subs.add_parser("status", help="只校验 Lite 登录态，不发起授权、不扫码")
    subs.add_parser("login", help="用 sy-sso 已有的安全网关会话静默换取 Lite 应用会话；需要扫码时只提示本人运行 sy-sso login")
    get = subs.add_parser("get", help="用应用会话取 Lite 页面或静态资源")
    get.add_argument("target", help="Lite 路径、完整 URL，或相对路径（配合 --base）")
    get.add_argument("--base", help="相对路径所在的页面 URL 或路径")
    get.add_argument("--output", help="把响应体写入文件，并输出一行 JSON 摘要")
    return root


def main(argv=None):
    session = None
    try:
        args = parser().parse_args(argv)
        session = Session()
        if args.command == "status":
            return _emit(_status(session), session)
        if args.command == "login":
            return _emit(_login(session), session)
        return _get(session, args)
    except (LiteError, OSError, KeyboardInterrupt) as exc:
        if not isinstance(exc, LiteError):
            exc = LiteError("CANCELED" if isinstance(exc, KeyboardInterrupt) else "LOCAL_ERROR", "操作未完成")
        raw = output({"ok": False, "code": exc.code, "message": str(exc), **exc.details}, secrets=_secrets(session))
        sys.stderr.buffer.write(raw + b"\n")
        return EXIT_CODES.get(exc.code, 1)


def _secrets(session):
    return tuple(session.secrets) if session is not None else ()


def _emit(result, session):
    raw = output(result, secrets=_secrets(session))
    if len(raw) + 1 > MAX_OUTPUT:
        raise LiteError("OUTPUT_LIMIT", "结果超过 1 MiB；请缩小范围")
    sys.stdout.buffer.write(raw + b"\n")
    return 0


def _authenticated(session, user, **extra):
    return {"ok": True, "code": "AUTHENTICATED", "system": "lite", "user": user,
            "origin": session.origin, **extra}


def _checked(response):
    """探测结果：未登录返回 False；403 与 5xx 说明 Lite 不可用，不能当作会话有效。"""
    if logged_out(response):
        return False
    if response.status == 403:
        raise LiteError("PERMISSION_DENIED", MESSAGES["PERMISSION_DENIED"], status=response.status)
    if response.status >= 500:
        raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"], status=response.status)
    return True


def _status(session):
    """只读校验：没有本地会话就报 AUTH_REQUIRED，绝不发起授权。"""
    jar, user = session.jar()
    if jar is None or not _checked(session.probe(PROBE_PATH, jar)):
        raise LiteError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"], hint=HINT)
    return _authenticated(session, user)


def _login(session):
    jar, user = session.jar()
    probe = None
    if jar is not None:
        probe = session.probe(PROBE_PATH, jar)
        if _checked(probe):
            return _authenticated(session, user, refreshed=False)
    _, user, _, _ = session.authorize(PROBE_PATH, probe)
    return _authenticated(session, user, refreshed=True)


def _fetch(session, target, jar):
    client = Client(session.origin)
    response, retried, hops = None, False, 0
    while True:
        if response is None:
            response = client.get(target, jar)
        if logged_out(response):
            if retried:
                raise LiteError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"], hint=HINT)
            jar, _, verified_target, verified = session.authorize(target, response)
            retried = True
            response = verified if verified_target == target else None
            continue
        if response.status in REDIRECTS and response.location:
            if hops >= MAX_HOPS:
                raise LiteError("HTTP_ERROR", MESSAGES["HTTP_ERROR"], status=response.status)
            following = absolute(response.location, session.origin)
            if following is None:
                raise LiteError("HTTP_ERROR", "Lite 重定向到非本域地址；请改用带结尾斜杠的路径",
                                status=response.status, location_path=urlsplit(response.location).path or "/")
            target, hops, response = following, hops + 1, None
            continue
        if response.status == 403:
            raise LiteError("PERMISSION_DENIED", MESSAGES["PERMISSION_DENIED"], status=response.status)
        if response.status != 200:
            raise LiteError("HTTP_ERROR", MESSAGES["HTTP_ERROR"], status=response.status)
        return response, target, jar


def _get(session, args):
    target = resolve(args.target, args.base, session.origin)
    jar, _ = session.jar()
    if jar is None:
        jar = Jar(session.origin)
    response, target, _ = _fetch(session, target, jar)
    if not args.output:
        sys.stdout.buffer.write(response.body)
        sys.stdout.buffer.flush()
        return 0
    path = Path(args.output).expanduser()
    try:
        path = path.resolve()
        path.write_bytes(response.body)
    except OSError:
        raise LiteError("LOCAL_ERROR", "无法写入输出文件") from None
    return _emit({"ok": True, "code": "OK", "status": response.status, "content_type": response.content_type or "",
                  "bytes": len(response.body), "output": str(path), "path": urlsplit(target).path}, session)
