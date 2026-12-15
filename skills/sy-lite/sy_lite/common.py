"""sy-lite 的错误类型、中文提示与私有状态目录。"""

from sy_sso.bridge import state_dir

MAX_OUTPUT = 1 << 20

MESSAGES = {
    "AUTH_REQUIRED": "没有可用的 Lite 登录态；请本人运行 sy-sso login --system pm 后重试",
    "AUTH_TIMEOUT": "本次授权未在有效期内完成",
    "CANCELED": "操作已取消",
    "INVALID_INPUT": "参数不正确",
    "CONFIG_ERROR": "Lite 应用源无效；生产环境使用固定源，回环测试用 SY_LITE_ORIGIN",
    "DEPENDENCY_MISSING": "需要带登录接口的 sy-sso Skill：放在同级目录，或用 SY_SSO_HOME 指定",
    "LOCAL_ERROR": "本地会话目录、权限或存储不可用",
    "SESSION_CONFLICT": "登录态被其他进程同时修改",
    "REQUEST_ERROR": "安全网关或 Lite 请求失败",
    "PERMISSION_DENIED": "Lite 拒绝了本次请求",
    "IDENTITY_MISMATCH": "当前身份与预期不一致",
    "HTTP_ERROR": "Lite 返回非 200 响应",
}


class LiteError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details


def private_dir():
    return state_dir("sy-lite")
