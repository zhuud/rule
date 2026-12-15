"""Build log tail: one bounded read of a finished build's log, optionally sliced to one step's pod, credentials masked."""
import json
import re

from .build import UNFINISHED, find_build, read_steps
from .common import WharfError, app_query, positive_id, source_flags
from .discovery import resolve_application, application_source

LOG = "/api/dev/build/log/follow"
MAX_LOG_TEXT = 256 << 10
MAX_LINE = 8 << 10
ANSI = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# wharf internal/infrastructure/k8s/services/workflows/log.go:53,91：每个 Pod 段以 "=============== <pod> ===============" 开头。
HEADER = re.compile(r"^=+ (\S+) =+$")
REDACTED = "[redacted]"
SECRETS = (
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + REDACTED),
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]{0,15}://)[^/\s:@]{1,256}:[^/\s@]{1,256}@"), r"\1" + REDACTED + "@"),
    (re.compile(r"(?i)((?:^|[\s\"'{,])[A-Za-z0-9_.-]{0,64}?(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key"
                r"|credential|authorization|cookie)[A-Za-z0-9_.-]{0,64}[\"']?\s*[:=]\s*[\"']?)[^\s\"',;}]+"), r"\1" + REDACTED),
    (re.compile(r"(\s--password[ =]|\bdocker login\b.*?\s-p[ =]?)(?!-)\S+"), r"\1" + REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+"), REDACTED),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bglpat-[A-Za-z0-9_-]{20,}|\bgh[pousr]_[A-Za-z0-9]{36,}"), REDACTED),
)


def register(subparsers):
    cmd = subparsers.add_parser("build-log", help="读取已结束构建（或其中一个步骤）的日志末尾，凭据脱敏")
    source_flags(cmd)
    cmd.add_argument("--build-id", type=int, required=True)
    cmd.add_argument("--step", help="build-status 时间线中的步骤名；省略读取全部步骤")
    cmd.add_argument("--tail-lines", type=int, default=200, help="最多返回末尾行数（1..5000）")


def mask(lines):
    out, hits, in_key = [], 0, False
    for line in lines:
        masked = line
        if in_key or re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", line):
            in_key = not re.search(r"-----END [A-Z ]*PRIVATE KEY-----", line)
            masked = REDACTED
        else:
            for pattern, repl in SECRETS:
                masked = pattern.sub(repl, masked)
        hits += masked != line
        out.append(masked)
    return out, hits


def split_trailer(text):
    """Pull an error envelope the server appends after streaming has begun (gin ctx.JSON once the body is written)."""
    head, _, last = text.rstrip("\n").rpartition("\n")
    for start in [m.start() for m in re.finditer(r"\{", last)][:8]:
        try:
            data = json.loads(last[start:])
        except ValueError:
            continue
        if isinstance(data, dict) and type(data.get("errorCode")) is int and data["errorCode"] != 0:
            return (head + "\n" + last[:start] if head else last[:start]), data["errorCode"]
    return text, None


def sections(lines):
    out, current = [], None
    for line in lines:
        match = HEADER.fullmatch(line.strip())
        if match:
            current = (match[1], [])
            out.append(current)
        elif current is None:
            current = ("", [line])
            out.append(current)
        else:
            current[1].append(line)
    return out


def build_log(api, args):
    positive_id(args.build_id, "--build-id")
    if not 1 <= args.tail_lines <= 5000:
        raise WharfError("INVALID_INPUT", "--tail-lines 须在 1..5000 之间")
    if args.step is not None and (not args.step.strip() or len(args.step) > 256 or CONTROL.search(args.step)):
        raise WharfError("INVALID_INPUT", "--step 须为 build-status 时间线中的步骤名")
    git, business, app = application_source(args)
    application = resolve_application(api, git, business, app)["application"]
    query = app_query(application)
    build = find_build(api, query, args.build_id)
    summary = {"build_id": build["build_id"], "status": build["status"], "status_label": build["status_label"], "error": build["error"]}
    # 未结束的构建走 Argo 实时 follow，连接会一直挂到构建结束（log.go:21-30 Follow=true）；只读已结束构建。
    if build["status"] in UNFINISHED:
        raise WharfError("WHARF_BUILD_LOG_UNAVAILABLE", "构建尚未结束，日志接口会持续推流；先 build-status --wait 到终态再读取",
                         build=summary)
    step = None
    if args.step is not None:
        timelines = [t for t in read_steps(api, application, args.build_id)["timelines"] if isinstance(t, dict)]
        found = [t for t in timelines if t.get("name") == args.step]
        if len(found) != 1 or not isinstance(found[0].get("pod"), str) or not found[0]["pod"]:
            raise WharfError("NOT_FOUND", "该构建没有唯一且带 Pod 的同名步骤；先用 build-status 核对步骤名",
                             steps=[t.get("name") or "" for t in timelines][:100])
        step = {"name": args.step, "pod": found[0]["pod"], "status": found[0].get("status") if type(found[0].get("status")) is int else 0}
    raw = api.get_log(LOG, dict(query, build_id=args.build_id))
    # MinIO 归档按 8 KiB 定长缓冲写出，尾部补 NUL（log.go:102-109）。
    text = ANSI.sub("", raw.decode("utf-8", errors="replace").replace("\x00", "").replace("\r\n", "\n"))
    text, stream_error = split_trailer(text)
    lines = [CONTROL.sub("", line)[:MAX_LINE] for line in text.split("\n")]
    if lines and lines[-1] == "":
        lines.pop()
    parts = sections(lines)
    if step is not None:
        chosen = [body for pod, body in parts if pod == step["pod"]]
        if not chosen:
            raise WharfError("NOT_FOUND", "日志中没有该步骤 Pod 的输出段", step=step)
        lines = [line for body in chosen for line in body]
    total = len(lines)
    lines, hits = mask(lines)
    tail = lines[-args.tail_lines:]
    size, keep = 0, len(tail)
    while keep and size + len(tail[keep - 1].encode()) + 1 <= MAX_LOG_TEXT:
        keep -= 1
        size += len(tail[keep].encode()) + 1
    tail = tail[keep:]
    return {"ok": True, "code": "WHARF_BUILD_LOG_FETCHED", "application": application, "build": summary, "step": step,
            "pods": [pod for pod, _ in parts if pod], "log": "\n".join(tail), "line_count": len(tail), "total_lines": total,
            "truncated": len(tail) < total, "received_bytes": len(raw), "redacted_lines": hits,
            "stream_error": None if stream_error is None else {"wharf_code": stream_error}}


def run(api, args):
    return build_log(api, args)
