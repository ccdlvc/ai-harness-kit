"""A tiny threaded HTTP server returning canned JSON, for adapter and judge tests."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

Route = Callable[[str, dict | None], tuple[int, object]]


class FakeServer:
    def __init__(self, routes: dict[str, Route]):
        self.routes = routes
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _reply(self, method: str):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                outer.requests.append({"method": method, "path": self.path, "body": body,
                                       "headers": dict(self.headers)})
                for prefix, fn in outer.routes.items():
                    if self.path.startswith(prefix):
                        status, payload = fn(method, body)
                        break
                else:
                    status, payload = 404, {"error": "no route"}
                location = payload.pop("location", None) if isinstance(payload, dict) and 300 <= status < 400 else None
                data = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
                self.send_response(status)
                if location:  # redirects: {"location": url} in the payload becomes the Location header
                    self.send_header("Location", location)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._reply("GET")

            def do_POST(self):
                self._reply("POST")

            def do_PUT(self):
                self._reply("PUT")

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
