#!/usr/bin/env python3
"""Codex PostToolUse：格式化本次补丁或重定向写入的文件，并记入本次会话的检查清单。"""

import contextlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(next(path for path in (Path(__file__).resolve().parent, Path(__file__).resolve().parent.parent) if (path / "lib.py").exists())))
from lib import format_edited_files  # noqa: E402


def main():
    payload = json.load(sys.stdin)
    format_edited_files(payload)


if __name__ == "__main__":
    with contextlib.suppress(Exception):
        main()
