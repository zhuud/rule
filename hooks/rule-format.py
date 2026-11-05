#!/usr/bin/env python3
"""afterFileEdit：格式化刚编辑的文件，并记录到本次会话的待检查清单。任何失败都放行。"""

import contextlib
import json
import sys

from rulehook import find_up, golangci_config, record_file, run, tool


def format_file(path):
    if path.suffix == ".go":
        module = find_up(path.parent, "go.mod")
        golangci = tool("golangci-lint")
        if module and golangci:
            run([golangci, "fmt", "-c", str(golangci_config(module)), str(path)], cwd=module)
        elif tool("gofmt"):
            run([tool("gofmt"), "-s", "-w", str(path)])
        return
    if path.suffix in {".js", ".jsx", ".ts", ".tsx", ".vue", ".css", ".scss", ".less"}:
        package = find_up(path.parent, "package.json")
        if not package:
            return
        prettier = package / "node_modules" / ".bin" / "prettier"
        if prettier.exists():
            run([str(prettier), "--write", "--log-level", "silent", str(path)], cwd=package)
        eslint = package / "node_modules" / ".bin" / "eslint"
        if eslint.exists() and path.suffix in {".js", ".jsx", ".ts", ".tsx", ".vue"}:
            run([str(eslint), "--fix", "--no-warn-ignored", str(path)], cwd=package, timeout=25)


def main():
    payload = json.load(sys.stdin)
    path = record_file(payload)
    if path:
        format_file(path)


if __name__ == "__main__":
    with contextlib.suppress(Exception):
        main()
    print("{}")
