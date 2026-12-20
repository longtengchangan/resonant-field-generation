# -*- coding: utf-8 -*-
"""
N1.2: targets + distractors + blank windows, with offline ROC.

- targets: ±0.9 rad on a random node in the pool
- distractors: ±0.2 rad (below the online threshold)
- blanks: no perturbation
- S runs at threshold 0.35 online; we re-threshold the trace offline.

This is still a software field / positive-control design, not a human field.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = sys.executable
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

from n1_judge import ensure_service, http_json  # noqa: E402

TWO_PI = 2.0 * math.pi


def wrap(a):
    return (a + math.pi) % TWO_PI - math.pi


def make_schedule(seed, n_targets, n_distractors, n_blanks, duration, nodes):
    rng = random.Random(seed)
    slots = []
    while len(slots) < n_targets + n_distractors + n_blanks:
        t = rng.uniform(3.0, max(3.1, duration - 3.0))
        if all(abs(t - x) >= 1.4 for x, _ in slots):
            slots.append((t, None))
    slots.sort()
    kinds = ["target"] * n_targets + ["distractor"] * n_distractors + ["blank"] * n_blanks
    rng.shuffle(kinds)
    events = []
    for (t, _), kind in zip(slots, kinds):
        node = rng.choice(nodes)
        if kind == "target":
            delta = 0.9 if rng.random() < 0.5 else -0.9
        elif kind == "distractor":
            delta = 0.2 if rng.random() < 0.5 else -0.2
        else:
            delta = 0.0
        events.append(
            {
                "t": round(t, 4),
                "kind": kind,
                "node": node,
                "delta": delta,
                "direction": 1 if delta > 0 else (-1 if delta < 0 else 0),
            }
        )
    events.sort(key=lambda x: x["t"])
    return events


def run_phase(label, args, schedule, open_gate, outdir):
    http_json("POST", args.gateway + "/gate", {"open": bool(open_gate)})
    time.sleep(0.2)
    out = outdir / ("reports_%s.jsonl" % label)
    trace = outdir / ("reports_%s_trace.jsonl" % label)
    cmd = [
        PY,
        str(HERE / "n1_sensor.py"),
        "--url",
        args.gateway,
        "--nodes",
        ",".join(args.nodes),
        "--duration",
        str(args.duration),
        "--hz",
        str(args.hz),
        "--threshold",
        str(args.threshold),
        "--refractory",
        str(args.refractory),
        "--out",
        str(out),
        "--trace",
    ]
    sp = subprocess.Popen(cmd, cwd=str(HERE), creationflags=CREATE_NO_WINDOW)
    time.sleep(0.6)
    phase_start = time.monotonic()
    sends = []
    for ev in schedule:
        if ev["kind"] == "blank":
            continue
        target = phase_start + ev["t"]
        now = time.monotonic()
        if target > now:
            time.sleep(target - now)
        try:
            resp = http_json(
                "POST",
                args.field + "/perturb",
                {"baby": ev["node"], "delta": ev["delta"]},
                timeout=2.0,
            )
        except Exception as e:
            resp = {"error": str(e)}
        sends.append(
            {
                "t": round(time.monotonic() - phase_start, 4),
                "kind": ev["kind"],
                "node": ev["node"],
                "delta": ev["delta"],
                "resp": resp,
            }
        )
    try:
        sp.wait(timeout=args.duration + 8.0)
    except subprocess.TimeoutExpired:
        sp.terminate()
        try:
            sp.wait(timeout=3.0)
        except Exception:
            sp.kill()

    reports = []
    sensor_start_mono = None
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if row.get("event") == "started":
                sensor_start_mono = row.get("mono")
            else:
                reports.append(row)
    trace_rows = []
    if trace.exists():
        for line in trace.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                trace_rows.append(json.loads(line))
            except Exception:
                pass
    offset = 0.0
    if sensor_start_mono is not None:
        offset = phase_start - float(sensor_start_mono)
        for r in reports:
            r["t"] = round(float(r["t"]) - offset, 4)
        for r in trace_rows:
            if "t" in r:
                r["t"] = round(float(r["t"]) - offset, 4)
    return {
        "label": label,
        "open": bool(open_gate),
        "reports": reports,
        "trace": trace_rows,
        "sends": sends,
        "offset": round(offset, 4),
    }


def build_jumps(trace):
    """Return list of (t, node, d, rel) for every node-to-node jump."""
    jumps = []
    prev = {}
    for row in trace:
        if row.get("closed") or row.get("error"):
            prev = {}
            continue
        rels = row.get("rels") or {}
        t = float(row.get("t", 0.0))
        for node, rel in rels.items():
            if node in prev:
                d = wrap(float(rel) - float(prev[node]))
                jumps.append((t, node, d, float(rel)))
        prev = {k: float(v) for k, v in rels.items()}
    return jumps


def detect(jumps, t0, node, threshold, window_before=0.25, window_after=0.75):
    best = 0.0
    best_d = 0.0
    for t, n, d, _ in jumps:
        if n != node:
            continue
        if t0 - window_before <= t <= t0 + window_after:
            if abs(d) > best:
                best = abs(d)
                best_d = d
    return best, best_d


def roc(trace, schedule, thresholds):
    jumps = build_jumps(trace)
    rows = []
    for th in thresholds:
        target_hits = 0
        target_dir = 0
        for ev in schedule:
            if ev["kind"] != "target":
                continue
            mag, d = detect(jumps, ev["t"], ev["node"], th)
            if mag >= th:
                target_hits += 1
                if (d > 0) == (ev["delta"] > 0):
                    target_dir += 1
        dist_fa = 0
        for ev in schedule:
            if ev["kind"] != "distractor":
                continue
            mag, _ = detect(jumps, ev["t"], ev["node"], th)
            if mag >= th:
                dist_fa += 1
        blank_fa = 0
        for ev in schedule:
            if ev["kind"] != "blank":
                continue
            hit = False
            for node in {e["node"] for e in schedule}:
                mag, _ = detect(jumps, ev["t"], node, th)
                if mag >= th:
                    hit = True
                    break
            if hit:
                blank_fa += 1
        n_t = max(1, sum(1 for e in schedule if e["kind"] == "target"))
        n_d = max(1, sum(1 for e in schedule if e["kind"] == "distractor"))
        n_b = max(1, sum(1 for e in schedule if e["kind"] == "blank"))
        rows.append(
            {
                "threshold": th,
                "target_hit_rate": round(target_hits / n_t, 4),
                "target_dir_acc": round(target_dir / max(1, target_hits), 4),
                "distractor_fa_rate": round(dist_fa / n_d, 4),
                "blank_fa_rate": round(blank_fa / n_b, 4),
            }
        )
    return rows


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--field", default="http://127.0.0.1:8099")
    p.add_argument("--gateway", default="http://127.0.0.1:8100")
    p.add_argument("--nodes", default="小宝1,小宝2,小宝3,小宝4,小宝5")
    p.add_argument("--duration", type=float, default=60.0)
    p.add_argument("--n-targets", type=int, default=10)
    p.add_argument("--n-distractors", type=int, default=10)
    p.add_argument("--n-blanks", type=int, default=5)
    p.add_argument("--seed", type=int, default=20261212)
    p.add_argument("--hz", type=float, default=50.0)
    p.add_argument("--threshold", type=float, default=0.35)
    p.add_argument("--refractory", type=float, default=0.5)
    p.add_argument("--outdir", default="")
    args = p.parse_args()
    args.nodes = [x.strip() for x in args.nodes.split(",") if x.strip()]

    stamp = time.strftime("%Y%m%d_%H%M%S")
    outdir = (
        Path(args.outdir)
        if args.outdir
        else (Path(r"E:\SIQ_SiliconBase\n1_runs") / ("roc_" + stamp))
    )
    outdir.mkdir(parents=True, exist_ok=True)

    ensure_service(
        "field",
        [PY, str(Path(r"E:\SIQ_SiliconBase\field_m1\phase_bus.py")), "--port", "8099", "--k", "0.5", "--hz", "50"],
        Path(r"E:\SIQ_SiliconBase\field_m1"),
        args.field,
    )
    ensure_service(
        "gateway",
        [PY, str(HERE / "n1_gateway.py"), "--port", "8100", "--field", args.field],
        HERE,
        args.gateway,
    )

    schedule = make_schedule(
        args.seed,
        args.n_targets,
        args.n_distractors,
        args.n_blanks,
        args.duration,
        args.nodes,
    )
    sealed = outdir / "answers_sealed.json"
    sealed.write_text(
        json.dumps(
            {
                "protocol": "N1.2-ROC",
                "seed": args.seed,
                "nodes": args.nodes,
                "duration": args.duration,
                "events": schedule,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    open_phase = run_phase("open", args, schedule, True, outdir)
    closed_phase = run_phase("closed", args, schedule, False, outdir)
    thresholds = [0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50, 0.60]
    rows = roc(open_phase["trace"], schedule, thresholds)

    report = {
        "protocol": "N1.2-ROC",
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "params": vars(args),
        "schedule": schedule,
        "open_offset_s": open_phase["offset"],
        "closed_offset_s": closed_phase["offset"],
        "open_online_reports": len(open_phase["reports"]),
        "closed_online_reports": len(closed_phase["reports"]),
        "roc": rows,
        "notes": [
            "Targets ±0.9; distractors ±0.2; blanks no perturbation.",
            "Offline ROC re-thresholds the relative-phase trace; online S used 0.35.",
            "Software field and known node pool; not a human/biological field.",
        ],
    }
    (outdir / "n1_roc_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    md = [
        "# N1.2 噪声/干扰 ROC",
        "",
        "- 节点池：%s | 时长：%.1fs | 目标 %d / 干扰 %d / 空窗 %d | 种子 %d"
        % (
            ",".join(args.nodes),
            args.duration,
            args.n_targets,
            args.n_distractors,
            args.n_blanks,
            args.seed,
        ),
        "- 在线 S 报告：open %d / closed %d"
        % (len(open_phase["reports"]), len(closed_phase["reports"])),
        "",
        "| 阈值 | 目标命中 | 方向准确 | 干扰虚警 | 空窗虚警 |",
        "|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        md.append(
            "| %.2f | %.2f | %.2f | %.2f | %.2f |"
            % (
                r["threshold"],
                r["target_hit_rate"],
                r["target_dir_acc"],
                r["distractor_fa_rate"],
                r["blank_fa_rate"],
            )
        )
    md += [
        "",
        "判读：目标 ±0.9 应高于阈值；干扰 ±0.2 应低于阈值；空窗不应报。",
        "软件场/已知节点池，不是人体实证。",
    ]
    (outdir / "n1_roc_report.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print("N1.2 ROC | open reports=%d closed reports=%d offset=%.3fs"
          % (len(open_phase["reports"]), len(closed_phase["reports"]), open_phase["offset"]))
    print("thr  target_hit  dir  distractor_FA  blank_FA")
    for r in rows:
        print(
            "%.2f  %.2f        %.2f  %.2f           %.2f"
            % (
                r["threshold"],
                r["target_hit_rate"],
                r["target_dir_acc"],
                r["distractor_fa_rate"],
                r["blank_fa_rate"],
            )
        )
    print("outdir:", outdir)


if __name__ == "__main__":
    main()
