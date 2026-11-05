#!/usr/bin/env bash
# 安装规则、Skill、hook 与 AGENTS.md 受管区块。用法见仓库根目录 AGENTS.md。
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
STAMP=$(date +%Y%m%d%H%M%S)

usage() {
  cat <<EOF
用法：
  $0 rules <项目目录>          规则软链到 <项目目录>/.cursor/rules/，同名普通文件备份为 *.bak.<时间>
  $0 skills [Skill 目录]       Skill 软链到 Skill 目录（默认 ~/.agents/skills）
  $0 hooks                     hook 软链到 ~/.cursor/hooks/ 并合并 ~/.cursor/hooks.json
  $0 agents <AGENTS.md 路径>   写入或更新入口规则的受管区块，区块外内容保留
EOF
  exit 1
}

# link 把 $1 软链到 $2；目标是普通文件时先备份，是其他软链时直接替换。
link() {
  local src=$1 dst=$2
  if [ -L "$dst" ]; then
    rm "$dst"
  elif [ -e "$dst" ]; then
    mv "$dst" "$dst.bak.$STAMP"
    echo "备份 $dst -> $dst.bak.$STAMP"
  fi
  ln -s "$src" "$dst"
  echo "链接 $dst -> $src"
}

# prune 删除目录 $1 下指向本仓库、但源文件已不存在的软链。
prune() {
  local entry target
  for entry in "$1"/*; do
    [ -L "$entry" ] || continue
    target=$(readlink "$entry")
    if [[ "$target" == "$ROOT"/* && ! -e "$target" ]]; then
      rm "$entry"
      echo "清理失效链接 $entry"
    fi
  done
}

install_rules() {
  local dir="${1:?缺少项目目录}/.cursor/rules" rule
  mkdir -p "$dir"
  for rule in "$ROOT"/rules/*.mdc; do
    link "$rule" "$dir/$(basename "$rule")"
  done
  prune "$dir"
}

install_skills() {
  local dir="${1:-$HOME/.agents/skills}" skill dst
  mkdir -p "$dir"
  for skill in "$ROOT"/skills/*/; do
    skill=${skill%/}
    dst="$dir/$(basename "$skill")"
    if [ -e "$dst" ] && [ ! -L "$dst" ]; then
      echo "跳过 $dst：已存在同名的非链接 Skill，请手动处理" >&2
      continue
    fi
    [ -L "$dst" ] && rm "$dst"
    ln -s "$skill" "$dst"
    echo "链接 $dst -> $skill"
  done
  prune "$dir"
}

install_hooks() {
  local dir="$HOME/.cursor/hooks" hook
  mkdir -p "$dir"
  chmod +x "$ROOT"/hooks/rule-*.py
  for hook in "$ROOT"/hooks/rule-*.py; do
    link "$hook" "$dir/$(basename "$hook")"
  done
  python3 - "$HOME/.cursor/hooks.json" <<'EOF'
import json, sys
from pathlib import Path

path = Path(sys.argv[1])
config = json.loads(path.read_text()) if path.exists() else {}
config.setdefault("version", 1)
hooks = config.setdefault("hooks", {})
wanted = {
    "afterFileEdit": {"command": "./hooks/rule-format.py", "timeout": 30},
    "stop": {"command": "./hooks/rule-lint.py", "timeout": 180, "loop_limit": 3},
}
for event, entry in wanted.items():
    entries = [e for e in hooks.get(event, []) if "rule-" not in e.get("command", "")]
    hooks[event] = entries + [entry]
path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n")
print(f"更新 {path}")
EOF
}

install_agents() {
  local file=${1:?缺少 AGENTS.md 路径}
  mkdir -p "$(dirname "$file")"
  python3 - "$ROOT" "$file" <<'EOF'
import os, re, sys
from pathlib import Path

root, path = Path(sys.argv[1]), Path(sys.argv[2])
begin, end = "<!-- zhuud/rule:begin -->", "<!-- zhuud/rule:end -->"
entry = root / "rules" / "general.mdc"
body = entry.read_text().split("---\n", 2)[2].strip()
body = re.sub(r"\]\((?!https?:|#)([^)\s]+)\)", lambda m: f"]({os.path.normpath(entry.parent / m.group(1))})", body)
block = f"{begin}\n<!-- 由 {root}/scripts/install.sh 生成，修改请改源文件后重新安装 -->\n\n{body}\n{end}"
text = path.read_text() if path.exists() else ""
if begin in text and end in text:
    text = text[:text.index(begin)] + block + text[text.index(end) + len(end):]
else:
    text = (text.rstrip() + "\n\n" if text.strip() else "") + block + "\n"
path.write_text(text)
print(f"更新 {path}")
EOF
}

case "${1:-}" in
  rules) install_rules "${2:-}" ;;
  skills) install_skills "${2:-}" ;;
  hooks) install_hooks ;;
  agents) install_agents "${2:-}" ;;
  *) usage ;;
esac
