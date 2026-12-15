"""仅编辑 DeepSeek Harness desktop 补丁中 insert 的直属插件，保留其他配置原文。"""

import json
import re

DEEPSEEK_MCP_ROW = "@deepseek-ai/dsh-mcp-manager/server"
DEEPSEEK_HOOK_BRIDGE = "@deepseek-ai/dsh-hooks-claude-code"
HOOK_ID = "zhuud-rule-hooks"


def bridge_notice(profile):
    modules = profile / "node_modules"
    bridge = modules / DEEPSEEK_HOOK_BRIDGE
    manifest = bridge / "package.json"
    if not manifest.is_file():
        return f"未检测到 {DEEPSEEK_HOOK_BRIDGE}"
    protocol = "@deepseek-ai/dsh-hook-protocol"
    try:
        info = json.loads(manifest.read_text())
        expected = info.get("peerDependencies", {}).get(protocol)
        if not expected:
            return None
        for root in (bridge / "node_modules", modules):
            dependency = root / protocol / "package.json"
            if dependency.is_file():
                version = json.loads(dependency.read_text()).get("version")
                if re.fullmatch(r"\d+\.\d+\.\d+(?:-[\w.-]+)?", expected) and version != expected:
                    return f"{protocol} 与桥接所需版本 {expected} 不一致"
                return None
    except (OSError, ValueError, TypeError, AttributeError):
        return "无法读取桥接插件的依赖清单"
    return f"desktop profile 未检测到桥接依赖 {protocol}@{expected}"


def yaml_text(value):
    """JSON 字符串同时是合法的 YAML 双引号标量。"""
    return json.dumps(value, ensure_ascii=False).replace("\u0085", "\\u0085").replace(
        "\u2028", "\\u2028").replace("\u2029", "\\u2029")


PLAIN_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
PLAIN_VALUE = re.compile(r"-?[A-Za-z_][A-Za-z0-9_.-]*")
YAML_RESERVED = {"y", "n", "yes", "no", "true", "false", "on", "off", "null"}


def yaml_key(key):
    """普通标识符沿用 DSH 自己的写法不加引号，其余键加引号，避免被解析成别的类型。"""
    return key if PLAIN_KEY.fullmatch(key) and key.lower() not in YAML_RESERVED else yaml_text(key)


def yaml_scalar(value):
    """不含空格、冒号和注释符的值同样不加引号，其余值加引号，避免被解析成别的类型。"""
    return value if PLAIN_VALUE.fullmatch(value) and value.lower() not in YAML_RESERVED else yaml_text(value)


def yaml_field(indent, key, value):
    return f"{' ' * indent}{yaml_key(key)}: {yaml_scalar(value)}"


def yaml_block(indent, key, values):
    """字符串列表或映射；空集合写成一行空值。"""
    empty = "{}" if isinstance(values, dict) else "[]"
    if not values:
        return [f"{' ' * indent}{yaml_key(key)}: {empty}"]
    lines = [f"{' ' * indent}{yaml_key(key)}:"]
    if isinstance(values, dict):
        return lines + [yaml_field(indent + 2, name, value) for name, value in values.items()]
    return lines + [f"{' ' * indent}  - {yaml_scalar(value)}" for value in values]


def deepseek_mcp_row(name, native, disabled, indent):
    pad = " " * indent
    lines = [f"{pad}- id: mcp-server-{name}",
             f"{pad}  name: {yaml_text(DEEPSEEK_MCP_ROW)}",
             f"{pad}  config:",
             yaml_field(indent + 4, "serverName", name),
             f"{pad}    transport: {native['transport']}"]
    if native["transport"] == "stdio":
        lines.append(yaml_field(indent + 4, "command", native["command"]))
        lines += yaml_block(indent + 4, "args", native.get("args", []))
        lines += yaml_block(indent + 4, "env", native.get("env", {}))
    else:
        lines.append(yaml_field(indent + 4, "url", native["url"]))
        lines += yaml_block(indent + 4, "headers", native.get("headers", {}))
    if "toolCallTimeoutMs" in native:
        lines.append(f"{pad}    toolCallTimeoutMs: {native['toolCallTimeoutMs']}")
    if disabled:
        lines.append(f"{pad}  disabled: true")
    return lines


def deepseek_hook_row(config_path, indent):
    pad = " " * indent
    return [f"{pad}- id: {HOOK_ID}",
            f"{pad}  name: {yaml_text(DEEPSEEK_HOOK_BRIDGE)}",
            f"{pad}  config:",
            yaml_field(indent + 4, "configPath", str(config_path))]


def entries(lines, start, end, indent):
    """按同层列表项分段。注释和空行留在原处，不归上一项所有。"""
    indices = [i for i in range(start, end) if lines[i].startswith(" " * indent + "- ")]
    for first, stop in zip(indices, indices[1:] + [end]):
        while stop > first + 1 and (not lines[stop - 1].strip() or lines[stop - 1].lstrip().startswith("#")):
            stop -= 1
        yield first, stop


def fields(lines, start, end, indent):
    result = {}
    for i in range(start, end):
        line = lines[i]
        if i == start and line.startswith(" " * (indent - 2) + "- "):
            line = line.replace("- ", "  ", 1)
        if not line.strip() or line.lstrip().startswith(("#", "- ")) or len(line) - len(line.lstrip()) != indent:
            continue
        key, sep, raw = line.strip().partition(":")
        if not sep or key in result or not re.fullmatch(r"[\w-]+", key):
            raise ValueError("无法识别或重复的插件字段")
        result[key] = (i, raw.strip())
    return result


