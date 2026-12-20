# -*- coding: utf-8 -*-
"""
N3: public ECG secondary analysis (SciPy electrocardiogram, MIT-BIH-derived).

Pipeline:
  R-peaks -> RR -> HRV (LF/HF/RSA) -> EDR respiratory proxy
  -> 0.1 Hz RR-EDR coherence -> respiration-phase PAC on RR amplitude.

No respiration channel is bundled; EDR is used as a proxy and labelled.
No EEG, no behavioral gating, no movement onset in this dataset.
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import numpy as np
from scipy.datasets import electrocardiogram
from scipy.signal import butter, coherence, find_peaks, hilbert, sosfiltfilt, welch

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

OUT = Path(r"E:\SIQ_SiliconBase\n3_runs")
OUT.mkdir(parents=True, exist_ok=True)
FS = 360.0


def bandpass(x, lo, hi, fs=FS, order=4):
    sos = butter(order, [lo, hi], btype="bandpass", fs=fs, output="sos")
    return sosfiltfilt(sos, x)


def detect_rpeaks(x):
    y = bandpass(x, 5.0, 15.0)
    env = y * y
    w = max(1, int(0.12 * FS))
    env = np.convolve(env, np.ones(w) / w, mode="same")
    thr = np.percentile(env, 98)
    peaks, _ = find_peaks(env, distance=int(0.33 * FS), height=thr * 0.25)
    refined = []
    for p in peaks:
        a = max(0, p - int(0.06 * FS))
        b = min(len(x), p + int(0.06 * FS) + 1)
        refined.append(a + int(np.argmax(x[a:b])))
    return np.asarray(sorted(set(refined)), dtype=int)


def hrv_metrics(rr):
    rr = np.asarray(rr, dtype=float)
    if rr.size < 10:
        return {}
    mean_rr = float(np.mean(rr))
    sdnn = float(np.std(rr, ddof=1))
    rmssd = float(np.sqrt(np.mean(np.diff(rr) ** 2)))
    t = np.cumsum(rr)
    t = t - t[0]
    grid = np.arange(0, t[-1], 1.0 / 4.0)
    rr_i = np.interp(grid, t, rr)
    f, p = welch(rr_i, fs=4.0, nperseg=min(len(rr_i), 256))
    def power(lo, hi):
        m = (f >= lo) & (f < hi)
        return float(np.trapezoid(p[m], f[m])) if np.any(m) else 0.0
    total = power(0.04, 0.40)
    lf = power(0.04, 0.15)
    hf = power(0.15, 0.40)
    return {
        "n_rr": int(rr.size),
        "mean_rr_s": round(mean_rr, 4),
        "mean_hr_bpm": round(60.0 / mean_rr, 2),
        "sdnn_s": round(sdnn, 4),
        "rmssd_s": round(rmssd, 4),
        "lf_power": round(lf, 6),
        "hf_power": round(hf, 6),
        "lf_hf_ratio": round(lf / hf, 4) if hf > 0 else None,
        "rsa_hf_fraction": round(hf / total, 4) if total > 0 else None,
        "rr_grid": rr_i,
        "grid": grid,
    }


def edr_metrics(x, rpeaks, rr_grid, grid):
    amp = np.asarray([x[p] for p in rpeaks[1:]], dtype=float)
    if amp.size < 10:
        return {}
    t = np.cumsum(np.diff(rpeaks) / FS)
    t = np.concatenate([[0.0], t])
    t = t[: amp.size]
    edr = np.interp(grid, t, amp)
    # respiratory band on the EDR proxy
    sos = butter(4, [0.05, 0.5], btype="bandpass", fs=4.0, output="sos")
    edr_b = sosfiltfilt(sos, edr)
    f, cxy = coherence(rr_grid, edr_b, fs=4.0, nperseg=min(len(rr_grid), 256))
    m = (f >= 0.08) & (f <= 0.12)
    coh_01 = float(np.max(cxy[m])) if np.any(m) else 0.0
    # PAC: respiration phase (0.1-0.4 Hz) -> RR amplitude
    sos2 = butter(4, [0.10, 0.40], btype="bandpass", fs=4.0, output="sos")
    resp = sosfiltfilt(sos2, edr_b)
    phase = np.angle(hilbert(resp))
    bins = 18
    idx = ((phase + np.pi) / (2 * np.pi) * bins).astype(int) % bins
    means = np.array([np.mean(rr_grid[idx == b]) if np.any(idx == b) else np.nan for b in range(bins)])
    ok = ~np.isnan(means)
    if ok.sum() < 6:
        mi = None
    else:
        p = means[ok] / np.sum(means[ok])
        p = np.clip(p, 1e-12, None)
        h = -np.sum(p * np.log(p))
        mi = float((math.log(ok.sum()) - h) / math.log(ok.sum()))
    return {
        "edr_coherence_0p1": round(coh_01, 4),
        "resp_pac_mi": round(mi, 4) if mi is not None else None,
        "edr_rms": round(float(np.std(edr_b)), 6),
    }


def run_window(x, label):
    r = detect_rpeaks(x)
    if r.size < 15:
        return {"label": label, "error": "too_few_beats", "n_peaks": int(r.size)}
    rr = np.diff(r) / FS
    rr = rr[(rr > 0.30) & (rr < 2.0)]
    h = hrv_metrics(rr)
    if not h:
        return {"label": label, "error": "hrv_failed"}
    e = edr_metrics(x, r, h["rr_grid"], h["grid"])
    h.pop("rr_grid", None)
    h.pop("grid", None)
    return {"label": label, **h, **e}


def main():
    x = electrocardiogram()
    x = np.asarray(x, dtype=float)
    duration = len(x) / FS
    windows = []
    for k, (a, b) in enumerate([(0, 100), (100, 200), (200, 300)]):
        seg = x[int(a * FS): int(b * FS)]
        windows.append(run_window(seg, "w%d_%d-%ds" % (k + 1, a, b)))
    full = run_window(x, "full_0-%ds" % int(duration))
    result = {
        "source": "scipy.datasets.electrocardiogram (MIT-BIH-derived public ECG)",
        "fs": FS,
        "duration_s": round(duration, 2),
        "windows": windows,
        "full": full,
        "notes": [
            "EDR (ECG-derived respiration) is a proxy; no direct respiration channel.",
            "No EEG and no behavioral gating in this dataset; movement-onset regression not applicable.",
            "This is a secondary analysis of public data, not a new human experiment.",
        ],
    }
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out = OUT / ("n3_public_ecg_%s.json" % stamp)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print("N3 public ECG | fs=%.0f duration=%.1fs" % (FS, duration))
    print("window          nRR  HR     SDNN   RMSSD  LF/HF  RSA_HF  coh0.1  PAC_MI")
    for w in windows + [full]:
        if "error" in w:
            print("%-14s ERROR %s" % (w["label"], w["error"]))
            continue
        print(
            "%-14s %3d  %5.1f  %.4f %.4f %5.2f  %5.2f   %5.2f   %s"
            % (
                w["label"],
                w["n_rr"],
                w["mean_hr_bpm"],
                w["sdnn_s"],
                w["rmssd_s"],
                w["lf_hf_ratio"] if w["lf_hf_ratio"] is not None else float("nan"),
                w["rsa_hf_fraction"] if w["rsa_hf_fraction"] is not None else float("nan"),
                w["edr_coherence_0p1"],
                w["resp_pac_mi"] if w["resp_pac_mi"] is not None else "NA",
            )
        )
    print("JSON:", out)


if __name__ == "__main__":
    main()
