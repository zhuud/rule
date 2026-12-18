#!/usr/bin/env python3
"""Codex Stop：用共用 lint 检查本次会话改过的文件，有问题则让 Codex 再修一轮。"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(next(path for path in (Path(__file__).resolve().parent, Path(__file__).resolve().parent.parent) if (path / "lib.py").exists())))
from lib import LOOP_LIMIT, clear_files, lint_message, lint_problems, loop_count, recorded_files, remove_files, set_loop_count  # noqa: E402


def main():
    payload = json.load(sys.stdin)
    if loop_count(payload) >= LOOP_LIMIT:
        clear_files(payload)
        return {}
    files = [path for path in recorded_files(payload) if path.exists()]
    problems = lint_problems(files)
    if problems is None:
        return {}
    if not problems:
        clear_files(payload)
        return {}
    set_loop_count(payload, loop_count(payload) + 1)
    return {"decision": "block", "reason": lint_message(problems)}


if __name__ == "__main__":
    try:
        output = main()
    except Exception:
        output = {}
    print(json.dumps(output, ensure_ascii=False))
