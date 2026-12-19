"""Plot IEEEtran bar charts comparing `drill-rs (gix)` vs. `drill-rs (libgit2)`
pure tree traversal throughput from `results/results.json`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_INPUT = BASE_DIR / "results" / "results.json"
DEFAULT_OUTPUT_DIR = BASE_DIR / "results"


def _apply_ieee_style(single_col: bool = False) -> None:
    plt.rcParams.update(
        {
            "font.family": "serif",
            "font.serif": ["Times New Roman", "Times", "Nimbus Roman", "DejaVu Serif"],
            "mathtext.fontset": "stix",
            "font.size": 7.0 if single_col else 8.5,
            "axes.titlesize": 7.5 if single_col else 9.0,
            "axes.labelsize": 7.0 if single_col else 8.5,
            "xtick.labelsize": 6.5 if single_col else 8.0,
            "ytick.labelsize": 6.5 if single_col else 8.0,
            "legend.fontsize": 6.0 if single_col else 7.5,
            "legend.frameon": True,
            "legend.facecolor": "white",
            "legend.edgecolor": "#cccccc",
            "legend.framealpha": 0.9,
            "axes.grid": False,
            "grid.linestyle": "--",
            "grid.linewidth": 0.5,
            "grid.alpha": 0.5,
            "savefig.dpi": 300,
            "savefig.bbox": "tight",
            "savefig.pad_inches": 0.04,
        }
    )


def plot_results(data: dict[str, object], output_dir: Path) -> None:
    repos = list(data["repos"])  # type: ignore[arg-type]
    summary = data["summary"]  # type: ignore[assignment]
    mode = str(data.get("mode", "tree_diff"))
    assert isinstance(summary, dict)

    gix_means = [float(summary[r]["backends"]["gix"]["mean_cps"]) for r in repos]
    gix_stds = [float(summary[r]["backends"]["gix"]["std_cps"]) for r in repos]
    git2_means = [float(summary[r]["backends"]["git2"]["mean_cps"]) for r in repos]
    git2_stds = [float(summary[r]["backends"]["git2"]["std_cps"]) for r in repos]
    speedups = [float(summary[r]["gix_vs_git2_speedup_mean"]) for r in repos]

    mode_label = "Pure Tree Traversal" if mode == "tree_diff" else "Pure Commit-DAG Traversal"
    x = np.arange(len(repos))
    width = 0.36

    for single_col in (False, True):
        _apply_ieee_style(single_col=single_col)
        figsize = (3.5, 2.4) if single_col else (7.16, 3.0)
        fig, ax = plt.subplots(figsize=figsize)

        bars_gix = ax.bar(
            x - width / 2,
            gix_means,
            width,
            yerr=gix_stds,
            capsize=2.5,
            label="drill-rs (gix)",
            color="#0072B2",
            edgecolor="#222222",
            linewidth=0.5,
            error_kw={"elinewidth": 0.7, "ecolor": "#222222"},
        )
        ax.bar(
            x + width / 2,
            git2_means,
            width,
            yerr=git2_stds,
            capsize=2.5,
            label="drill-rs (libgit2)",
            color="#D55E00",
            edgecolor="#222222",
            linewidth=0.5,
            error_kw={"elinewidth": 0.7, "ecolor": "#222222"},
        )

        # Annotate speedup ratio above each repo's gix bar.
        y_max = max(m + s for m, s in zip(gix_means + git2_means, gix_stds + git2_stds))
        for bar, spd in zip(bars_gix, speedups):
            h = bar.get_height()
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                h + y_max * 0.03,
                f"{spd:.2f}×",
                ha="center",
                va="bottom",
                fontsize=5.8 if single_col else 7.2,
                color="#0072B2",
                fontweight="bold",
            )

        ax.set_ylabel("Throughput (commits/s)")
        ax.set_title(f"{mode_label}: gix vs. libgit2")
        ax.set_xticks(x)
        ax.set_xticklabels(repos)
        ax.set_ylim(0, y_max * 1.18)
        ax.grid(axis="y", linestyle="--", linewidth=0.5, alpha=0.5)
        ax.set_axisbelow(True)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.legend(loc="upper right")

        fig.tight_layout()
        suffix = "_single_col" if single_col else ""
        for ext in ("png", "svg", "pdf"):
            fig.savefig(
                output_dir / f"fig_backend_ablation{suffix}.{ext}",
                dpi=300,
                bbox_inches="tight",
            )
        plt.close(fig)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Plot drill-rs (gix) vs. drill-rs (libgit2) ablation results."
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=DEFAULT_INPUT,
        help=f"Path to results.json (default: {DEFAULT_INPUT}).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Directory to save figure files (default: {DEFAULT_OUTPUT_DIR}).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    plot_results(data, args.output_dir)
    print(f"[plot] Saved figures to {args.output_dir}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
