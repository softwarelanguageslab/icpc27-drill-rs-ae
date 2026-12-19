"""Summarize and plot multi-core churn scaling results (drill-rs vs. pyrepositoryminer)."""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


def _amdahl(n: np.ndarray, s: float) -> np.ndarray:
    return 1.0 / (s + (1.0 - s) / n)


def _fit_amdahl_speedup_space(th: np.ndarray, sp: np.ndarray) -> float:
    """Minimize sum((S_obs(N) - 1/(s + (1-s)/N))^2) over s in [0, 1] via golden-section search."""
    phi = (math.sqrt(5.0) - 1.0) / 2.0
    a, b = 0.0, 1.0
    c = b - phi * (b - a)
    d = a + phi * (b - a)

    def _sse(s: float) -> float:
        err = sp - _amdahl(th, s)
        return float(np.dot(err, err))

    fc, fd = _sse(c), _sse(d)
    for _ in range(80):
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - phi * (b - a)
            fc = _sse(c)
        else:
            a, c, fc = c, d, fd
            d = a + phi * (b - a)
            fd = _sse(d)
    return 0.5 * (a + b)


def _apply_ieee_style(single_col: bool = False) -> None:
    plt.rcParams.update(
        {
            "font.family": "serif",
            "font.serif": ["Times New Roman", "Times", "Nimbus Roman", "DejaVu Serif"],
            "mathtext.fontset": "stix",
            "font.size": 7.0 if single_col else 8.5,
            "axes.titlesize": 7.5 if single_col else 9.0,
            "axes.titleweight": "normal",
            "axes.labelsize": 7.0 if single_col else 8.5,
            "xtick.labelsize": 5.8 if single_col else 7.2,
            "ytick.labelsize": 6.5 if single_col else 7.5,
            "legend.fontsize": 5.6 if single_col else 6.8,
            "axes.linewidth": 0.7,
            "axes.edgecolor": "#222222",
            "axes.spines.top": False,
            "axes.spines.right": False,
            "xtick.direction": "in",
            "ytick.direction": "in",
            "xtick.major.width": 0.6,
            "ytick.major.width": 0.6,
            "xtick.major.size": 2.5 if single_col else 3.0,
            "ytick.major.size": 2.5 if single_col else 3.0,
            "grid.color": "#999999",
            "grid.linestyle": ":",
            "grid.linewidth": 0.5,
            "grid.alpha": 0.55,
            "legend.frameon": True,
            "legend.facecolor": "white",
            "legend.edgecolor": "#cccccc",
            "legend.framealpha": 0.9,
            "savefig.dpi": 300,
            "savefig.bbox": "tight",
            "savefig.pad_inches": 0.04,
            "pdf.fonttype": 42,
        }
    )


def _summarize(runs: list[dict[str, object]]) -> list[dict[str, object]]:
    measured = [r for r in runs if not r.get("is_warmup")]
    grouped: dict[tuple[str, int], list[dict[str, object]]] = {}
    for r in measured:
        grouped.setdefault((str(r["tool"]), int(r["threads"])), []).append(r)

    t1_by_tool: dict[str, float] = {}
    for (tool, th), grp in sorted(grouped.items()):
        ok = [float(r["work_wall_s"]) for r in grp if r.get("status") == "ok"]
        if th == 1 and ok:
            t1_by_tool[tool] = statistics.median(ok)

    summary_rows: list[dict[str, object]] = []
    for (tool, th), grp in sorted(grouped.items()):
        ok_rows = [r for r in grp if r.get("status") == "ok"]
        timeouts = sum(1 for r in grp if r.get("status") == "timeout")
        if ok_rows:
            ws = [float(r["work_wall_s"]) for r in ok_rows]
            cps = [float(r["throughput_cps"]) for r in ok_rows]
            med_w = statistics.median(ws)
            med_cps = statistics.median(cps)
            q1, q3 = np.percentile(ws, [25, 75])
            t1 = t1_by_tool.get(tool)
            sp = (t1 / med_w) if t1 else None
            eff = (sp / th) if sp is not None else None
            rss_vals = [
                int(r["peak_rss_total_kb"] if r.get("peak_rss_total_kb") is not None else r["peak_rss_single_proc_kb"])
                for r in ok_rows
            ]
            summary_rows.append(
                {
                    "tool": tool,
                    "threads": th,
                    "status": "ok",
                    "ok_runs": len(ok_rows),
                    "timeouts": timeouts,
                    "median_work_s": round(med_w, 4),
                    "iqr_work_s": round(float(q3 - q1), 4),
                    "mean_work_s": round(statistics.mean(ws), 4),
                    "stdev_work_s": round(statistics.stdev(ws) if len(ws) > 1 else 0.0, 4),
                    "median_cps": round(med_cps, 2),
                    "min_cps": round(min(cps), 2),
                    "max_cps": round(max(cps), 2),
                    "speedup": round(sp, 3) if sp is not None else None,
                    "efficiency": round(eff, 4) if eff is not None else None,
                    "median_peak_rss_kb": int(statistics.median(rss_vals)),
                    "min_peak_rss_kb": int(min(rss_vals)),
                    "max_peak_rss_kb": int(max(rss_vals)),
                }
            )
        else:
            summary_rows.append(
                {
                    "tool": tool,
                    "threads": th,
                    "status": "timeout",
                    "ok_runs": 0,
                    "timeouts": timeouts,
                    "median_work_s": None,
                    "iqr_work_s": None,
                    "mean_work_s": None,
                    "stdev_work_s": None,
                    "median_cps": None,
                    "min_cps": None,
                    "max_cps": None,
                    "speedup": None,
                    "efficiency": None,
                    "median_peak_rss_kb": None,
                    "min_peak_rss_kb": None,
                    "max_peak_rss_kb": None,
                }
            )
    return summary_rows


