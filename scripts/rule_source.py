"""读取仓库中规则和 Skill 使用的单行 frontmatter 字段。"""


def split_frontmatter(text):
    if not text.startswith("---\n"):
        return None, text
    header, separator, body = text[4:].partition("\n---\n")
    if not separator:
        return None, text
    fields = {}
    for line in header.splitlines():
        key, separator, value = line.partition(":")
        if separator:
            fields[key.strip()] = value.strip()
    return fields, body


def rule_patterns(fields):
    value = fields.get("globs", "")
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return [item.strip() for item in value.split(",")] if value else []
