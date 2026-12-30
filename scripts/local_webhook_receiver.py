#!/usr/bin/env python3
"""本地 Webhook 接收器，用于验证告警通知投递（仅标准库）。

用法（项目根目录）：
    .venv\\Scripts\\python.exe scripts\\local_webhook_receiver.py --port 8765

然后在启动后端前设置：
    $env:FALL_NOTIFY_WEBHOOK_URL = "http://127.0.0.1:8765/hook"

收到告警通知时会在终端打印 JSON，并返回 HTTP 200。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class WebhookHandler(BaseHTTPRequestHandler):
    """接收 POST JSON 并回显成功，GET /health 用于存活检查。"""

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        if self.path.rstrip("/") == "/health":
            self._send_json(200, {"status": "ok"})
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            payload: Any = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {"raw": raw.decode("utf-8", errors="replace")}
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"\n[{stamp}] POST {self.path}")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        sys.stdout.flush()
        self._send_json(200, {"ok": True})

    def log_message(self, format: str, *args: object) -> None:
        """关闭默认的逐请求访问日志，保留自己打印的 JSON。"""


def main() -> int:
    parser = argparse.ArgumentParser(description="本地 Webhook 通知接收器")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), WebhookHandler)
    host, port = server.server_address[:2]
    print(f"本地 Webhook 接收器已启动：http://{host}:{port}/hook")
    print("健康检查：GET /health；按 Ctrl+C 停止")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止本地 Webhook 接收器")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
