# -*- coding: utf-8 -*-
"""
N1 gateway: the only controlled interface between field F and sensor S.

When open, /field and /phase proxy F.  When closed, they return a frozen
"closed" payload, so S cannot see the field.  J toggles via POST /gate.

This is a minimal isolation layer; it does not share memory with F or S.
"""
from __future__ import annotations

import argparse
import json
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def get_json(url: str, timeout: float = 3.0):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


class Gateway:
    def __init__(self, field: str, port: int):
        self.field = field.rstrip("/")
        self.port = port
        self.open = True

    def handler(self):
        gw = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, code, obj):
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self):
                n = int(self.headers.get("Content-Length", 0) or 0)
                if n <= 0:
                    return {}
                return json.loads(self.rfile.read(n).decode("utf-8", "ignore"))

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                if u.path == "/health":
                    self._json(200, {"ok": True, "open": gw.open, "field": gw.field})
                    return
                if u.path == "/field":
                    if not gw.open:
                        self._json(200, {"closed": True, "r": 0.0, "psi": 0.0, "phases": {}})
                        return
                    try:
                        self._json(200, get_json(gw.field + "/field"))
                    except Exception as e:
                        self._json(503, {"error": "field_unavailable", "detail": str(e)})
                    return
                if u.path == "/phase":
                    name = urllib.parse.parse_qs(u.query).get("name", [""])[0]
                    if not gw.open or not name:
                        self._json(200, {"closed": True, "phase": None})
                        return
                    try:
                        q = urllib.parse.urlencode({"name": name})
                        self._json(200, get_json(gw.field + "/phase?" + q))
                    except Exception as e:
                        self._json(503, {"error": "field_unavailable", "detail": str(e)})
                    return
                self._json(404, {"error": "not_found"})

            def do_POST(self):
                u = urllib.parse.urlparse(self.path)
                if u.path == "/gate":
                    try:
                        body = self._body()
                        gw.open = bool(body.get("open", True))
                        self._json(200, {"ok": True, "open": gw.open})
                    except Exception as e:
                        self._json(400, {"error": "bad_request", "detail": str(e)})
                    return
                self._json(404, {"error": "not_found"})

        return Handler

    def run(self):
        srv = ThreadingHTTPServer(("127.0.0.1", self.port), self.handler())
        print("n1_gateway :%d -> %s (open=%s)" % (self.port, self.field, self.open))
        srv.serve_forever()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8100)
    p.add_argument("--field", default="http://127.0.0.1:8099")
    args = p.parse_args()
    Gateway(args.field, args.port).run()


if __name__ == "__main__":
    main()
