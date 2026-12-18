#!/usr/bin/env python3
"""DeepSeek Harness Stop：用共用 lint 检查本次会话改过的文件，有问题则让 DSH 再修一轮。"""

import json
import sys
from pathlib import Path

folder = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(folder if (folder / "lib.py").is_file() else folder.parent))
from lib import LOOP_LIMIT, clear_files, lint_message, lint_problems, loop_count, recorded_files, remove_files, set_loop_count


def main():
    payload = json.load(sys.stdin)
    payload["_hook_client"] = "deepseek"
    # 桥接插件的 Stop 载荷里 stop_hook_active 恒为 false，只能靠计数限制返工轮数。
    if loop_count(payload) >= LOOP_LIMIT:
        clear_files(payload)
        return {}
    files = [path for path in recorded_files(payload) if path.is_file()]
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
