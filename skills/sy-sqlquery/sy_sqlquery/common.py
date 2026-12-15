MAX_OUTPUT = 1 << 20
MESSAGES = {"AUTH_REQUIRED": "SQLQuery 需要本人登录；运行 sy-sso login --system sqlquery",
            "AUTH_TIMEOUT": "本次网关授权未在有效期内完成", "CANCELED": "操作已取消",
            "REQUEST_ERROR": "安全网关或 SQLQuery 请求失败", "SESSION_CONFLICT": "登录态被其他进程同时修改",
            "IDENTITY_MISMATCH": "当前身份与预期不一致", "LOCAL_ERROR": "sy-sso 本地会话不可用",
            "DEPENDENCY_MISSING": "需要带登录接口的 sy-sso Skill 与 sqlglot；见 reference.md"}
TEST_INSTANCE = "测试"


class SQError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details
