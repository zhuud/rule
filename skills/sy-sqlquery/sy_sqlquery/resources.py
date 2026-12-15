"""Resource-name and environment rules: the 「测试」 instance is selected exactly, never as a fallback."""
import re

from .common import SQError, TEST_INSTANCE

NAME = re.compile(r"[^\x00\r\n]{1,256}")


def resource_name(value, label):
    if not isinstance(value, str) or not NAME.fullmatch(value) or value != value.strip():
        raise SQError("INVALID_INPUT", label + "必须是非空、无首尾空白的精确名称")
    return value


def select_instances(instances, *, test_environment):
    """Filter by environment first: only exact 「测试」 for a test task, never it otherwise."""
    return [row for row in instances if (row["name"] == TEST_INSTANCE) == bool(test_environment)]


def visible_mysql_instance(instances, name):
    for row in instances:
        if row["name"] == name and row["db_type"] == "mysql":
            return row
    raise SQError("INSTANCE_NOT_FOUND", "指定实例不在当前会话可见的 MySQL 实例中；列出可见实例，不自动模糊匹配或回退")
