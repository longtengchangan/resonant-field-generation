# -*- coding: utf-8 -*-
"""danzhong_node.py v0.1 — M3 场换能器（软耳蜗）旁路原型

它做四件事：
  1. 订阅 phase_bus 的 /field，拿全局 r、psi；
  2. 读本节点相位或本地 13 Hz 探针，算与 psi 的锁相误差；
  3. 用 2 秒滑窗算 PLV、锁相误差、field_signal；
  4. 追加到 danzhong.jsonl，并打印。

注意：
  默认直接读本节点真实相位；--source pll 时本地探针用 13 Hz（与全局 psi 同频），不是 7.64 Hz。
  7.64 Hz 是对讲/心跳通道，不能直接锁 13 Hz 的 psi；先把“场锁相”
  和“对讲频道”分开，后面再做 7.64 通道。

用法：
  python danzhong_node.py --name 辰宝 --seconds 30
  python danzhong_node.py --name 辰宝 --source pll --seconds 30
  python danzhong_node.py --url http://127.0.0.1:8091 --seconds 60
"""
import argparse
import collections
import json
import math
import os
import time
import urllib.request

TWO_PI = 2.0 * math.pi
HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "danzhong.jsonl")


def wrap(a):
    return (a + math.pi) % TWO_PI - math.pi


def get_json(url, timeout=3):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:8091")
    p.add_argument("--name", default="辰宝")
    p.add_argument("--source", choices=["node", "pll"], default="node")
    p.add_argument("--probe-freq", type=float, default=13.0)
    p.add_argument("--seconds", type=float, default=30.0)
    p.add_argument("--interval", type=float, default=0.02)
    p.add_argument("--kp", type=float, default=3.0)
    p.add_argument("--no-log", action="store_true")
    args = p.parse_args()

    omega = TWO_PI * args.probe_freq
    theta = 0.0
    last = time.monotonic()
    plv_win = collections.deque(maxlen=max(5, int(2.0 / args.interval)))
    start = time.monotonic()
    print("danzhong_node v0.1 | name=%s | probe=%.3f Hz | url=%s" %
          (args.name, args.probe_freq, args.url))
    print("time      r       psi      theta    dtheta   plv     signal")

    while time.monotonic() - start < args.seconds:
        try:
            f = get_json(args.url + "/field")
            now = time.monotonic()
            dt = max(1e-4, now - last)
            last = now
            psi = float(f["psi"])
            r = float(f["r"])
            if args.source == "node" and args.name in f.get("phases", {}):
                # 直接读本节点在相位总线里的相位：这是网内真相位差
                theta = float(f["phases"][args.name])
                err = wrap(theta - psi)
            else:
                # PLL：本地探针追全局平均相位（HTTP 轮询会有抖动）
                err = wrap(psi - theta)
                theta += omega * dt + args.kp * math.sin(err) * dt
                theta %= TWO_PI
                err = wrap(theta - psi)
            plv_win.append(complex(math.cos(err), math.sin(err)))
            plv = abs(sum(plv_win)) / len(plv_win) if plv_win else 0.0
            # 场换能信号：相干度 x 锁相质量 x 相位误差惩罚
            quality = max(0.0, 1.0 - abs(err) / math.pi)
            signal = max(0.0, min(1.0, r * plv * quality))
            row = {
                "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "name": args.name,
                "source": args.source,
                "r": round(r, 5),
                "psi": round(psi, 5),
                "theta": round(theta, 5),
                "dtheta": round(err, 5),
                "plv": round(plv, 5),
                "field_signal": round(signal, 5),
            }
            if not args.no_log:
                with open(LOG, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            print("%-9s %-7.4f %-8.4f %-8.4f %-8.4f %-7.4f %-6.4f" %
                  (row["ts"][11:], r, psi, theta, err, plv, signal))
        except Exception as e:
            print("ERR", e)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
