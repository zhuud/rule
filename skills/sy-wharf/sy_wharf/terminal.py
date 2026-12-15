"""Interactive Pod terminal over the same-origin webshell WebSocket; requires a real TTY."""
import argparse
import os
import re
import select
import sys
import termios
import time
import tty
from importlib import import_module

from .common import WharfError
from .pods import target, instance_pods

POD = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
CONTAINER = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")


def register(subparsers):
    cmd = subparsers.add_parser("pod-terminal", help="连接实例 Pod 的交互式终端（需要 TTY）")
    cmd.add_argument("--url", help="精确 Wharf 实例页面 URL")
    cmd.add_argument("--business")
    cmd.add_argument("--app")
    cmd.add_argument("--instance")
    cmd.add_argument("--pod", required=True, help="运行中的 Pod 名")
    cmd.add_argument("--container", required=True, help="运行中的业务容器名")
    cmd.add_argument("--timeout", default="15s", help="握手超时")


def _seconds(value):
    match = re.fullmatch(r"(\d+)(s|m)?", value or "")
    if not match:
        raise WharfError("INVALID_INPUT", "--timeout 须形如 15s 或 1m")
    seconds = int(match[1]) * (60 if match[2] == "m" else 1)
    if not 1 <= seconds <= 120:
        raise WharfError("INVALID_INPUT", "--timeout 须在 1s..2m 之间")
    return seconds


def resolve(api, args):
    ref = target(args)
    pod, container = args.pod, args.container
    if len(pod) > 253 or not POD.fullmatch(pod) or ".." in pod:
        raise WharfError("INVALID_INPUT", "--pod 必须是精确的 Pod 名")
    if container is not None and (len(container) > 63 or not CONTAINER.fullmatch(container)):
        raise WharfError("INVALID_INPUT", "--container 必须是精确的容器名")
    snapshot = instance_pods(api, argparse.Namespace(url=None, business=ref["business"], app=ref["app"], instance=ref["instance"]))
    running = None
    for item in snapshot["pods"]:
        if item["pod"] == pod and item["phase"] == "Running" and not item.get("deletion_timestamp"):
            running = item
    if running is None:
        raise WharfError("NOT_FOUND", "该实例中没有运行中的指定 Pod；不选择其他 Pod 兜底")
    live = [c for c in running["containers"] if c["state"].get("running")]
    if not any(c["name"] == container for c in live):
        raise WharfError("NOT_FOUND", "指定的业务容器未在运行；不选择其他容器或已结束的 init 容器")
    instance = snapshot["instance"]
    params = {"cluster": instance["cluster"], "namespace": instance["namespace"], "pod": pod, "container": container,
              "entrypoint": "sh"}
    return instance, params


def _resize(sock, columns, rows):
    if 1 <= columns <= 1000 and 1 <= rows <= 1000:
        sock.write(("resize cols:%d, rows:%d\n" % (columns, rows)).encode())


def run(api, args):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise WharfError("UNSUPPORTED", "pod-terminal 需要交互式 TTY；在本人终端运行")
    try:
        import_module("websocket")
    except ImportError:
        raise WharfError("DEPENDENCY_MISSING", "缺少 websocket-client；按 reference.md 安装 requirements.txt") from None
    timeout = _seconds(args.timeout)
    instance, params = resolve(api, args)
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    sock = api.websocket(params, timeout=timeout)
    try:
        tty.setraw(fd)
        size = os.get_terminal_size(sys.stdout.fileno())
        _resize(sock, *size)
        last = time.monotonic()
        while True:
            # 服务端随时接受 resize 指令（wharf-webshell business/websocket/webshell-client.go tryResize）。
            current = os.get_terminal_size(sys.stdout.fileno())
            if current != size:
                size = current
                _resize(sock, *size)
            readable, _, _ = select.select([fd, sock.fileno()], [], [], 0.2 if sock.readable else 1.0)
            if fd in readable:
                data = os.read(fd, 4096)
                if not data:
                    break
                if data == b"\x1d" or data == b"\x04":
                    break
                sock.write(data)
            if sock.readable or sock.fileno() in readable:
                try:
                    frame = sock.read()
                except Exception:
                    break
                # 服务端把空帧原样回成空的二进制帧作心跳应答（webshell-client.go Read）；关闭帧才返回空字符串。
                if frame == b"":
                    continue
                if not frame:
                    break
                if isinstance(frame, str):
                    frame = frame.encode("utf-8", "replace")
                sys.stdout.buffer.write(frame)
                sys.stdout.buffer.flush()
            if time.monotonic() - last >= 5:
                sock.write(b"")
                last = time.monotonic()
    except KeyboardInterrupt:
        pass
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        try:
            sock.close()
        except Exception:
            pass
    return {"ok": True, "code": "WHARF_TERMINAL_CLOSED", "instance": instance, "pod": params["pod"],
            "container": params["container"]}
