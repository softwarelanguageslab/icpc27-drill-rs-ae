"""Summarize and plot PRM libgit2 cache ablation results (IEEEtran style)."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_INPUT_DIR = REPO_ROOT / "paper_results" / "experiments" / "cache_ablation"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "results" / "cache_ablation"

RUN_ORDER = ["48t_off", "48t_4m", "48t_64m", "48t_def", "64t_off", "96t_off", "96t_def"]

CACHE_STYLE: dict[str, tuple[str, str, str]] = {
    "off": ("off", "#009E73", ""),
    "4": ("4 MiB", "#56B4E9", "//"),
    "64": ("64 MiB", "#E69F00", ".."),
    "default": ("default", "#D55E00", "xx"),
}


def _bytes_to_gib(val: object) -> float | None:
    if val is None or not isinstance(val, (int, float)):
        return None
    return float(val) / (1024**3)


def _fmt_gib(val: object) -> str:
    g = _bytes_to_gib(val)
    return "" if g is None else f"{g:.2f}"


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
            "xtick.labelsize": 6.0 if single_col else 7.2,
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


def _load_records(input_dir: Path) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    seen: set[str] = set()
    for rid in RUN_ORDER:
        p = input_dir / f"{rid}.json"
        if p.exists():
            records.append(json.loads(p.read_text(encoding="utf-8")))
            seen.add(rid)
    for p in sorted(input_dir.glob("*.json")):
        if p.stem not in seen:
            records.append(json.loads(p.read_text(encoding="utf-8")))
    return records


def _write_summaries(output_dir: Path, records: list[dict[str, object]]) -> None:
    if not records:
        return
    csv_path = output_dir / "summary.csv"
    fieldnames = [
        "run_id",
        "block",
        "rep",
        "workers",
        "cache_mib",
        "chunksize",
        "wall_s",
        "work_wall_s",
        "throughput_cps",
        "commits",
        "additions",
        "deletions",
        "parity_checked",
        "cgroup_memory_peak_gib",
        "peak_anon_gib",
        "peak_file_gib",
        "peak_slab_gib",
        "peak_pagetables_gib",
        "peak_pss_gib",
        "peak_pss_anon_gib",
        "max_worker_cached_mib",
        "iowait_pct",
        "perf_status",
        "perf_ipc",
        "perf_git_cache_pct",
        "perf_zlib_pct",
        "perf_llc_miss_rate",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for r in records:
            ms = r.get("peak_memory_stat") or {}
            wm = r.get("worker_memory") or {}
            ps = r.get("perf_summary") or {}
            writer.writerow(
                {
                    "run_id": r["run_id"],
                    "block": r["block"],
                    "rep": r["rep"],
                    "workers": r["workers"],
                    "cache_mib": r["cache_mib"],
                    "chunksize": r["chunksize"],
                    "wall_s": r["wall_s"],
                    "work_wall_s": r["work_wall_s"],
                    "throughput_cps": r["throughput_cps"],
                    "commits": r["commits"],
                    "additions": r["additions"],
                    "deletions": r["deletions"],
                    "parity_checked": r["parity_checked"],
                    "cgroup_memory_peak_gib": _fmt_gib(r.get("cgroup_memory_peak_bytes")),
                    "peak_anon_gib": _fmt_gib(ms.get("anon")),
                    "peak_file_gib": _fmt_gib(ms.get("file")),
                    "peak_slab_gib": _fmt_gib(ms.get("slab")),
                    "peak_pagetables_gib": _fmt_gib(ms.get("pagetables")),
                    "peak_pss_gib": _fmt_gib(r.get("peak_pss_bytes")),
                    "peak_pss_anon_gib": _fmt_gib(r.get("peak_pss_anon_bytes")),
                    "max_worker_cached_mib": round(wm.get("max_cached_current_bytes", 0) / (1024**2), 2),
                    "iowait_pct": r.get("iowait_pct"),
                    "perf_status": r.get("perf_status"),
                    "perf_ipc": ps.get("ipc"),
                    "perf_git_cache_pct": ps.get("git_cache_symbols_pct"),
                    "perf_zlib_pct": ps.get("zlib_inflate_symbols_pct"),
                    "perf_llc_miss_rate": ps.get("llc_load_miss_rate"),
                }
            )

    md_path = output_dir / "summary.md"
    lines = [
        "# cache_ablation Summary",
        "",
        "| Run ID | Block | Workers | Cache (MiB) | Wall (s) | Throughput (c/s) | cgroup Peak (GiB) | Anon Peak (GiB) | File Peak (GiB) | iowait (%) | perf IPC | git_cache (%) |",
        "| :--- | :---: | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in records:
        ms = r.get("peak_memory_stat") or {}
        ps = r.get("perf_summary") or {}
        lines.append(
            f"| `{r['run_id']}` | {r['block']} | {r['workers']} | `{r['cache_mib']}` | "
            f"{r['work_wall_s']:.1f} | {r['throughput_cps']:.1f} | "
            f"{_fmt_gib(r.get('cgroup_memory_peak_bytes'))} | "
            f"{_fmt_gib(ms.get('anon'))} | "
            f"{_fmt_gib(ms.get('file'))} | "
            f"{r.get('iowait_pct') if r.get('iowait_pct') is not None else '-'} | "
            f"{ps.get('ipc') if ps.get('ipc') is not None else '-'} | "
            f"{ps.get('git_cache_symbols_pct') if ps.get('git_cache_symbols_pct') is not None else '-'} |"
        )
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _plot(records: list[dict[str, object]], output_dir: Path, stem: str = "fig_cache_ablation") -> None:
    labels = [f"{r['workers']}w\n{r['cache_mib']}" for r in records]
    throughputs = [float(r["throughput_cps"]) for r in records]
    peaks_gib = [_bytes_to_gib(r.get("cgroup_memory_peak_bytes")) or 0.0 for r in records]
    colors: list[str] = []
    hatches: list[str] = []
    present_policies: list[str] = []
    for r in records:
        key = str(r["cache_mib"])
        _, col, hatch = CACHE_STYLE.get(key, (key, "#7F7F7F", ""))
        colors.append(col)
        hatches.append(hatch)
        if key not in present_policies:
            present_policies.append(key)

    xs = list(range(len(records)))
    # Vertical group separators when worker count changes
    dividers = [
        i - 0.5
        for i in range(1, len(records))
        if int(records[i]["workers"]) != int(records[i - 1]["workers"])
    ]

    for single_col in (False, True):
        _apply_ieee_style(single_col=single_col)
        if single_col:
            fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(3.5, 4.0), sharex=True)
            suffix = "_single_col"
        else:
            fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.16, 2.85))
            suffix = ""

        for ax, vals, ylabel, title in (
            (ax1, throughputs, "Throughput (commits / s)", "(a) Churn Throughput"),
            (ax2, peaks_gib, "Peak cgroup Memory (GiB)", "(b) Peak Memory"),
        ):
            bars = ax.bar(
                xs,
                vals,
                width=0.68,
                color=colors,
                edgecolor="#222222",
                linewidth=0.5,
            )
            for bar, hatch in zip(bars, hatches):
                if hatch:
                    bar.set_hatch(hatch)
            for d in dividers:
                ax.axvline(d, color="#888888", linestyle="--", linewidth=0.6, alpha=0.7)
            ax.set_ylabel(ylabel)
            ax.set_title(title)
            ax.set_xticks(xs)
            ax.set_xticklabels(labels)
            lo, hi = ax.get_ylim()
            ax.set_ylim(0, hi * 1.16)
            ax.grid(axis="y")

            fmt = "{:.0f}" if ax is ax1 else "{:.1f}"
            for bar, val in zip(bars, vals):
                ax.text(
                    bar.get_x() + bar.get_width() / 2.0,
                    val,
                    fmt.format(val),
                    ha="center",
                    va="bottom",
                    fontsize=5.0 if single_col else 6.0,
                )

        handles = [
            Patch(
                facecolor=CACHE_STYLE[k][1],
                edgecolor="#222222",
                linewidth=0.5,
                hatch=CACHE_STYLE[k][2],
                label=CACHE_STYLE[k][0],
            )
            for k in ("off", "4", "64", "default")
            if k in present_policies
        ]
        fig.legend(
            handles=handles,
            title="libgit2 cache",
            loc="lower center",
            ncol=len(handles),
            bbox_to_anchor=(0.5, -0.02 if not single_col else -0.01),
            title_fontsize=5.8 if single_col else 6.8,
        )
        fig.tight_layout(rect=(0, 0.08 if not single_col else 0.06, 1, 1))
        for ext in ("png", "svg", "pdf"):
            fig.savefig(output_dir / f"{stem}{suffix}.{ext}", dpi=300, bbox_inches="tight")
        plt.close(fig)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Summarize and plot PRM libgit2 cache ablation results."
    )
    parser.add_argument(
        "--input-dir",
        type=Path,
        default=DEFAULT_INPUT_DIR,
        help=f"Directory containing per-cell *.json files (default: {DEFAULT_INPUT_DIR}).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Directory for figures and summary.{ '{csv,md}' } (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--stem",
        default="fig_cache_ablation",
        help="Output figure filename stem (default: fig_cache_ablation).",
    )
    args = parser.parse_args()

    if not args.input_dir.exists():
        print(f"Error: input directory not found: {args.input_dir}", file=sys.stderr)
        return 1

    records = _load_records(args.input_dir)
    if not records:
        print(f"Error: no JSON result files found in {args.input_dir}", file=sys.stderr)
        return 1

    args.output_dir.mkdir(parents=True, exist_ok=True)
    _write_summaries(args.output_dir, records)
    _plot(records, args.output_dir, stem=args.stem)
    print(
        f"[plot_ablation] Wrote summary.{{csv,md}} and {args.stem}{{,_single_col}}.{{png,svg,pdf}} "
        f"to {args.output_dir} ({len(records)} runs)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
