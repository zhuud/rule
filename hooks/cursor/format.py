#!/usr/bin/env python3
"""Cursor afterFileEdit：格式化刚编辑的文件，并记入本次对话的检查清单。"""

import contextlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(next(path for path in (Path(__file__).resolve().parent, Path(__file__).resolve().parent.parent) if (path / "lib.py").exists())))
from lib import format_file, record_file  # noqa: E402


def main():
    payload = json.load(sys.stdin)
    path = record_file(payload)
    if path:
        format_file(path)


if __name__ == "__main__":
    with contextlib.suppress(Exception):
        main()
    print("{}")
