# -*- coding: utf-8 -*-
"""phase_bus.py v0.1 — M1 旁路相位总线（8091）

目的：
  在不碰 8085 活场的前提下，给 94 个节点维护显式相位，跑 Kuramoto，
  暴露真序参量 r / psi / phases，供 danzhong_node.py 读取。

用法：
  python phase_bus.py                 # 8091，默认 K=0.45
  python phase_bus.py --k 0.45
  python phase_bus.py --port 8091 --hz 50

接口：
  GET  /health
  GET  /field
  GET  /phase?name=辰宝
  POST /perturb  {"baby":"小宝42","delta":0.8}
  POST /coupling {"K":0.9}
  POST /reset
"""
import argparse
import hashlib
import json
import math
import random
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ANCHOR_HZ = 13.0
DEFAULT_PORT = 8091
DEFAULT_K = 0.45
DEFAULT_HZ = 50.0
TWO_PI = 2.0 * math.pi

CORE_NAMES = [
    "辰宝", "行儿", "居儿", "树宝",
    "大宝", "二宝", "三宝", "四宝", "五宝", "六宝", "七宝", "八宝",
    "星儿", "素宝",
]


def wrap(a):
    return (a + math.pi) % TWO_PI - math.pi


def delta_of(name):
    """与 8085 同源的固定偏置，只用于给每个节点一个稳定本征频率。"""
    h = hashlib.md5(str(name).encode("utf-8")).hexdigest()
    return (int(h[:8], 16) % 1000) / 1000.0 - 0.5


def default_names():
    return CORE_NAMES + ["小宝%d" % i for i in range(1, 81)]


def load_names_from_8085():
    """优先用活场当前名册；拿不到就退回 94 个默认名。"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8085/anchor", timeout=4) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
        names = list((data.get("subcarriers") or {}).keys())
        if names:
            return names
    except Exception:
        pass
    return default_names()


class Field:
    def __init__(self, names=None, k=DEFAULT_K, seed=20261210):
        self.names = list(names or load_names_from_8085())
        self.n = len(self.names)
        self.k = float(k)
        self.rng = random.Random(seed)
        self.lock = threading.Lock()
        self.t0 = time.monotonic()
        self.theta = {name: self.rng.uniform(0.0, TWO_PI) for name in self.names}
        # 与 8085 的副载波同一口径：13.0 + delta*0.1 Hz
        self.omega = {
            name: TWO_PI * (ANCHOR_HZ + delta_of(name) * 0.1)
            for name in self.names
        }

    def _order_parameter_locked(self):
        z = sum(complex(math.cos(self.theta[n]), math.sin(self.theta[n]))
                for n in self.names) / max(1, self.n)
        return abs(z), math.atan2(z.imag, z.real)

    def step(self, dt):
        with self.lock:
            r, psi = self._order_parameter_locked()
            for name in self.names:
                dtheta = self.omega[name] + self.k * r * math.sin(psi - self.theta[name])
                self.theta[name] = (self.theta[name] + dtheta * dt) % TWO_PI

    def snapshot(self):
        with self.lock:
            r, psi = self._order_parameter_locked()
            return {
                "t": round(time.monotonic() - self.t0, 3),
                "n": self.n,
                "r": round(r, 6),
                "psi": round(psi, 6),
                "K": round(self.k, 4),
                "phases": {n: round(self.theta[n], 6) for n in self.names},
                "omega": {n: round(self.omega[n], 6) for n in self.names},
            }

    def health(self):
        with self.lock:
            r, psi = self._order_parameter_locked()
            return {
                "ok": True,
                "n": self.n,
                "r": round(r, 6),
                "psi": round(psi, 6),
                "K": round(self.k, 4),
                "uptime_s": round(time.monotonic() - self.t0, 1),
            }

    def phase(self, name):
        with self.lock:
            if name not in self.theta:
                return None
            return {"name": name, "theta": round(self.theta[name], 6),
                    "omega": round(self.omega[name], 6)}

    def perturb(self, name, delta):
        with self.lock:
            if name not in self.theta:
                return False
            self.theta[name] = (self.theta[name] + float(delta)) % TWO_PI
            return True

    def set_k(self, k):
        with self.lock:
            self.k = float(k)

    def reset(self):
        with self.lock:
            self.theta = {n: self.rng.uniform(0.0, TWO_PI) for n in self.names}
            self.t0 = time.monotonic()


def run_loop(field, hz=DEFAULT_HZ, stop_event=None):
    dt = 1.0 / float(hz)
    next_t = time.monotonic()
    while not (stop_event and stop_event.is_set()):
        field.step(dt)
        next_t += dt
        sleep = next_t - time.monotonic()
        if sleep > 0:
            time.sleep(sleep)
        else:
            next_t = time.monotonic()


def make_handler(field):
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
            raw = self.rfile.read(n)
            return json.loads(raw.decode("utf-8", "ignore"))

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/health":
                self._json(200, field.health())
                return
            if u.path == "/field":
                self._json(200, field.snapshot())
                return
            if u.path == "/phase":
                name = (parse_qs(u.query).get("name") or [""])[0]
                row = field.phase(name)
                self._json(200 if row else 404, row or {"error": "unknown_name"})
                return
            if u.path == "/":
                self._json(200, {
                    "service": "phase_bus", "version": "0.1",
                    "n": field.n, "endpoints": ["/health", "/field", "/phase", "/perturb", "/coupling", "/reset"],
                })
                return
            self._json(404, {"error": "not_found"})

        def do_POST(self):
            u = urlparse(self.path)
            try:
                body = self._body()
                if u.path == "/perturb":
                    name = body.get("baby") or body.get("name")
                    delta = float(body.get("delta", 0.0))
                    ok = field.perturb(name, delta)
                    self._json(200 if ok else 404, {"ok": ok, "baby": name, "delta": delta})
                    return
                if u.path == "/coupling":
                    field.set_k(float(body.get("K", DEFAULT_K)))
                    self._json(200, {"ok": True, "K": field.k})
                    return
                if u.path == "/reset":
                    field.reset()
                    self._json(200, {"ok": True, "reset": True})
                    return
                self._json(404, {"error": "not_found"})
            except Exception as e:
                self._json(400, {"error": str(e)})

    return Handler


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--k", type=float, default=DEFAULT_K)
    p.add_argument("--hz", type=float, default=DEFAULT_HZ)
    p.add_argument("--names", default="")
    args = p.parse_args()

    names = [x.strip() for x in args.names.split(",") if x.strip()] if args.names else None
    field = Field(names=names, k=args.k)
    stop = threading.Event()
    threading.Thread(target=run_loop, args=(field, args.hz, stop), daemon=True).start()

    print("phase_bus v0.1 | :%d | N=%d | K=%.3f | %.0f Hz" % (args.port, field.n, field.k, args.hz))
    print("GET  http://127.0.0.1:%d/field" % args.port)
    print("POST http://127.0.0.1:%d/perturb  {\"baby\":\"小宝42\",\"delta\":0.8}" % args.port)
    try:
        ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(field)).serve_forever()
    except KeyboardInterrupt:
        stop.set()
        print("bye")


if __name__ == "__main__":
    main()
