#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ROI 标定工具本地服务。

只使用标准库：启动后打开 http://127.0.0.1:8765/，
页面里的改动直接保存到同目录的 roi_per_group.json，不需要下载/上传。

用法：
    python server.py
    python server.py --port 8765 --open
"""
import argparse
import json
import os
import shutil
import sys
import threading
import webbrowser
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
ROI_PATH = os.path.join(TOOL_DIR, "roi_per_group.json")
BACKUP_PATH = ROI_PATH + ".bak"
MAX_BODY = 2 * 1024 * 1024
GROUPS = ("1", "2", "3", "4", "5", "6", "7")


def validate_payload(obj):
    """校验页面提交的 ROI JSON，返回规范化后的对象。"""
    if not isinstance(obj, dict):
        raise ValueError("payload 必须是 JSON 对象")
    roi_map = obj.get("roi_map")
    if not isinstance(roi_map, dict):
        raise ValueError("缺少 roi_map")
    for g in GROUPS:
        raw = roi_map.get(g)
        if not isinstance(raw, str):
            raise ValueError("缺少 roi_map[%s]" % g)
        try:
            vals = [float(v) for v in raw.split(",")]
        except ValueError:
            raise ValueError("roi_map[%s] 不是数字" % g)
        if len(vals) != 8:
            raise ValueError("roi_map[%s] 需要 8 个数" % g)
        if any(v < 0.0 or v > 1.0 for v in vals):
            raise ValueError("roi_map[%s] 的坐标必须在 0~1" % g)
    return obj


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=TOOL_DIR, **kwargs)

    def log_message(self, fmt, *args):
        # 静态资源不刷屏，只记录 API 写入
        if self.path.startswith("/api/"):
            super().log_message(fmt, *args)

    def _json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/health":
            self._json(200, {"ok": True, "tool": "roi_calibrator"})
            return
        if self.path == "/api/roi":
            if not os.path.exists(ROI_PATH):
                self._json(404, {"ok": False, "error": "not_saved"})
                return
            try:
                with open(ROI_PATH, "r", encoding="utf-8") as f:
                    self._json(200, json.load(f))
            except Exception as exc:
                self._json(500, {"ok": False, "error": str(exc)})
            return
        super().do_GET()

    def do_POST(self):
        if self.path != "/api/roi":
            self._json(404, {"ok": False, "error": "not_found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_BODY:
                raise ValueError("请求体大小不合法")
            raw = self.rfile.read(length)
            obj = validate_payload(json.loads(raw.decode("utf-8")))
            obj["saved_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
            obj["saved_by"] = "tools/roi_calibrator/server.py"

            if os.path.exists(ROI_PATH):
                shutil.copy2(ROI_PATH, BACKUP_PATH)
            tmp = ROI_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=2)
            os.replace(tmp, ROI_PATH)
            self._json(200, {
                "ok": True,
                "saved_at": obj["saved_at"],
                "path": ROI_PATH,
                "backup": BACKUP_PATH if os.path.exists(BACKUP_PATH) else None,
            })
        except Exception as exc:
            self._json(400, {"ok": False, "error": str(exc)})


def main():
    ap = argparse.ArgumentParser(description="ROI 标定工具本地服务")
    ap.add_argument("--port", type=int, default=8765, help="起始端口，默认 8765")
    ap.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = ap.parse_args()

    server = None
    port = args.port
    for candidate in range(args.port, args.port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), Handler)
            port = candidate
            break
        except OSError:
            continue
    if server is None:
        print("端口 %d-%d 都被占用，退出。" % (args.port, args.port + 19), file=sys.stderr)
        return 1

    url = "http://127.0.0.1:%d/" % port
    print("ROI 标定工具")
    print("  地址: %s" % url)
    print("  保存: %s" % ROI_PATH)
    print("  备份: %s" % BACKUP_PATH)
    print("  Ctrl+C 退出")
    if args.open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出。")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
