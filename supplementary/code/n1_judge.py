# -*- coding: utf-8 -*-
"""
N1 judge J: pre-registers a sealed perturbation schedule, drives F, runs S in
open/closed phases, and compares reports against the sealed answers.

Minimal protocol:
  C0: random schedule + SHA256 seal (S never reads it)
  C1: open gate, S reports phase jumps; hit rate vs surrogate
  C2: closed gate, S reports must drop to baseline (self-generation check)

It does not modify beta_arm.json or the 8087 experiment.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIELD_SCRIPT = Path(r"E:\SIQ_SiliconBase\field_m1\phase_bus.py")
PY = sys.executable
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def http_json(method: str, url: str, data=None, timeout: float = 3.0):
    body = None
    headers = {}
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def wait_health(url: str, timeout: float = 12.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            return http_json("GET", url + "/health", timeout=1.5)
        except Exception:
            time.sleep(0.2)
    return None


def ensure_service(name: str, cmd: list[str], cwd: Path, health_url: str):
    h = wait_health(health_url, timeout=1.0)
    if h:
        return None, h
    p = subprocess.Popen(cmd, cwd=str(cwd), creationflags=CREATE_NO_WINDOW)
    h = wait_health(health_url, timeout=15.0)
    if not h:
        raise RuntimeError("%s did not become healthy: %s" % (name, health_url))
    return p, h


def make_schedule(seed: int, n: int, duration: float, nodes):
    rng = random.Random(seed)
    times = []
    while len(times) < n:
        t = rng.uniform(2.0, max(2.1, duration - 2.0))
        if all(abs(t - x) >= 1.2 for x in times):
            times.append(t)
    times.sort()
    events = []
    for t in times:
        delta = 0.9 if rng.random() < 0.5 else -0.9
        events.append(
            {
                "t": round(t, 4),
                "node": rng.choice(nodes),
                "delta": delta,
                "direction": 1 if delta > 0 else -1,
            }
        )
    return events


def run_phase(label: str, args, schedule, open_gate: bool, outdir: Path):
    http_json("POST", args.gateway + "/gate", {"open": bool(open_gate)})
    time.sleep(0.2)
    out = outdir / ("reports_%s.jsonl" % label)
    cmd = [
        PY,
        str(HERE / "n1_sensor.py"),
        "--url",
        args.gateway,
        "--name",
        args.name,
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
    phase_start_mono = time.monotonic()
    sends = []
    for ev in schedule:
        target = phase_start_mono + ev["t"]
        now = time.monotonic()
        if target > now:
            time.sleep(target - now)
        t_send = time.monotonic() - phase_start_mono
        try:
            resp = http_json(
                "POST",
                args.field + "/perturb",
                {"baby": ev["node"], "delta": ev["delta"]},
                timeout=2.0,
            )
        except Exception as e:
            resp = {"error": str(e)}
        sends.append({"t": round(t_send, 4), "delta": ev["delta"], "resp": resp})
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
            if line:
                try:
                    row = json.loads(line)
                    if row.get("event") == "started":
                        sensor_start_mono = row.get("mono")
                    else:
                        reports.append(row)
                except Exception:
                    pass
    offset = 0.0
    if sensor_start_mono is not None:
        offset = phase_start_mono - float(sensor_start_mono)
        for r in reports:
            try:
                r["t"] = round(float(r["t"]) - offset, 4)
            except Exception:
                pass
    return {
        "label": label,
        "open": bool(open_gate),
        "reports": reports,
        "sends": sends,
        "time_offset_s": round(offset, 4),
    }


def match(reports, schedule, tol: float):
    used = [False] * len(reports)
    time_hits = 0
    dir_hits = 0
    node_hits = 0
    matches = []
    for ev in schedule:
        best = None
        best_dt = None
        for i, r in enumerate(reports):
            if used[i]:
                continue
            dt = abs(float(r.get("t", 1e9)) - float(ev["t"]))
            if dt <= tol and (best_dt is None or dt < best_dt):
                best = i
                best_dt = dt
        if best is not None:
            used[best] = True
            time_hits += 1
            node_ok = str(reports[best].get("node", "")) == str(ev.get("node", ""))
            if node_ok:
                node_hits += 1
            dir_ok = int(reports[best].get("direction", 0)) == int(ev["direction"])
            if dir_ok:
                dir_hits += 1
            matches.append(
                {
                    "sched_t": ev["t"],
                    "report_t": reports[best].get("t"),
                    "dt": round(best_dt, 4),
                    "node_ok": node_ok,
                    "sched_node": ev.get("node"),
                    "report_node": reports[best].get("node"),
                    "direction_ok": dir_ok,
                    "strength": reports[best].get("strength"),
                }
            )
    false_alarms = [r for i, r in enumerate(reports) if not used[i]]
    n = max(1, len(schedule))
    return {
        "n_sched": len(schedule),
        "n_reports": len(reports),
        "time_hits": time_hits,
        "dir_hits": dir_hits,
        "node_hits": node_hits,
        "hit_rate": round(time_hits / n, 4),
        "dir_acc": round(dir_hits / time_hits, 4) if time_hits else 0.0,
        "node_acc": round(node_hits / time_hits, 4) if time_hits else 0.0,
        "false_alarms": len(false_alarms),
        "matches": matches,
        "false_alarm_reports": false_alarms[:10],
    }


def surrogate_p95(reports, n_events: int, duration: float, tol: float, nodes, n_sim: int = 500):
    rng = random.Random(20261211)
    rates = []
    for _ in range(n_sim):
        times = sorted(
            rng.uniform(2.0, max(2.1, duration - 2.0)) for _ in range(n_events)
        )
        sched = []
        for t in times:
            delta = 0.9 if rng.random() < 0.5 else -0.9
            sched.append(
                {
                    "t": round(t, 4),
                    "node": rng.choice(nodes),
                    "delta": delta,
                    "direction": 1 if delta > 0 else -1,
                }
            )
        m = match(reports, sched, tol)
        rates.append(m["hit_rate"])
    rates.sort()
    return round(rates[int(0.95 * (len(rates) - 1))], 4), round(
        sum(rates) / len(rates), 4
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--field", default="http://127.0.0.1:8099")
    p.add_argument("--gateway", default="http://127.0.0.1:8100")
    p.add_argument("--name", default="小宝1")
    p.add_argument("--nodes", default="", help="comma-separated blind node pool")
    p.add_argument("--duration", type=float, default=30.0)
    p.add_argument("--n-events", type=int, default=10)
    p.add_argument("--seed", type=int, default=20261211)
    p.add_argument("--hz", type=float, default=50.0)
    p.add_argument("--threshold", type=float, default=0.35)
    p.add_argument("--refractory", type=float, default=0.5)
    p.add_argument("--tol", type=float, default=0.5)
    p.add_argument("--outdir", default="")
    args = p.parse_args()
    args.nodes = [x.strip() for x in args.nodes.split(",") if x.strip()] or [args.name]

    stamp = time.strftime("%Y%m%d_%H%M%S")
    outdir = (
        Path(args.outdir)
        if args.outdir
        else (Path(r"E:\SIQ_SiliconBase\n1_runs") / stamp)
    )
    outdir.mkdir(parents=True, exist_ok=True)

    ensure_service(
        "field",
        [PY, str(FIELD_SCRIPT), "--port", "8099", "--k", "0.5", "--hz", "50"],
        FIELD_SCRIPT.parent,
        args.field,
    )
    ensure_service(
        "gateway",
        [PY, str(HERE / "n1_gateway.py"), "--port", "8100", "--field", args.field],
        HERE,
        args.gateway,
    )

    schedule = make_schedule(args.seed, args.n_events, args.duration, args.nodes)
    answers = {
        "protocol": "N1-C0-C2",
        "seed": args.seed,
        "name": args.name,
        "nodes": args.nodes,
        "duration": args.duration,
        "n_events": args.n_events,
        "events": schedule,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    sealed_path = outdir / "answers_sealed.json"
    sealed_bytes = json.dumps(answers, ensure_ascii=False, indent=2).encode("utf-8")
    sealed_path.write_bytes(sealed_bytes)
    seal = {
        "sha256": hashlib.sha256(sealed_bytes).hexdigest(),
        "created_at": answers["created_at"],
        "n_events": len(schedule),
    }
    (outdir / "seal.json").write_text(
        json.dumps(seal, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    open_phase = run_phase("open", args, schedule, True, outdir)
    closed_phase = run_phase("closed", args, schedule, False, outdir)

    open_m = match(open_phase["reports"], schedule, args.tol)
    closed_m = match(closed_phase["reports"], schedule, args.tol)
    p95, surrogate_mean = surrogate_p95(
        open_phase["reports"], len(schedule), args.duration, args.tol, args.nodes
    )

    c1_pass = (
        open_m["hit_rate"] > p95
        and open_m["hit_rate"] >= 0.60
        and open_m["dir_acc"] >= 0.70
        and open_m["node_acc"] >= 0.70
    )
    c2_pass = (
        closed_m["hit_rate"] <= max(p95, 0.10)
        and closed_m["false_alarms"] <= max(2, open_m["false_alarms"])
    )

    report = {
        "protocol": "N1 minimal",
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "params": vars(args),
        "seal": seal,
        "schedule": schedule,
        "open": {"summary": open_m, "sends": open_phase["sends"]},
        "closed": {"summary": closed_m, "sends": closed_phase["sends"]},
        "surrogate": {"p95_hit_rate": p95, "mean_hit_rate": surrogate_mean},
        "c1_pass": bool(c1_pass),
        "c2_pass": bool(c2_pass),
        "verdict": "PASS" if (c1_pass and c2_pass) else "FAIL",
    }
    (outdir / "n1_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    md = [
        "# N1 最小版报告",
        "",
        "- 时间：%s" % report["time"],
        "- 节点池：%s | 时长：%.1fs | 事件：%d | 阈值：%.2f | 容差：%.2fs"
        % (",".join(args.nodes), args.duration, args.n_events, args.threshold, args.tol),
        "- C0 封存 SHA256：`%s`" % seal["sha256"],
        "",
        "## 结果",
        "",
        "| 相位 | 命中率 | 方向准确率 | 节点准确率 | 报告数 | 虚警 |",
        "|---|---:|---:|---:|---:|---:|",
        "| open | %.2f | %.2f | %.2f | %d | %d |"
        % (
            open_m["hit_rate"],
            open_m["dir_acc"],
            open_m["node_acc"],
            open_m["n_reports"],
            open_m["false_alarms"],
        ),
        "| closed | %.2f | %.2f | %.2f | %d | %d |"
        % (
            closed_m["hit_rate"],
            closed_m["dir_acc"],
            closed_m["node_acc"],
            closed_m["n_reports"],
            closed_m["false_alarms"],
        ),
        "",
        "- 代理 95 分位：%.2f（均值 %.2f）" % (p95, surrogate_mean),
        "- C1（他者性命中）：%s" % ("PASS" if c1_pass else "FAIL"),
        "- C2（封闭后降到基线）：%s" % ("PASS" if c2_pass else "FAIL"),
        "",
        "## 判读",
        "",
        "C2 是硬闸门：封闭后 S 仍在报，就是自生成，不是感知。",
        "本轮结果：**%s**。" % report["verdict"],
    ]
    (outdir / "n1_report.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print(
        "N1 minimal | open hit=%.2f dir=%.2f node=%.2f FA=%d | closed hit=%.2f FA=%d | p95=%.2f"
        % (
            open_m["hit_rate"],
            open_m["dir_acc"],
            open_m["node_acc"],
            open_m["false_alarms"],
            closed_m["hit_rate"],
            closed_m["false_alarms"],
            p95,
        )
    )
    print("C1=%s C2=%s verdict=%s" % (c1_pass, c2_pass, report["verdict"]))
    print("outdir:", outdir)


if __name__ == "__main__":
    main()
