#!/usr/bin/env python3
"""Claude Code Stop：检查本次会话编辑的文件，将 lint 问题交回 Claude 修复。"""

import json
import sys
from pathlib import Path

folder = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(folder if (folder / "lib.py").is_file() else folder.parent))
from lib import clear_files, lint_message, lint_problems, recorded_files, remove_files


def main():
    payload = json.load(sys.stdin)
    payload["_hook_client"] = "claude"
    if payload.get("stop_hook_active"):
        clear_files(payload)
        return {}
    files = [path for path in recorded_files(payload) if path.is_file()]
    problems = lint_problems(files)
    if problems is None:
        return {}
    if not problems:
        clear_files(payload)
    if problems:
        return {"decision": "block", "reason": lint_message(problems)}
    return {}


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False))
