#!/usr/bin/env python3
"""Cursor afterFileEdit：格式化刚编辑的文件。"""

import contextlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(next(path for path in (Path(__file__).resolve().parent, Path(__file__).resolve().parent.parent) if (path / "lib.py").exists())))
from lib import format_file, resolve_path  # noqa: E402


def main():
    payload = json.load(sys.stdin)
    raw = payload.get("file_path") or payload.get("path")
    if raw:
        path = resolve_path(raw, payload)
        if path.is_file():
            format_file(path)


if __name__ == "__main__":
    with contextlib.suppress(Exception):
        main()
    print("{}")
