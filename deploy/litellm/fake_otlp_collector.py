"""冒烟测试用的假 OTLP/HTTP 收集器：把收到的请求体原样追加到文件，供检查是否含调用内容。"""

import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

OUT = sys.argv[2]


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("content-length", 0)))
        with open(OUT, "ab") as f:
            f.write(b"\n=== " + self.path.encode() + b"\n" + body)
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args: object) -> None:
        pass


HTTPServer(("0.0.0.0", int(sys.argv[1])), Handler).serve_forever()
