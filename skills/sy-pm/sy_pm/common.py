import re

from sy_sso.bridge import encode as encode
from sy_sso.bridge import state_dir

MAX_OUTPUT = 1 << 20
KEY = re.compile(r"PM-[1-9][0-9]{0,31}")
ID = re.compile(r"[1-9][0-9]{0,31}")
ISSUE_CODE = re.compile(r"SY-[PBT]-[0-9]{1,32}")
BUG_CODE = re.compile(r"SY-Bug-[0-9]{1,32}")


class PMError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details


def private_dir():
    return state_dir("sy-pm")
