#!/usr/bin/env python3
"""校验规则仓库：frontmatter、编号、引用、链接与行数预算。有错误时以非零状态退出。"""

import re
import sys
from collections import defaultdict
from pathlib import Path

from rule_source import rule_patterns, split_frontmatter

ROOT = Path(__file__).resolve().parent.parent
REMOTE = "https://github.com/zhuud/rule/blob/master/"
ALWAYS_MAX_LINES = 120
CORE_TARGET_LINES = 200
RULE_MAX_LINES = 500
SKILL_MAX_LINES = 500

ID_DEF = re.compile(r"^- `([A-Z]+)-(\d+) (?:MUST|SHOULD|MAY)", re.M)
ID_REF = re.compile(r"`([A-Z]+-\d+)`")
LINT_TAG = re.compile(r"^- `([A-Z]+-\d+) [A-Z ]+`〔lint〕", re.M)
LINT_ID = re.compile(r"\b([A-Z]+-\d+)\b")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")

errors = []
warnings = []


def check_description(path, fields):
    description = fields.get("description", "")
    if not description:
        errors.append(f"{path}: 缺少 description")
    elif "](" in description or "http" in description:
        errors.append(f"{path}: description 不放链接")


def check_rule_frontmatter(path, fields):
    always_apply = fields.get("alwaysApply")
    if always_apply not in {"true", "false"}:
        errors.append(f"{path}: alwaysApply 必须是 true 或 false")
    patterns = rule_patterns(fields)
    if any("{" in pattern or "}" in pattern for pattern in patterns):
        errors.append(f"{path}: globs 用逗号分隔，不使用花括号")
    if any(not item for item in patterns):
        errors.append(f"{path}: globs 不得包含空模式")


def strip_code(text):
    return re.sub(r"^```.*?^```", "", text, flags=re.M | re.S)


def link_path(path, target):
    name = target.split("#")[0]
    if name.startswith(REMOTE):
        return ROOT / name[len(REMOTE):]
    if not name or name.startswith(("http://", "https://", "mailto:")):
        return None
    return path.parent / name


def check_links(path, text):
    text = strip_code(text)
    targets = LINK.findall(text)
    if path.name == "SKILL.md":
        targets.extend(re.findall(r"`(bin/[\w.-]+)`", text))
    for target in dict.fromkeys(targets):
        dest = link_path(path, target)
        if dest is None:
            continue
        if path.name == "SKILL.md" and target.startswith("bin/"):
            if not dest.is_file() or not dest.stat().st_mode & 0o111:
                errors.append(f"{path.relative_to(ROOT)}: 命令入口不存在或不可执行 {target}")
        elif not dest.exists():
            reason = "远程链接指向仓库中不存在的文件" if target.startswith(REMOTE) else "相对链接不存在"
            errors.append(f"{path}: {reason} {target}")


def check_index(entry, rules):
    if not entry.exists():
        errors.append(f"{entry.relative_to(ROOT)}: 入口规则不存在")
        return
    text = strip_code(entry.read_text())
    index = re.search(r"^## [^\n]*(?:模块索引|Module index)\s*$.*?(?=^## |\Z)", text, re.M | re.S)
    if index:
        text = index.group()
    for name in sorted(set(re.findall(r"`([a-z0-9-]+)`", text))):
        if (ROOT / "skills" / name / "SKILL.md").is_file():
            errors.append(f"{entry.relative_to(ROOT)}: Skill 不应登记到模块索引 {name}")
    targets = set()
    for target in LINK.findall(text):
        dest = link_path(entry, target)
        if dest is None:
            continue
        path = dest.resolve()
        if ROOT / "skills" in path.parents:
            errors.append(f"{entry.relative_to(ROOT)}: Skill 不应登记到模块索引 {target}")
        elif not target.startswith(REMOTE):
            targets.add(path)
    for path in rules:
        if path != entry and path.resolve() not in targets:
            errors.append(f"{path.relative_to(ROOT)}: 未登记到 {entry.relative_to(ROOT)} 模块索引")


def check_lint_tags(rules):
    tagged = {rule_id for path in rules for rule_id in LINT_TAG.findall(path.read_text())}
    configured = {rule_id for path in ROOT.glob("lint/*") for rule_id in LINT_ID.findall(path.read_text())}
    for rule_id in sorted(tagged - configured):
        errors.append(f"{rule_id}: 标了〔lint〕，但 lint/ 配置注释中没有对应规则")
    for rule_id in sorted(configured - tagged):
        errors.append(f"{rule_id}: lint/ 配置注释引用了它，但规则未标〔lint〕")


