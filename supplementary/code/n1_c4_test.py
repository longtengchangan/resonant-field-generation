# -*- coding: utf-8 -*-
"""
N1 C4 minimal: event -> valence/attention -> consumer action.

Open: targets should produce reports + valence rows + consumer actions.
Closed: no field input -> no reports, no valence, no actions.
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import time
from pathlib import Path

from n1_judge import ensure_service, http_json

HERE = Path(__file__).resolve().parent
PY = sys.executable
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def make_schedule(seed, n, duration, nodes):
    rng = random.Random(seed)
    times = []
    while len(times) < n:
        t = rng.uniform(3.0, max(3.1, duration - 3.0))
        if all(abs(t - x) >= 1.5 for x in times):
            times.append(t)
    times.sort()
    return [
        {
            "t": round(t, 4),
            "node": rng.choice(nodes),
            "delta": 0.9 if rng.random() < 0.5 else -0.9,
        }
        for t in times
    ]


def run_phase(label, args, schedule, open_gate, outdir):
    http_json("POST", args.gateway + "/gate", {"open": bool(open_gate)})
    time.sleep(0.2)
    reports = outdir / ("reports_%s.jsonl" % label)
    valence = outdir / ("valence_%s.jsonl" % label)
    actions = outdir / ("actions_%s.jsonl" % label)
    consumer = subprocess.Popen(
        [
            PY,
            str(HERE / "n1_consumer.py"),
            "--in",
            str(valence),
            "--out",
            str(actions),
            "--duration",
            str(args.duration + 4.0),
        ],
        cwd=str(HERE),
        creationflags=CREATE_NO_WINDOW,
    )
    sensor = subprocess.Popen(
        [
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
            str(reports),
            "--valence-out",
            str(valence),
        ],
        cwd=str(HERE),
        creationflags=CREATE_NO_WINDOW,
    )
    time.sleep(0.6)
    phase_start = time.monotonic()
    for ev in schedule:
        target = phase_start + ev["t"]
        now = time.monotonic()
        if target > now:
            time.sleep(target - now)
        try:
            http_json(
                "POST",
                args.field + "/perturb",
                {"baby": ev["node"], "delta": ev["delta"]},
                timeout=2.0,
            )
        except Exception:
            pass
    try:
        sensor.wait(timeout=args.duration + 8.0)
    except subprocess.TimeoutExpired:
        sensor.terminate()
    try:
        consumer.wait(timeout=8.0)
    except subprocess.TimeoutExpired:
        consumer.terminate()

    def count(path):
        if not path.exists():
            return 0
        n = 0
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if row.get("event") == "started":
                continue
            n += 1
        return n

    return {
        "label": label,
        "open": bool(open_gate),
        "reports": count(reports),
        "valence": count(valence),
        "actions": count(actions),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--field", default="http://127.0.0.1:8099")
    p.add_argument("--gateway", default="http://127.0.0.1:8100")
    p.add_argument("--nodes", default="小宝1,小宝2,小宝3,小宝4,小宝5")
    p.add_argument("--duration", type=float, default=20.0)
    p.add_argument("--n-events", type=int, default=5)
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
        else (Path(r"E:\SIQ_SiliconBase\n1_runs") / ("c4_" + stamp))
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

    schedule = make_schedule(args.seed, args.n_events, args.duration, args.nodes)
    open_r = run_phase("open", args, schedule, True, outdir)
    closed_r = run_phase("closed", args, schedule, False, outdir)

    c4_pass = (
        open_r["reports"] >= args.n_events
        and open_r["valence"] >= args.n_events
        and open_r["actions"] >= args.n_events
        and closed_r["reports"] == 0
        and closed_r["valence"] == 0
        and closed_r["actions"] == 0
    )
    report = {
        "protocol": "N1-C4-minimal",
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "params": vars(args),
        "schedule": schedule,
        "open": open_r,
        "closed": closed_r,
        "c4_pass": bool(c4_pass),
    }
    (outdir / "n1_c4_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (outdir / "n1_c4_report.md").write_text(
        "\n".join(
            [
                "# N1 C4 minimal · 效价/注意绑定",
                "",
                "- 节点池：%s | 时长：%.1fs | 事件：%d"
                % (",".join(args.nodes), args.duration, args.n_events),
                "",
                "| 相位 | S 报告 | valence 行 | consumer 动作 |",
                "|---|---:|---:|---:|",
                "| open | %d | %d | %d |" % (open_r["reports"], open_r["valence"], open_r["actions"]),
                "| closed | %d | %d | %d |" % (closed_r["reports"], closed_r["valence"], closed_r["actions"]),
                "",
                "C4：%s" % ("PASS" if c4_pass else "FAIL"),
                "",
                "这是最小软件闭环：事件→valence/attention→consumer action；不是生物情绪。",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    print(
        "N1 C4 | open reports=%d valence=%d actions=%d | closed %d/%d/%d | C4=%s"
        % (
            open_r["reports"],
            open_r["valence"],
            open_r["actions"],
            closed_r["reports"],
            closed_r["valence"],
            closed_r["actions"],
            c4_pass,
        )
    )
    print("outdir:", outdir)


if __name__ == "__main__":
    main()
