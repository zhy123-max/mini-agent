# -*- coding: utf-8 -*-
"""本地 mock 模型网关: 模拟平台 /chat/completions (工具调用 + 最终回答)"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

CALLS = {"n": 0}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 静音
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        CALLS["n"] += 1
        auth = self.headers.get("Authorization", "")
        assert auth.startswith("Bearer "), f"missing bearer: {auth}"
        n = CALLS["n"]
        if n == 1:
            msg = {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call_1", "type": "function",
                 "function": {"name": "web_search",
                              "arguments": json.dumps({"query": "requests python 最新版本"})}}]}
        else:
            msg = {"role": "assistant", "content":
                   "requests 最新版本为 2.32.3。来源: https://pypi.org/project/requests/\n"
                   "```hb-files\n"
                   "[{\"path\": \"answer.txt\", \"content\": \"requests 2.32.3\"}]\n"
                   "```"}
        resp = {"choices": [{"message": msg, "finish_reason": "stop"}]}
        data = json.dumps(resp).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

HTTPServer(("127.0.0.1", 8111), H).serve_forever()
