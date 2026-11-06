#!/usr/bin/env python3
"""Codex PostToolUse：格式化本次补丁或重定向写入的文件，并记入本次会话的检查清单。"""

import contextlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(next(path for path in (Path(__file__).resolve().parent, Path(__file__).resolve().parent.parent) if (path / "lib.py").exists())))
from lib import edited_paths, format_file, record_paths  # noqa: E402


def main():
    payload = json.load(sys.stdin)
    paths = [path for path in edited_paths(payload) if path.exists()]
    record_paths(payload, paths)
    for path in paths:
        format_file(path)


if __name__ == "__main__":
    with contextlib.suppress(Exception):
        main()