def scalar(field):
    if not field:
        return None
    value = re.split(r"\s+#", field[1], maxsplit=1)[0].strip()
    return value.strip("\"'")


def profile_rows(lines):
    for start, end in entries(lines, 0, len(lines), 0):
        patch = fields(lines, start, end, 2)
        if "insert" not in patch:
            continue
        i, value = patch["insert"]
        if value == "[]":
            continue
        if value and not value.startswith("#"):
            raise ValueError("insert 需为分行插件列表")
        stop = min((j for j, _ in patch.values() if j > i), default=end)
        first = next((j for j in range(i + 1, stop) if lines[j].strip() and not lines[j].lstrip().startswith("#")), None)
        if first is None or not lines[first].lstrip().startswith("- "):
            raise ValueError("缺少 insert 插件列表")
        indent = len(lines[first]) - len(lines[first].lstrip())
        if indent < 2:
            raise ValueError("insert 插件列表需缩进")
        for line in lines[first:stop]:
            body = line.lstrip()
            if not body or body.startswith("#"):
                continue
            offset = len(line) - len(body) - indent
            if offset < 0 or offset == 1 or (offset == 0 and not body.startswith("- ")):
                raise ValueError("insert 列表的同级插件缩进不一致")
        for a, b in entries(lines, first, stop, indent):
            row = fields(lines, a, b, indent + 2)
            if "name" not in row:
                raise ValueError("insert 插件缺少 name 或缩进不受支持")
            yield a, b, indent, row


def check_patch_line(line):
    """只接受可按行确定边界的配置；不猜测多行标量或行内插件列表。"""
    body = line.lstrip(" ")
    if "\t" in line[:len(line) - len(line.lstrip())] or not line.startswith(("- ", " ")):
        raise ValueError("仅支持空格缩进的 DSH 列表补丁")
    item = body.removeprefix("- ")
    key = re.match(r'(?:[\w.-]+|"(?:[^"\\]|\\.)*"|\'[^\']+\'):(?: +|$)', item)
    if not key and (not body.startswith("- ") or body == line):
        raise ValueError("无法确认 DSH 配置的字段边界")
    value = item[key.end():] if key else item
    if not value or value.startswith("#"):
        return
    if value.startswith(('"', "[", "{")):
        _, end = json.JSONDecoder().raw_decode(value)
        if value[end:].strip() and not value[end:].lstrip().startswith("#"):
            raise ValueError("无效的行内配置")
    elif value.startswith("'"):
        if not re.fullmatch(r"'(?:[^']|'')*'\s*(?:#.*)?", value):
            raise ValueError("未闭合的单引号")
    elif value.startswith(("|", ">", "&", "*", "!")):
        raise ValueError("暂不支持多行标量、别名或自定义标签")


def patch_deepseek_profile(original, servers, hook_config):
    lines = original.splitlines()
    active = [i for i, line in enumerate(lines) if line.strip() and not line.lstrip().startswith("#")]
    if len(active) == 1 and lines[active[0]].strip() == "[]":
        del lines[active[0]]
    else:
        for i in active:
            check_patch_line(lines[i])
        if active and not lines[active[0]].startswith("- "):
            raise ValueError("补丁应为顶层列表")

    pending = {f"mcp-server-{name}": name for name in servers}
    managed_ids = set(pending) | {HOOK_ID}
    seen = set()
    bridge = False
    edits = []
    for start, end, indent, row in profile_rows(lines):
        row_id, plugin = scalar(row.get("id")), scalar(row.get("name"))
        if row_id in managed_ids:
            expected = DEEPSEEK_HOOK_BRIDGE if row_id == HOOK_ID else DEEPSEEK_MCP_ROW
            if row_id in seen or plugin != expected:
                raise ValueError("插件 ID 重复或被其他插件占用")
            seen.add(row_id)
        if plugin not in (DEEPSEEK_MCP_ROW, DEEPSEEK_HOOK_BRIDGE):
            continue
        if "config" not in row:
            raise ValueError("插件缺少 config")
        base, value = row["config"]
        if value and not value.startswith("#"):
            raise ValueError("插件 config 需为分行映射")
        stop = min((i for i, _ in row.values() if i > base), default=end)
        config = fields(lines, base + 1, stop, indent + 4)
        if plugin == DEEPSEEK_HOOK_BRIDGE:
            if bridge or "configPath" not in config:
                raise ValueError("Hook 桥接重复或缺少 configPath")
            bridge = True
            line, raw = config["configPath"]
            match = re.fullmatch(r"(\"(?:[^\"\\]|\\.)*\"|'[^']*'|[^\s\[\]{}|>\"']+)(\s+#.*)?", raw)
            if not match:
                raise ValueError("无法安全更新 configPath")
            lines[line] = yaml_field(indent + 4, "configPath", str(hook_config)) + (match[2] or "")
        else:
            name = scalar(config.get("serverName"))
            if name in servers and row_id != f"mcp-server-{name}":
                raise ValueError("同名 MCP 服务已由其他 ID 注册")
            if row_id in pending:
                if pending.pop(row_id) != name:
                    raise ValueError("MCP 服务 ID 与 serverName 不一致")
                edits.append((start, end, deepseek_mcp_row(name, *servers[name], indent)))

    for start, end, replacement in reversed(edits):
        lines[start:end] = replacement
    if pending or not bridge:
        lines.append("- insert:")
        for name in pending.values():
            lines.extend(deepseek_mcp_row(name, *servers[name], 4))
        if not bridge:
            lines.extend(deepseek_hook_row(hook_config, 4))
    return "\n".join(lines) + "\n"
