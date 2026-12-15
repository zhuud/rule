import json
import sys

from . import auth
from .bridge import EXIT_CODES
from .common import Failure, MESSAGES


USAGE = "用法：sy-sso login|status --system pm|sqlquery|wharf"


def parse(argv):
    if len(argv) != 3 or argv[0] not in ("login", "status") or argv[1] != "--system":
        raise Failure("INVALID_INPUT")
    if argv[2] not in auth.SYSTEMS:
        raise Failure("INVALID_INPUT")
    return argv[0], argv[2]


def fail(code, system=None):
    payload = {"ok": False, "code": code, "message": MESSAGES.get(code, MESSAGES["REQUEST_ERROR"])}
    if system in auth.SYSTEMS:
        payload["system"] = system
    print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
    return EXIT_CODES.get(code, 1)


def main(argv):
    if argv in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    try:
        action, system = parse(argv)
    except Failure as exc:
        return fail(exc.code, argv[2] if len(argv) == 3 and argv[2] in auth.SYSTEMS else None)
    try:
        result = getattr(auth, action)(system)
    except (Failure, KeyboardInterrupt, OSError) as exc:
        code = exc.code if isinstance(exc, Failure) else "CANCELED" if isinstance(exc, KeyboardInterrupt) else "LOCAL_ERROR"
        return fail(code, system)
    print(json.dumps(result, ensure_ascii=False))
    return 0