def _fit_amdahl_to_peak(rows: list[dict[str, object]]) -> tuple[float | None, int | None]:
    ok = [r for r in rows if r["status"] == "ok" and r["speedup"] is not None]
    if len(ok) < 2:
        return None, None
    th = np.array([int(r["threads"]) for r in ok], dtype=float)
    sp = np.array([float(r["speedup"]) for r in ok], dtype=float)
    peak_idx = int(np.argmax(sp))
    n_peak = int(th[peak_idx])
    mask = th <= n_peak
    if int(np.sum(mask)) < 2:
        return None, n_peak
    s_eff = _fit_amdahl_speedup_space(th[mask], sp[mask])
    return s_eff, n_peak


def _plot(summary_rows: list[dict[str, object]], out_dir: Path, stem: str) -> None:
    all_threads = sorted({int(r["threads"]) for r in summary_rows})
    styles = {
        "drill-rs": ("drill-rs (gix)", "#0072B2", "-o"),
        "prm": ("pyrepositoryminer (prm)", "#D55E00", "-s"),
    }

    for single_col in (False, True):
        _apply_ieee_style(single_col=single_col)
        suffix = "_single_col" if single_col else ""
        fig, (ax1, ax2) = (
            plt.subplots(2, 1, figsize=(3.5, 4.35), sharex=True)
            if single_col
            else plt.subplots(1, 2, figsize=(7.16, 2.95), sharex=True)
        )

        for tool in ("drill-rs", "prm"):
            sub = [r for r in summary_rows if r["tool"] == tool]
            if not sub:
                continue
            label, col, fmt = styles[tool]
            ok = [r for r in sub if r["status"] == "ok"]
            to = [r for r in sub if r["status"] == "timeout"]

            if ok:
                th_ok = [int(r["threads"]) for r in ok]
                cps_ok = [float(r["median_cps"]) for r in ok]
                cps_yerr = [
                    [float(r["median_cps"]) - float(r["min_cps"]) for r in ok],
                    [float(r["max_cps"]) - float(r["median_cps"]) for r in ok],
                ]
                ax1.errorbar(
                    th_ok,
                    cps_ok,
                    yerr=cps_yerr,
                    fmt=fmt,
                    color=col,
                    linewidth=1.2,
                    markersize=3.8 if single_col else 4.2,
                    capsize=2.5,
                    elinewidth=0.8,
                    capthick=0.8,
                    label=label,
                )

                ok_mem = [r for r in ok if r["median_peak_rss_kb"] is not None]
                mem_ok = [float(r["median_peak_rss_kb"]) / (1024.0 * 1024.0) for r in ok_mem]
                mem_yerr = [
                    [(float(r["median_peak_rss_kb"]) - float(r["min_peak_rss_kb"])) / (1024.0 * 1024.0) for r in ok_mem],
                    [(float(r["max_peak_rss_kb"]) - float(r["median_peak_rss_kb"])) / (1024.0 * 1024.0) for r in ok_mem],
                ]
                th_mem = [int(r["threads"]) for r in ok_mem]
                if mem_ok:
                    ax2.errorbar(
                        th_mem,
                        mem_ok,
                        yerr=mem_yerr,
                        fmt=fmt,
                        color=col,
                        linewidth=1.2,
                        markersize=3.8 if single_col else 4.2,
                        capsize=2.5,
                        elinewidth=0.8,
                        capthick=0.8,
                        label=f"{label} (peak {max(mem_ok):.1f} GiB)",
                    )

            for tr in to:
                t_val = int(tr["threads"])
                ax1.axvline(t_val, color=col, linestyle=":", alpha=0.55)
                ax1.text(t_val, ax1.get_ylim()[0] * 1.4, "T/O", color=col, fontsize=5.5, rotation=90, ha="right")

        for ax in (ax1, ax2):
            ax.set_xscale("log", base=2)
            ax.set_xticks(all_threads)
            ax.set_xticklabels([str(t) for t in all_threads])
            ax.grid(True, which="both")

        if single_col:
            ax2.set_xlabel("Threads / Workers (log2)")
        else:
            ax1.set_xlabel("Threads / Workers (log2)")
            ax2.set_xlabel("Threads / Workers (log2)")

        ax1.set_ylim(0, 1800)
        ax1.set_ylabel("Median Throughput (commits / s)")
        ax1.set_title("(a) Churn Throughput vs. Workers")
        ax1.legend(loc="best")

        ax2.set_ylim(0, 75)
        ax2.set_ylabel("Peak Memory (GiB)")
        ax2.set_title("(b) Peak Memory vs. Workers")
        ax2.legend(loc="best")

        fig.tight_layout()
        for ext in ("png", "svg", "pdf"):
            fig.savefig(out_dir / f"{stem}{suffix}.{ext}", dpi=300, bbox_inches="tight")
        plt.close(fig)


def main() -> int:
    parser = argparse.ArgumentParser(description="Plot scaling results from results.json.")
    parser.add_argument("--in", dest="in_path", required=True, type=Path, help="Input results.json path.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory (defaults to input parent).")
    parser.add_argument("--stem", default="fig1_churn_scaling", help="Output figure stem.")
    args = parser.parse_args()

    out_dir = args.out_dir or args.in_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    data = json.loads(args.in_path.read_text(encoding="utf-8"))
    summary_rows = _summarize(data["runs"])

    csv_path = out_dir / f"{args.stem}_summary.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(summary_rows[0].keys()))
        writer.writeheader()
        writer.writerows(summary_rows)

    _plot(summary_rows, out_dir, args.stem)
    print(f"[plot_scaling] Wrote {csv_path} and {args.stem}{{,_single_col}}.{{png,svg,pdf}}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
