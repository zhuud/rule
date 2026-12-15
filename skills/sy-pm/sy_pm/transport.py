"""PM application session supplied by sy-sso; this module only maps the PM wire contract."""
import json
import re

from sy_sso.bridge import FailureMapper, load_sso
from sy_sso.common import Failure

from .common import PMError, private_dir

READ = frozenset(("/api/issue/const", "/api/issue/get-user", "/api/statistics/get-user-gannt",
                  "/api/issue/get-list", "/api/issue/get-detail", "/api/issue/get-fields",
                  "/api/issue/get-system-view-detail",
                  "/api/scheduling/temp-detail", "/api/issue/get-exact-user", "/api/common/get-bug-info"))
WRITE = frozenset(("/api/issue/update-status", "/api/issue/create-issue"))
MESSAGES = {"AUTH_REQUIRED": "PM 需要本人登录；运行 sy-sso login --system pm", "AUTH_TIMEOUT": "本次网关授权未在有效期内完成",
            "CANCELED": "操作已取消", "LOCAL_ERROR": "sy-sso 本地会话不可用", "SESSION_CONFLICT": "登录态被其他进程同时修改",
            "REQUEST_ERROR": "安全网关或 PM 请求失败", "IDENTITY_MISMATCH": "当前身份与预期不一致",
            "CONFIG_ERROR": "无法确定 PM 应用源；生产环境使用固定源，回环测试用 SY_PM_ORIGIN",
            "DEPENDENCY_MISSING": "需要带登录接口的 sy-sso Skill：放在同级目录，或用 SY_SSO_HOME 指定"}
mapped = FailureMapper(PMError, MESSAGES)


def status():
    return mapped(mapped(load_sso).auth.status, "pm")


def decode(body, *, empty_transition=False):
    """Decode one PM JSON envelope from a 200 response body."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError):
        raise PMError("INVALID_RESPONSE", "PM 响应不是有效 JSON") from None
    if not isinstance(data, dict) or type(data.get("code")) is not int:
        raise PMError("INVALID_RESPONSE", "PM 响应缺少业务状态")
    # -999 是 PM 登录中间件的失效码（pm-server AuthIssueToken.php:49-65）；401/403 与参考实现一致。
    if data["code"] in (-999, 401, 403):
        raise PMError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"])
    if data["code"] != 0:
        raise PMError("PM_REJECTED", "PM 明确拒绝本次操作", pm_code=data["code"])
    if data.get("data") is None:
        if empty_transition:
            return None
        raise PMError("INVALID_RESPONSE", "PM 成功响应缺少 data；不能当成空结果")
    return data["data"]


class Session:
    def __init__(self, interactive=False):
        self.origin = None
        self.interactive = interactive
        self._bound_writer = None
        self._sso = None
        self.auth = None
        self._secrets = ()

    def __enter__(self):
        try:
            mapped(private_dir)
            self._sso = mapped(load_sso)
            if self.interactive:
                mapped(self._sso.auth.login, "pm")
            self.auth = mapped(self._sso.auth.app_session, "pm")
            self.origin = self.auth.origin
        except (PMError, KeyboardInterrupt, SystemExit):
            raise
        except Failure as exc:
            raise PMError(exc.code, MESSAGES.get(exc.code, "PM 请求未完成")) from None
        except Exception:
            raise PMError("LOCAL_ERROR", "无法建立 PM 会话；检查 sy-sso 与本地目录") from None
        return self

    def __exit__(self, *args):
        self._secrets = self.cookie_values()
        self.auth = None

    @property
    def user(self):
        return self.auth.user if self.auth is not None else None

    def cookie_values(self):
        return self.auth.cookie_values() if self.auth is not None else self._secrets

    def status(self):
        return mapped(self._sso.auth.status, "pm")

    def _request(self, call, path, *args):
        raw = mapped(call, path, *args)
        try:
            return decode(raw, empty_transition=path == "/api/issue/update-status")
        except PMError as exc:
            if exc.code == "INVALID_RESPONSE" and len(raw or b"") > 8 << 20:
                raise PMError("INVALID_RESPONSE", "PM 响应超过大小上限") from None
            raise

    def post(self, path, body):
        if path not in READ or not isinstance(body, dict):
            raise PMError("INVALID_INPUT", "不支持的 PM 只读请求")
        return self._request(self.auth.post_json, path, body)

    def form(self, path, fields, files=()):
        if path not in WRITE:
            raise PMError("INVALID_INPUT", "不支持的 PM 表单操作")
        self._check_writer()
        return self._request(self.auth.post_multipart, path, fields, list(files))

    def schedule_create(self, fields):
        if set(fields) != {"issue_id", "scheme_id", "sub_task_id", "describe",
                           "user_name", "start_time", "end_time", "workload"}:
            raise PMError("INVALID_INPUT", "只允许追加需求主排期，不传已有记录 ID")
        self._check_writer()
        return self._request(self.auth.post_json, "/api/scheduling/save", fields)

    def schedule_update(self, fields):
        # saveScheduling 带 id 时原地更新；不传 scheme_id/sub_task_id/status，避免恢复已删里程碑或触发流转
        # （pm-server EloquentSchedulingRepository.php saveScheduling）。
        changes = set(fields) - {"id", "issue_id"}
        if not {"id", "issue_id"} <= set(fields) or not changes or not changes <= {"describe", "user_name", "start_time", "end_time", "workload"}:
            raise PMError("INVALID_INPUT", "只允许按 id 修改一条排期的描述、负责人、起止日与工时")
        self._check_writer()
        return self._request(self.auth.post_json, "/api/scheduling/save", fields)

    def schedule_delete(self, fields):
        # 不传 is_last：它会连同删除该里程碑（pm-server EloquentSchedulingRepository.php del）。
        if set(fields) != {"issue_id", "scheme_id", "id"}:
            raise PMError("INVALID_INPUT", "只允许按 id 删除一条排期")
        self._check_writer()
        return self._request(self.auth.post_json, "/api/scheduling/del", fields)

    def _check_writer(self):
        if self._bound_writer is None or self.me() != self._bound_writer:
            raise PMError("IDENTITY_MISMATCH", "写入前校验的 PM 身份已变化；本步未发送")
        mapped(self.auth.identity_guard, self._bound_writer)

    def bind_writer(self, account):
        if self._bound_writer is not None and self._bound_writer != account:
            raise PMError("IDENTITY_MISMATCH", "拒绝重新绑定 PM 写入身份")
        self._bound_writer = account

    def me(self):
        info = self.post("/api/issue/const", {"project": "PM"})
        who = info.get("current_user") if isinstance(info, dict) else None
        account = who.get("nick_name") if isinstance(who, dict) else None
        if not isinstance(account, str) or not re.fullmatch(r"[^,\s]{1,128}", account):
            raise PMError("INVALID_RESPONSE", "不能从 PM 当前会话确认本人业务账号")
        return account
