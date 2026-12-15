import hashlib
import http.client
import json
import re

MAX_OUTPUT = 1 << 20
MAX_BODY = 4 << 20
# EXIT_CODES / state_dir / encode 由 sy_sso.bridge 唯一提供；load_sso() 成功后绑定。
_bridge = None


def bind(module):
    global _bridge
    _bridge = module


def bridge():
    """The bound sy_sso.bridge module; DEPENDENCY_MISSING until load_sso() has run."""
    if _bridge is None:
        raise WharfError("DEPENDENCY_MISSING", "尚未加载 sy-sso 共享模块")
    return _bridge


def _shared(name, fallback, message):
    def call(*args, **kwargs):
        return guard(getattr(bridge(), name), fallback, message)(*args, **kwargs)
    return call


state_dir = _shared("state_dir", "LOCAL_ERROR", "sy-wharf 状态目录不可用")
encode = _shared("encode", "LOCAL_ERROR", "结果无法编码")


def exit_code(code):
    if _bridge is None:
        return {"INVALID_INPUT": 2, "DEPENDENCY_MISSING": 2, "CANCELED": 130}.get(code, 1)
    return _bridge.EXIT_CODES.get(code, 1)


def guard(call, fallback="LOCAL_ERROR", message="操作未完成"):
    """The shared FailureMapper translates sy_sso Failure into WharfError; the original message never passes through."""
    def run(*args, **kwargs):
        try:
            return bridge().FailureMapper(WharfError, dict(MESSAGES, **{fallback: message}))(call, *args, **kwargs)
        except WharfError as exc:
            if exc.code == "REJECTED":
                raise WharfError("WHARF_REJECTED", "Wharf 明确拒绝本次操作") from None
            raise
        except (OSError, ValueError, http.client.HTTPException):
            raise WharfError(fallback, message) from None
    return run


ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
KEY = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
PLAN = re.compile(r"[a-f0-9]{64}")
# rejected 只表示服务端对已发出请求的明确拒绝；计划不可用或本步未发送均为 not_submitted。
STOP_CODES = ("AUTH_REQUIRED", "IDENTITY_MISMATCH", "INVALID_RESPONSE", "WHARF_REJECTED", "PERMISSION_DENIED", "CONFIG_ERROR", "DEPENDENCY_MISSING",
              "REQUEST_FAILED", "NOT_FOUND", "AMBIGUOUS", "LIMIT_EXCEEDED")
MESSAGES = {"AUTH_REQUIRED": "Wharf 需要本人登录；运行 sy-sso login --system wharf",
            "PERMISSION_DENIED": "Wharf 拒绝当前账号访问",
            "AUTH_TIMEOUT": "本次登录授权未在有效期内完成", "CANCELED": "操作已取消",
            "LOCAL_ERROR": "sy-sso 本地会话不可用", "SESSION_CONFLICT": "登录态被其他进程同时修改",
            "REQUEST_ERROR": "Wharf 请求失败；不自动重试", "IDENTITY_MISMATCH": "当前身份与预期不一致"}


class WharfError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details


def fail(code, message, result, **overrides):
    """Attach a write operation's progress to an error; overrides win over the result's own fields."""
    details = {k: v for k, v in result.items() if k not in ("ok", "code")}
    details.update(overrides)
    return WharfError(code, message, **details)


def snapshot_id(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def app_query(app):
    return {"business": app["business"], "app": app["app"]}


def source_flags(cmd, *, branch=False, required=False):
    cmd.add_argument("--repo", help="本地仓库目录（默认当前目录）")
    cmd.add_argument("--git-url", help="Git remote 地址；按完整主机与仓库路径匹配")
    cmd.add_argument("--remote", default="origin", help="本地 remote 名称，只配合 --repo")
    cmd.add_argument("--business", help="精确 Wharf 业务标识，与 --app 同时使用")
    cmd.add_argument("--app", help="精确 Wharf 应用标识，与 --business 同时使用")
    if branch:
        cmd.add_argument("--branch", required=required, help="精确分支名")


def write_flags(cmd):
    cmd.add_argument("--execute", action="store_true", help="实际提交（默认只预览）")
    cmd.add_argument("--plan", help="预览返回的 plan_id，与 --execute 配对")
    cmd.add_argument("--idempotency-key", help="同一意图使用同一个操作键，与 --execute 配对")


def check_write_args(args):
    execute, plan, key = args.execute, args.plan, args.idempotency_key
    if not execute and (plan is not None or key is not None):
        raise WharfError("INVALID_INPUT", "--plan 与 --idempotency-key 只与 --execute 同时提供")
    if execute and (not isinstance(key, str) or not KEY.fullmatch(key)):
        raise WharfError("INVALID_INPUT", "--execute 须传入有效的 --idempotency-key")
    if plan is not None and not PLAN.fullmatch(plan or ""):
        raise WharfError("INVALID_INPUT", "执行须携带新鲜预览返回的精确 --plan")
    return plan


def unavailable(code, message, result):
    return fail(code, message, result, outcome="not_submitted")


def overall(steps):
    counts = {}
    for step in steps:
        if step["outcome"] != "skipped":
            counts[step["outcome"]] = counts.get(step["outcome"], 0) + 1
    if counts.get("succeeded"):
        return "succeeded" if sum(counts.get(k, 0) for k in ("not_submitted", "unknown", "rejected", "failed")) == 0 else "partial"
    for outcome in ("unknown", "failed", "rejected"):
        if counts.get(outcome):
            return outcome
    return "not_submitted"


def preflight(exc, result, code):
    if isinstance(exc, WharfError) and exc.code in STOP_CODES:
        raise fail(code, "准备阶段读取或校验失败；未提交，先恢复只读访问", result,
                   outcome=overall(result["steps"]) if result["steps"] else "not_submitted") from None
    if isinstance(exc, (WharfError, KeyboardInterrupt)):
        raise exc
    raise fail(code, "准备阶段读取或校验失败；未提交", result,
               outcome=overall(result["steps"]) if result["steps"] else "not_submitted") from None


def after_send(exc, result, step, prefix, uncertain):
    if isinstance(exc, WharfError) and (exc.details.get("before_send") or exc.code == "IDENTITY_MISMATCH"):
        step["outcome"] = "not_submitted"
        return fail(exc.code, str(exc), result, outcome=overall(result["steps"]))
    if isinstance(exc, WharfError) and exc.code in ("WHARF_REJECTED", "PERMISSION_DENIED", "AUTH_REQUIRED"):
        step["outcome"] = "rejected"
        return fail(prefix + "_REJECTED", "Wharf 明确拒绝当前请求；先前步骤可能已成功", result, outcome=overall(result["steps"]))
    step["outcome"] = "unknown"
    return fail(prefix + "_UNCERTAIN", uncertain, result, outcome=overall(result["steps"]))


def positive_id(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise WharfError("INVALID_INPUT", name + "必须是正整数 ID")
    return value


def utf16_length(text):
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in text)


def text(value, name, low, high):
    if (not isinstance(value, str) or "\x00" in value or not value.strip()
            or not low <= utf16_length(value) <= high):
        raise WharfError("INVALID_INPUT", "%s须为 %d..%d 个 UTF-16 单元的非空文本" % (name, low, high))
    return value
