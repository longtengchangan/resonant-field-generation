# -*- coding: utf-8 -*-
"""
N1 C4 consumer: turns a valence/attention event into an action.

It does not decide whether the event is real; it only demonstrates that the
event changes downstream behavior (focus/priority), not merely a log line.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--in", dest="inp", default="n1_valence.jsonl")
    p.add_argument("--out", default="n1_consumer_actions.jsonl")
    p.add_argument("--duration", type=float, default=25.0)
    p.add_argument("--poll", type=float, default=0.1)
    args = p.parse_args()

    inp = Path(args.inp)
    out = Path(args.out)
    pos = 0
    actions = 0
    start = time.monotonic()
    with out.open("w", encoding="utf-8") as fh:
        while time.monotonic() - start < args.duration:
            if inp.exists():
                with inp.open("r", encoding="utf-8", errors="ignore") as f:
                    f.seek(pos)
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            row = json.loads(line)
                        except Exception:
                            continue
                        if float(row.get("priority", 0.0)) >= 0.5:
                            action = {
                                "t": row.get("t"),
                                "action": "focus",
                                "node": row.get("node"),
                                "priority": row.get("priority"),
                                "attention": row.get("attention"),
                            }
                            fh.write(json.dumps(action, ensure_ascii=False) + "\n")
                            fh.flush()
                            actions += 1
                    pos = f.tell()
            time.sleep(args.poll)
    print("n1_consumer done | actions=%d" % actions)


if __name__ == "__main__":
    main()
