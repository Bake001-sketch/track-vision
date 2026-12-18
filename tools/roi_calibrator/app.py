#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RailResidualTool.exe 启动入口。

双击后：控制台窗口显示服务日志 → 启动本地 HTTP 服务 → 用 Edge/Chrome 应用窗口
打开现场操作台。重复双击只会打开已运行实例的页面，不会重复起服务。

用法（源码调试）：
    python app.py
    python app.py --camera webcam --port 8765
"""
import ctypes
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

import server

STATE_NAME = "server.json"
_MUTEX = None


def state_path():
    return os.path.join(server.DATA_ROOT, STATE_NAME)


def read_state():
    try:
        with open(state_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def write_state(port, url):
    try:
        os.makedirs(os.path.dirname(state_path()), exist_ok=True)
        with open(state_path(), "w", encoding="utf-8") as f:
            json.dump({"port": port, "url": url, "pid": os.getpid()}, f)
    except Exception:
        pass


def clear_state():
    try:
        os.remove(state_path())
    except Exception:
        pass


def port_alive(port):
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.5):
            return True
    except Exception:
        return False


def probe_tool(port, timeout=0.8):
    """确认端口上运行的是当前版本的轨道工具，而不是旧版本或其他程序。"""
    try:
        url = "http://127.0.0.1:%d/api/tool/status" % int(port)
        with urllib.request.urlopen(url, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        if data.get("app") == server.APP_NAME and \
                data.get("app_build") == server.APP_BUILD:
            return data
    except Exception:
        pass
    return None


def requested_port(argv):
    for i, item in enumerate(argv):
        if item == "--port" and i + 1 < len(argv):
            try:
                return int(argv[i + 1])
            except ValueError:
                pass
        if item.startswith("--port="):
            try:
                return int(item.split("=", 1)[1])
            except ValueError:
                pass
    return 8765


def acquire_mutex():
    """Windows 命名互斥量，按数据目录区分，保证同一份数据只有一个服务实例。"""
    global _MUTEX
    if os.name != "nt":
        return True
    try:
        tag = hashlib.md5(server.DATA_ROOT.encode("utf-8")).hexdigest()[:8]
        _MUTEX = ctypes.windll.kernel32.CreateMutexW(
            None, False, "Local\\RailResidualTool_" + tag)
        return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def find_browser():
    env = os.environ
    candidates = [
        os.path.join(env.get("ProgramFiles(x86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(env.get("ProgramFiles", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(env.get("LOCALAPPDATA", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(env.get("ProgramFiles", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(env.get("ProgramFiles(x86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(env.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def open_app(url):
    exe = find_browser()
    if exe:
        try:
            subprocess.Popen([exe, "--app=" + url, "--window-size=1460,940"])
            return
        except Exception:
            pass
    webbrowser.open(url)


def wait_existing(seconds=6.0):
    """已有实例时等它把端口写进状态文件。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        st = read_state()
        if st:
            data = probe_tool(st.get("port", 0))
            if data and same_data_root(data):
                return st
        time.sleep(0.3)
    return None


def same_data_root(data):
    try:
        a = os.path.normcase(os.path.abspath(data.get("data_root") or ""))
        b = os.path.normcase(os.path.abspath(server.DATA_ROOT))
        return bool(a) and a == b
    except Exception:
        return False


def find_running_instance(start_port, wait=0.0):
    """查找正在运行的当前版本实例：先看状态文件，再扫描端口。"""
    st = wait_existing(wait) if wait > 0 else None
    if not st:
        st = read_state()
        if st:
            data = probe_tool(st.get("port", 0))
            if not (data and same_data_root(data)):
                st = None
    if st:
        return st
    for port in range(start_port, start_port + 20):
        if not port_alive(port):
            continue
        data = probe_tool(port)
        if data and same_data_root(data):
            return {"port": port,
                    "url": "http://127.0.0.1:%d/field.html" % port}
    return None


def check_start_port(start_port):
    """启动前检查端口占用，返回已运行的实例；被其他程序占用时给出提示。"""
    if not port_alive(start_port):
        return None
    data = probe_tool(start_port)
    if data and same_data_root(data):
        return {"port": start_port,
                "url": "http://127.0.0.1:%d/field.html" % start_port}
    print("端口 %d 已被其他程序占用，将自动改用后续端口。" % start_port)
    return None


def main():
    start_port = requested_port(sys.argv[1:])

    inst = find_running_instance(start_port)
    if inst:
        print("工具已在运行：%s" % inst["url"])
        open_app(inst["url"])
        return 0

    if not acquire_mutex():
        inst = find_running_instance(start_port, wait=4.0)
        if inst:
            print("工具已在运行：%s" % inst["url"])
            open_app(inst["url"])
            return 0
        print("检测到另一实例尚未就绪，将继续启动当前实例。")

    inst = check_start_port(start_port)
    if inst:
        print("工具已在运行：%s" % inst["url"])
        open_app(inst["url"])
        return 0

    existing = read_state()
    if existing and not probe_tool(existing.get("port", 0)):
        clear_state()

    started = {}

    def on_ready(port, base):
        # 带上页面修改时间，升级后强制浏览器加载新界面
        try:
            ver = int(os.path.getmtime(os.path.join(server.RESOURCE_DIR, "field.html")))
        except OSError:
            ver = 0
        url = base + "/field.html?v=" + str(ver)
        started["url"] = url
        write_state(port, url)
        print("页面已就绪：%s" % url)
        threading.Timer(0.6, lambda: open_app(url)).start()

    try:
        code = server.main(sys.argv[1:], on_ready=on_ready)
    finally:
        if started:
            clear_state()
    return code


if __name__ == "__main__":
    sys.exit(main())
