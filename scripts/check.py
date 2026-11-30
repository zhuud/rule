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


def check_links(path, text):
    for target in LINK.findall(strip_code(text)):
        if target.startswith(REMOTE):
            if not (ROOT / target[len(REMOTE):].split("#")[0]).exists():
                errors.append(f"{path}: 远程链接指向仓库中不存在的文件 {target}")
        elif target.startswith(("http://", "https://", "#", "mailto:")):
            continue
        elif not (path.parent / target.split("#")[0]).exists():
            errors.append(f"{path}: 相对链接不存在 {target}")


def check_index(entry, rules, skills):
    if not entry.exists():
        errors.append(f"{entry.relative_to(ROOT)}: 入口规则不存在")
        return
    targets = {(entry.parent / t).resolve() for t in LINK.findall(entry.read_text())}
    for path in rules + skills:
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
    skills = sorted(ROOT.glob("skills/*/SKILL.md"))
    readme = ROOT / "README.md"
    if not readme.exists():
        errors.append("README.md: 项目说明不存在")
    docs = rules + english + sorted(ROOT.glob("skills/*/*.md")) + [ROOT / "AGENTS.md", readme]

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

    check_index(ROOT / "rules/general.mdc", rules, skills)
    check_index(ROOT / "rules/en/general.mdc", english, skills)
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
