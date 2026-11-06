#!/usr/bin/env python3
"""Cursor stop：用共用 lint 检查本次对话改过的文件，有问题则交回模型修复。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(next(path for path in (Path(__file__).resolve().parent, Path(__file__).resolve().parent.parent) if (path / "lib.py").exists())))
from lib import clear_files, lint_message, lint_problems, recorded_files  # noqa: E402


def main():
    payload = json.load(sys.stdin)
    if payload.get("status") != "completed":
        return {}
    files = [path for path in recorded_files(payload) if path.exists()]
    problems = lint_problems(files)
    if not problems:
        clear_files(payload)
        return {}
    return {"followup_message": lint_message(problems)}


if __name__ == "__main__":
    try:
        output = main()
    except Exception:
        output = {}
    print(json.dumps(output, ensure_ascii=False))
