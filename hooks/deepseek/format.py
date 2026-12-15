#!/usr/bin/env python3
"""DeepSeek Harness PostToolUse：记录并格式化刚编辑的文件。"""

import json
import sys
from pathlib import Path

folder = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(folder if (folder / "lib.py").is_file() else folder.parent))
from lib import format_edited_files


def main():
    payload = json.load(sys.stdin)
    payload["_hook_client"] = "deepseek"
    format_edited_files(payload)


if __name__ == "__main__":
    main()
    print("{}")