def check_english_rules(rules, english):
    originals = {path.name: path for path in rules}
    translations = {path.name: path for path in english}
    for name in sorted(originals.keys() ^ translations.keys()):
        errors.append(f"rules/en/{name}: 中英文规则文件未成对")
    signature = re.compile(r"^- `([A-Z]+-\d+ (?:MUST NOT|MUST|SHOULD NOT|SHOULD|MAY))`(〔lint〕)?", re.M)
    for name in sorted(originals.keys() & translations.keys()):
        original = originals[name].read_text()
        translated = translations[name].read_text()
        source, _ = split_frontmatter(original)
        fields, _ = split_frontmatter(translated)
        if not source or not fields:
            errors.append(f"rules/en/{name}: 无法核对 frontmatter")
            continue
        check_description(translations[name].relative_to(ROOT), fields)
        if fields.get("alwaysApply") != source.get("alwaysApply") or rule_patterns(fields) != rule_patterns(source):
            errors.append(f"rules/en/{name}: 规则加载条件与中文原文不一致")
        if signature.findall(original) != signature.findall(translated):
            errors.append(f"rules/en/{name}: 编号、顺序、约束强度或 lint 标记与中文原文不一致")


def main():
    rules = sorted(ROOT.glob("rules/*.mdc"))
    english = sorted(ROOT.glob("rules/en/*.mdc"))
    skill_dirs = sorted(p for p in ROOT.glob("skills/*") if p.is_dir() and not p.name.startswith("."))
    if not skill_dirs:
        errors.append("skills/: 未找到 Skill 目录")
    skills = []
    for directory in skill_dirs:
        path = directory / "SKILL.md"
        if path.is_file():
            skills.append(path)
        else:
            errors.append(f"{path.relative_to(ROOT)}: 缺少 Skill 入口文件")
    readme = ROOT / "README.md"
    if not readme.exists():
        errors.append("README.md: 项目说明不存在")
    skill_docs = sorted(p for directory in skill_dirs for p in directory.glob("*.md") if p.is_file())
    docs = rules + english + skill_docs + [ROOT / "AGENTS.md", readme]

    for path in rules:
        text = path.read_text()
        lines = len(text.splitlines())
        fields, _ = split_frontmatter(text)
        if fields is None:
            errors.append(f"{path.relative_to(ROOT)}: 缺少 frontmatter")
            continue
        check_description(path.name, fields)
        check_rule_frontmatter(path.name, fields)
        if fields.get("alwaysApply") == "true":
            if lines > ALWAYS_MAX_LINES:
                errors.append(f"{path.name}: 常驻规则 {lines} 行，超过 {ALWAYS_MAX_LINES}")
        elif lines > RULE_MAX_LINES:
            errors.append(f"{path.name}: {lines} 行，超过硬上限 {RULE_MAX_LINES}")
        elif lines > CORE_TARGET_LINES:
            warnings.append(f"{path.name}: {lines} 行，超过 {CORE_TARGET_LINES}，建议拆分或瘦身")

    for path in skills:
        text = path.read_text()
        fields, _ = split_frontmatter(text)
        fields = fields or {}
        name = fields.get("name", "")
        if name != path.parent.name or not re.fullmatch(r"[a-z0-9-]{1,64}", name):
            errors.append(f"{path.relative_to(ROOT)}: name 须与目录名一致，且只含小写字母、数字和连字符")
        check_description(path.relative_to(ROOT), fields)
        if len(fields.get("description", "")) > 1024:
            errors.append(f"{path.relative_to(ROOT)}: description 超过 1024 字符")
        if len(text.splitlines()) > SKILL_MAX_LINES:
            errors.append(f"{path.relative_to(ROOT)}: 超过 {SKILL_MAX_LINES} 行")

    check_index(ROOT / "rules/general.mdc", rules)
    check_index(ROOT / "rules/en/general.mdc", english)
    check_english_rules(rules, english)
    check_lint_tags(rules)

    defined = {}
    for path in rules:
        numbers = defaultdict(list)
        for prefix, number in ID_DEF.findall(path.read_text()):
            rule_id = f"{prefix}-{number}"
            if rule_id in defined:
                errors.append(f"{path.name}: 编号 {rule_id} 与 {defined[rule_id]} 重复")
            defined[rule_id] = path.name
            numbers[prefix].append(number)
        for prefix, seq in numbers.items():
            if path.name == "style-go.mdc":
                expected = [f"{index:02d}" for index in range(1, len(seq) + 1)]
                if seq != expected:
                    errors.append(f"{path.name}: {prefix} 编号须从 01 起连续递增，实际 {seq}")
            elif seq != sorted(seq, key=int):
                errors.append(f"{path.name}: {prefix} 编号未按出现顺序递增 {seq}")

    for path in docs:
        if not path.exists():
            continue
        text = path.read_text()
        for rule_id in sorted(set(ID_REF.findall(text)) - defined.keys()):
            errors.append(f"{path.relative_to(ROOT)}: 引用了未定义的编号 {rule_id}")
        check_links(path, text)

    for message in warnings:
        print(f"WARN  {message}")
    for message in errors:
        print(f"ERROR {message}")
    summary = f"规则 {len(rules)} 个，英文版 {len(english)} 个，Skill {len(skills)} 个，编号 {len(defined)} 条"
    print(f"{summary}；错误 {len(errors)}，警告 {len(warnings)}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
