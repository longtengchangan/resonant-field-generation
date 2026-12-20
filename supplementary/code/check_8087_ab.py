# -*- coding: utf-8 -*-
"""
Lightweight daily check for the 8087 randomized A/B (61-80).

Reads only the last 500 memories per baby and the last heartbeat line.
Outputs a compact JSON + table. Does NOT modify the experiment.
"""
from __future__ import annotations

import json
import re
import statistics
import sys
from collections import Counter, deque
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(r"E:\SIQ_SiliconBase")
LOGS = ROOT / "hermes_logs"
MEM = ROOT / "baby_memory"
CFG = ROOT / "beta_arm.json"
OUT = ROOT / "research_20261211" / "ab_8087_latest.json"


def norm(s: str) -> str:
    return re.sub(r"[，。！？、\s,\.\!\?]", "", s or "")


def arm_of(idx: int, segs):
    for s in segs:
        if int(s["from"]) <= idx <= int(s["to"]):
            return s["arm"]
    return "ctrl-peer"


def tail_mem(idx: int, n: int = 500):
    p = MEM / f"小宝{idx}.jsonl"
    if not p.exists():
        return None
    dq = deque(maxlen=n)
    total = 0
    last = None
    with p.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            said = r.get("said_clean") or r.get("said_raw") or ""
            if not said:
                continue
            total += 1
            dq.append(norm(said))
            last = r
    if not dq:
        return None
    c = Counter(dq)
    top, cnt = c.most_common(1)[0]
    return {
        "total": total,
        "recent_n": len(dq),
        "recent_top_share": round(100.0 * cnt / len(dq), 1),
        "recent_top_sentence": top[:60],
        "last_said": (last.get("said_clean") or last.get("said_raw") or "")[:80],
        "last_time": last.get("time"),
    }


def last_heart(idx: int):
    p = LOGS / f"sandheart_小宝{idx}.jsonl"
    if not p.exists():
        return {}
    try:
        with p.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 8192))
            lines = [l for l in f.read().decode("utf-8", "ignore").splitlines() if l.strip()]
        r = json.loads(lines[-1])
        return {
            "beta_arm": r.get("beta_arm"),
            "mem_form": r.get("mem_form"),
            "mem_used": r.get("mem_used"),
            "digests": len(r.get("digests_used") or []),
            "beat": r.get("beat"),
            "latency_ms": r.get("latency_ms"),
            "time": r.get("time"),
        }
    except Exception:
        return {}


def main():
    cfg = json.loads(CFG.read_text(encoding="utf-8"))
    segs = cfg.get("segments", [])
    rows = []
    for i in range(61, 81):
        arm = arm_of(i, segs)
        mem = tail_mem(i)
        hb = last_heart(i)
        rows.append({"idx": i, "arm": arm, "mem": mem or {}, "heart": hb})

    arms = {}
    for arm in ["b3-refine", "ctrl-peer"]:
        sub = [r for r in rows if r["arm"] == arm]
        if not sub:
            continue
        recent_shares = [r["mem"].get("recent_top_share", 0.0) for r in sub if r["mem"]]
        all_recent = Counter()
        for r in sub:
            # We did not keep the full recent strings; use per-baby share for mean/median.
            pass
        arms[arm] = {
            "n": len(sub),
            "recent_top_share_mean": round(sum(recent_shares) / len(recent_shares), 1) if recent_shares else 0.0,
            "recent_top_share_median": round(statistics.median(recent_shares), 1) if recent_shares else 0.0,
            "mem_used_mean": round(
                sum((r["heart"].get("mem_used") or 0) for r in sub) / len(sub), 2
            ),
            "digests_mean": round(
                sum((r["heart"].get("digests") or 0) for r in sub) / len(sub), 2
            ),
            "latency_mean": round(
                sum((r["heart"].get("latency_ms") or 0) for r in sub) / len(sub), 1
            ),
            "babies": [r["idx"] for r in sub],
        }

    result = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "phase": cfg.get("phase"),
        "seed": cfg.get("_seed"),
        "arms": arms,
        "rows": rows,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print("8087 A/B check ·", result["time"], "· phase", result["phase"])
    print("arm          n  recent_top_mean  recent_top_med  mem_used  digests  latency")
    for arm, a in arms.items():
        print(
            f"{arm:<12} {a['n']:>2}  {a['recent_top_share_mean']:>14.1f}  "
            f"{a['recent_top_share_median']:>14.1f}  {a['mem_used_mean']:>8.2f}  "
            f"{a['digests_mean']:>7.2f}  {a['latency_mean']:>7.1f}"
        )
    print("JSON:", OUT)


if __name__ == "__main__":
    main()
