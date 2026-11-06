#!/usr/bin/env bash
# 安装当前仓库的用户级规则、Skill 和 Hook。
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)

usage() {
  cat >&2 <<'EOF'
用法：
  scripts/install.sh cursor   安装 Cursor 用户级 Rule、Skill、Hook
  scripts/install.sh codex    安装 Codex 用户级 Rule、Skill、Hook
EOF
  exit 1
}

[[ $# -eq 1 ]] || usage
AGENT=$1
[[ "$AGENT" == cursor || "$AGENT" == codex ]] || usage

sync_file() {
  local src=$1 dst=$2
  mkdir -p "$(dirname "$dst")"
  rm -rf "$dst"
  if ln -s "$src" "$dst" 2>/dev/null; then
    echo "链接 $dst -> $src"
  else
    cp "$src" "$dst"
    echo "复制 $dst <- $src"
  fi
}

sync_tree() {
  local src=$1 dst=$2
  mkdir -p "$(dirname "$dst")"
  rm -rf "$dst"
  if ln -s "$src" "$dst" 2>/dev/null; then
    echo "链接 $dst -> $src"
  else
    cp -R "$src" "$dst"
    echo "复制 $dst <- $src"
  fi
}

install_cursor_rules() {
  local dst="$HOME/.cursor/rules" rule
  mkdir -p "$dst"
  for rule in "$ROOT"/rules/*.mdc; do
    sync_file "$rule" "$dst/$(basename "$rule")"
  done
}

install_codex_rule() {
  local file="$HOME/.codex/AGENTS.md"
  mkdir -p "$(dirname "$file")"
  python3 - "$ROOT" "$file" <<'PY'
import re, sys
from pathlib import Path
root, path = Path(sys.argv[1]), Path(sys.argv[2])
remote = "https://github.com/zhuud/rule/blob/master/"
begin, end = "<!-- zhuud/rule:begin -->", "<!-- zhuud/rule:end -->"
entry = root / "rules" / "general.mdc"
body = entry.read_text().split("---\n", 2)[2].strip()
def rewrite(match):
    target = match.group(1)
    fragment = ""
    if "#" in target:
        target, fragment = target.split("#", 1)
    source = (entry.parent / target).resolve()
    try:
        relative = source.relative_to(root)
    except ValueError:
        return match.group(0)
    suffix = f"#{fragment}" if fragment else ""
    return f"]({remote}{relative.as_posix()}{suffix})"
body = re.sub(r"\]\((?!https?:|#)([^)\s]+)\)", rewrite, body)
block = f"{begin}\n<!-- 由 zhuud/rule/scripts/install.sh 生成，修改请改源文件后重新安装 -->\n\n{body}\n{end}"
text = path.read_text() if path.exists() else ""
if begin in text and end in text:
    text = text[:text.index(begin)] + block + text[text.index(end) + len(end):]
else:
    text = (text.rstrip() + "\n\n" if text.strip() else "") + block + "\n"
path.write_text(text)
print(f"更新 {path}")
PY
}

install_skills() {
  local dst="$HOME/.agents/skills" skill name old target
  mkdir -p "$dst"
  for skill in "$ROOT"/skills/*/; do
    skill=${skill%/}
    name=$(basename "$skill")
    sync_tree "$skill" "$dst/$name"
    old="$HOME/.cursor/skills/$name"
    if [ -L "$old" ]; then
      target=$(readlink "$old")
      if [[ "$target" == "$ROOT/skills/$name" ]]; then
        rm "$old"
        echo "清理旧链接 $old"
      fi
    fi
  done
}

install_cursor_hooks() {
  local dst="$HOME/.cursor/hooks"
  mkdir -p "$dst"
  chmod +x "$ROOT/hooks/lib.py" "$ROOT/hooks/cursor/format.py" "$ROOT/hooks/cursor/lint.py"
  sync_file "$ROOT/hooks/lib.py" "$dst/lib.py"
  sync_file "$ROOT/hooks/cursor/format.py" "$dst/cursor-format.py"
  sync_file "$ROOT/hooks/cursor/lint.py" "$dst/cursor-lint.py"
  python3 - "$HOME/.cursor/hooks.json" <<'PY'
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
config = json.loads(path.read_text()) if path.exists() else {}
config.setdefault("version", 1)
hooks = config.setdefault("hooks", {})
ours = ("cursor-format.py", "cursor-lint.py", "rule-format.py", "rule-lint.py")
wanted = {"afterFileEdit": {"command": "./hooks/cursor-format.py", "timeout": 30}, "stop": {"command": "./hooks/cursor-lint.py", "timeout": 180, "loop_limit": 3}}
for event, entry in wanted.items():
    hooks[event] = [e for e in hooks.get(event, []) if not any(n in e.get("command", "") for n in ours)] + [entry]
path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n")
print(f"更新 {path}")
PY
}

install_codex_hooks() {
  local dst="$HOME/.codex/hooks"
  mkdir -p "$dst"
  chmod +x "$ROOT/hooks/lib.py" "$ROOT/hooks/codex/format.py" "$ROOT/hooks/codex/lint.py"
  sync_file "$ROOT/hooks/lib.py" "$dst/lib.py"
  sync_file "$ROOT/hooks/codex/format.py" "$dst/codex-format.py"
  sync_file "$ROOT/hooks/codex/lint.py" "$dst/codex-lint.py"
  python3 - "$dst/codex-format.py" "$dst/codex-lint.py" "$HOME/.codex/hooks.json" <<'PY'
import json, sys
from pathlib import Path
format_cmd, lint_cmd, raw_path = sys.argv[1:]
path = Path(raw_path)
config = json.loads(path.read_text()) if path.exists() else {}
hooks = config.setdefault("hooks", {})
ours = ("codex-format.py", "codex-lint.py")
def drop(groups):
    kept = []
    for group in groups:
        entries = [e for e in group.get("hooks", []) if not any(n in e.get("command", "") for n in ours)]
        if entries:
            group = dict(group); group["hooks"] = entries; kept.append(group)
    return kept
hooks["PostToolUse"] = drop(hooks.get("PostToolUse", [])) + [{"matcher": "apply_patch|Edit|Write|Bash", "hooks": [{"type": "command", "command": format_cmd, "timeout": 30, "statusMessage": "格式化刚修改的文件"}]}]
hooks["Stop"] = drop(hooks.get("Stop", [])) + [{"hooks": [{"type": "command", "command": lint_cmd, "timeout": 180, "statusMessage": "检查本次修改"}]}]
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n")
print(f"更新 {path}")
PY
}

if [[ "$AGENT" == cursor ]]; then
  install_cursor_rules; install_skills; install_cursor_hooks
else
  install_codex_rule; install_skills; install_codex_hooks
fi
