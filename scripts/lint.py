#!/usr/bin/env python3
"""在业务项目根目录执行提交前和 CI 共用的全量 lint。"""

import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
from lib import golangci_config  # noqa: E402


def run(command, env=None):
    try:
        return subprocess.run(command, env=env).returncode
    except OSError as exc:
        print(f"无法运行 {command[0]}：{exc}", file=sys.stderr)
        return 1


def main():
    root = Path.cwd()
    results = []
    if (root / "go.mod").is_file():
        env = os.environ.copy()
        env.setdefault("GOMAXPROCS", "2")
        results.append(run(["golangci-lint", "run", "-c", golangci_config(root), "./..."], env))

    if (root / "package.json").is_file():
        bin_dir = root / "node_modules" / ".bin"
        results.append(run([bin_dir / "eslint", "."]))
        if (root / "tsconfig.json").is_file():
            for checker in (bin_dir / "vue-tsc", bin_dir / "tsc"):
                if checker.is_file() and os.access(checker, os.X_OK):
                    results.append(run([checker, "--noEmit"]))
                    break
            else:
                print(f"{bin_dir} 下缺少可执行的 vue-tsc 或 tsc", file=sys.stderr)
                results.append(1)

    if not results:
        print("请在包含 go.mod 或 package.json 的项目根目录运行。", file=sys.stderr)
        return 1
    return next((code for code in results if code), 0)


if __name__ == "__main__":
    sys.exit(main())
