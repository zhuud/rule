#!/usr/bin/env python3
"""stop：对本次会话编辑过的文件跑 lint，有违规时把报错作为 followup_message 交回 Agent 修复。任何失败都放行。"""

import json
import sys
from collections import defaultdict

from rulehook import clear_files, find_up, golangci_config, recorded_files, run, tool

MAX_LINES = 60
JS_SUFFIXES = {".js", ".jsx", ".ts", ".tsx", ".vue"}


def lint_go(files):
    golangci = tool("golangci-lint")
    if not golangci:
        return []
    by_module = defaultdict(set)
    for path in files:
        module = find_up(path.parent, "go.mod")
        if module:
            by_module[module].add(path)
    problems = []
    for module, paths in by_module.items():
        packages = sorted({"./" + str(p.parent.relative_to(module)) for p in paths})
        command = [golangci, "run", "-c", str(golangci_config(module)), "--path-mode=abs",
                   "--output.text.print-issued-lines=false", "--show-stats=false"]
        if run(["git", "rev-parse", "--verify", "HEAD"], cwd=module).returncode == 0:
            command.append("--new-from-rev=HEAD")
        result = run(command + packages, cwd=module, timeout=90)
        edited = {str(p) for p in paths}
        for line in result.stdout.splitlines():
            if line.split(":", 1)[0] in edited:
                problems.append(line)
    return problems


def lint_js(files):
    by_package = defaultdict(set)
    for path in files:
        package = find_up(path.parent, "package.json")
        if package:
            by_package[package].add(path)
    problems = []
    for package, paths in by_package.items():
        problems += eslint_problems(package, paths)
        problems += typecheck_problems(package, paths)
    return problems


def eslint_problems(package, paths):
    eslint = package / "node_modules" / ".bin" / "eslint"
    if not eslint.exists():
        return []
    result = run([str(eslint), "--no-warn-ignored", "--format", "json", *map(str, sorted(paths))],
                 cwd=package, timeout=60)
    try:
        reports = json.loads(result.stdout or "[]")
    except json.JSONDecodeError:
        return []
    problems = []
    for report in reports:
        for message in report.get("messages", []):
            if message.get("severity", 0) >= 2:
                problems.append(f"{report['filePath']}:{message.get('line', 0)}:{message.get('column', 0)}: "
                                f"{message.get('message', '')} ({message.get('ruleId')})")
    return problems


def typecheck_problems(package, paths):
    """用项目的 vue-tsc 或 tsc 做全量类型检查，只回报改动文件中的错误。"""
    if not any(p.suffix in {".ts", ".tsx", ".vue"} for p in paths) or not (package / "tsconfig.json").exists():
        return []
    bin_dir = package / "node_modules" / ".bin"
    checker = next((bin_dir / name for name in ("vue-tsc", "tsc") if (bin_dir / name).exists()), None)
    if not checker:
        return []
    uses_references = '"references"' in (package / "tsconfig.json").read_text()
    mode = ["-b"] if uses_references else ["--noEmit"]
    result = run([str(checker), *mode, "--pretty", "false"], cwd=package, timeout=80)
    edited = {str(p.relative_to(package)) for p in paths}
    problems = []
    for line in result.stdout.splitlines():
        file_part = line.split("(", 1)[0]
        if file_part in edited and ": error TS" in line:
            problems.append(str(package / line))
    return problems


def main():
    payload = json.load(sys.stdin)
    if payload.get("status") != "completed":
        return {}
    files = [p for p in recorded_files(payload) if p.exists()]
    problems = lint_go([p for p in files if p.suffix == ".go"])
    problems += lint_js([p for p in files if p.suffix in JS_SUFFIXES])
    if not problems:
        clear_files(payload)
        return {}
    shown = problems[:MAX_LINES]
    if len(problems) > MAX_LINES:
        shown.append(f"……另有 {len(problems) - MAX_LINES} 条")
    return {"followup_message": "lint 在本次改动的文件中发现以下问题，请逐条修复后再结束；"
                                "确属误报时就近加带原因的 nolint / eslint-disable 注释：\n" + "\n".join(shown)}


if __name__ == "__main__":
    try:
        output = main()
    except Exception:
        output = {}
    print(json.dumps(output, ensure_ascii=False))
