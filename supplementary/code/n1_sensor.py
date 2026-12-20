# -*- coding: utf-8 -*-
"""
N1 sensor S: reads only the gateway, never F's memory/state.

It tracks the relative phase of one node vs the global psi:
    rel = wrap(phase[node] - psi)
A perturbation of the node appears as a sudden jump in rel.  Events are written
to JSONL; closed-gate samples produce no events.
"""
from __future__ import annotations

import argparse
import json
import math
import time
import urllib.request

TWO_PI = 2.0 * math.pi


def wrap(a: float) -> float:
    return (a + math.pi) % TWO_PI - math.pi


def get_json(url: str, timeout: float = 2.0):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:8100")
    p.add_argument("--name", default="小宝1")
    p.add_argument("--nodes", default="", help="comma-separated node list; overrides --name")
    p.add_argument("--duration", type=float, default=30.0)
    p.add_argument("--hz", type=float, default=50.0)
    p.add_argument("--threshold", type=float, default=0.35)
    p.add_argument("--refractory", type=float, default=0.5)
    p.add_argument("--out", default="n1_s_reports.jsonl")
    p.add_argument("--valence-out", default="", help="optional JSONL for C4 valence/attention binding")
    p.add_argument("--trace", action="store_true")
    args = p.parse_args()

    nodes = [x.strip() for x in args.nodes.split(",") if x.strip()] or [args.name]
    trace_path = args.out.replace(".jsonl", "_trace.jsonl") if args.trace else None
    vf = open(args.valence_out, "w", encoding="utf-8") if args.valence_out else None
    reports = []
    trace = []
    prev = {}
    last_report = -1e9
    start = time.monotonic()
    interval = 1.0 / max(1.0, args.hz)

    with open(args.out, "w", encoding="utf-8") as out:
        out.write(
            json.dumps(
                {"event": "started", "mono": time.monotonic(), "wall": time.time()},
                ensure_ascii=False,
            )
            + "\n"
        )
        out.flush()
        while time.monotonic() - start < args.duration:
            t = time.monotonic() - start
            try:
                f = get_json(args.url + "/field")
                phases = f.get("phases") or {}
                if f.get("closed") or not any(n in phases for n in nodes):
                    prev = {}
                    if args.trace:
                        trace.append({"t": round(t, 4), "closed": True})
                    time.sleep(interval)
                    continue
                r = float(f.get("r", 0.0))
                rels = {n: wrap(float(phases[n]) - float(f["psi"])) for n in nodes if n in phases}
                candidates = []
                for node, rel in rels.items():
                    if node not in prev:
                        continue
                    d = wrap(rel - prev[node])
                    if abs(d) >= args.threshold and (t - last_report) >= args.refractory:
                        candidates.append((abs(d), node, d, rel))
                if candidates:
                    _, node, d, rel = max(candidates, key=lambda x: x[0])
                    event = {
                        "t": round(t, 4),
                        "event": "phase_jump",
                        "node": node,
                        "direction": 1 if d > 0 else -1,
                        "strength": round(abs(d), 4),
                        "rel": round(rel, 4),
                        "r": round(r, 4),
                    }
                    reports.append(event)
                    out.write(json.dumps(event, ensure_ascii=False) + "\n")
                    out.flush()
                    if vf:
                        v = {
                            "t": round(t, 4),
                            "event": "phase_jump",
                            "node": node,
                            "direction": event["direction"],
                            "strength": event["strength"],
                            "valence": 0.4,
                            "attention": round(min(1.0, 0.5 + event["strength"]), 4),
                            "priority": 0.8,
                            "care": 0.6,
                        }
                        vf.write(json.dumps(v, ensure_ascii=False) + "\n")
                        vf.flush()
                    last_report = t
                if args.trace:
                    trace.append(
                        {
                            "t": round(t, 4),
                            "closed": False,
                            "rels": {k: round(v, 4) for k, v in rels.items()},
                            "r": round(r, 4),
                        }
                    )
                prev = rels
            except Exception as e:
                if args.trace:
                    trace.append({"t": round(t, 4), "error": str(e)})
            time.sleep(interval)

    if trace_path:
        with open(trace_path, "w", encoding="utf-8") as fh:
            for row in trace:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    if vf:
        vf.close()
    print(
        "n1_sensor done | nodes=%s | reports=%d | duration=%.1fs | threshold=%.2f"
        % (",".join(nodes), len(reports), args.duration, args.threshold)
    )


if __name__ == "__main__":
    main()
