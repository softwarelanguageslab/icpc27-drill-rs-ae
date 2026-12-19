"""Compute full-history merge-type breakdown solely with `drill_rs` and plot IEEEtran pie charts."""

from __future__ import annotations

import argparse
import csv
import json
import os
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

import drill_rs

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent.parent
DEFAULT_CACHE_DIR = REPO_ROOT / "reproduction_studies" / ".cache" / "repos"
DEFAULT_RESULTS_DIR = BASE_DIR / "results"
DEFAULT_REPOS = ["pandas", "numpy", "matplotlib", "tensorflow"]


def _apply_ieee_style(single_col: bool = False) -> None:
    plt.rcParams.update(
        {
            "font.family": "serif",
            "font.serif": ["Times New Roman", "Times", "Nimbus Roman", "DejaVu Serif"],
            "mathtext.fontset": "stix",
            "font.size": 7.0 if single_col else 8.5,
            "axes.titlesize": 7.5 if single_col else 9.0,
            "axes.titleweight": "normal",
            "legend.fontsize": 5.8 if single_col else 7.0,
            "legend.frameon": True,
            "legend.facecolor": "white",
            "legend.edgecolor": "#cccccc",
            "legend.framealpha": 0.9,
            "savefig.dpi": 300,
            "savefig.bbox": "tight",
            "savefig.pad_inches": 0.04,
        }
    )


def plot_merge_pies(merge_rows: list[dict[str, object]], output_dir: Path) -> None:
    categories = [
        ("clean_2parent", "Clean 2-parent (3-way)", "#56B4E9"),
        ("evil_merges", "Evil merges", "#D55E00"),
        ("octopus_merges", "Octopus merges (3+)", "#009E73"),
    ]
    n_repos = len(merge_rows)
    ncols = 2
    nrows = max(1, (n_repos + 1) // 2)

    for single_col in (False, True):
        _apply_ieee_style(single_col=single_col)
        fig, axes = plt.subplots(
            nrows,
            ncols,
            figsize=(3.5, 3.0) if single_col else (7.16, 4.4),
            squeeze=False,
        )
        for idx, row in enumerate(merge_rows):
            ax = axes[idx // ncols][idx % ncols]
            counts = [int(row[k]) for k, _, _ in categories]
            colors = [c for _, _, c in categories]
            total_merges = sum(counts)
            if total_merges == 0:
                ax.text(0.5, 0.5, "No merges", ha="center", va="center")
                ax.set_axis_off()
            else:
                ax.pie(
                    counts,
                    colors=colors,
                    autopct=lambda pct: f"{pct:.1f}%" if pct >= 1.5 else "",
                    startangle=90,
                    pctdistance=0.72,
                    wedgeprops={"edgecolor": "#222222", "linewidth": 0.5},
                    textprops={"fontsize": 5.5 if single_col else 7.5},
                )
            ax.set_title(f"{row['repo']} ({total_merges:,} merges)")

        for idx in range(n_repos, nrows * ncols):
            axes[idx // ncols][idx % ncols].set_axis_off()

        handles = [
            plt.Rectangle((0, 0), 1, 1, facecolor=col, edgecolor="#222222", linewidth=0.5)
            for _, _, col in categories
        ]
        labels = [lbl for _, lbl, _ in categories]
        fig.legend(handles, labels, loc="lower center", ncol=3, bbox_to_anchor=(0.5, -0.02))
        fig.tight_layout(rect=(0, 0.06, 1, 1))
        suffix = "_single_col" if single_col else ""
        for ext in ("png", "svg", "pdf"):
            fig.savefig(output_dir / f"fig2_merge_types_pie{suffix}.{ext}", dpi=300, bbox_inches="tight")
        plt.close(fig)


def compute_merge_breakdown_drill(
    repo_path: Path,
    *,
    backend: str = "gix",
    threads: int | None = None,
) -> dict[str, object]:
    """Compute full-history merge classification solely using `drill_rs`."""
    t0 = time.perf_counter()

    total_commits = sum(
        1
        for _ in drill_rs.iter_commits(
            str(repo_path),
            backend=backend,
            include_files=False,
            include_stats=False,
        )
    )
    t_iter = time.perf_counter() - t0

    t_merge0 = time.perf_counter()
    classifications = drill_rs.par_map(
        str(repo_path),
        lambda c: (bool(c.is_evil_merge), c.merge_type == "octopus"),
        backend=backend,
        include_files=False,
        include_stats=False,
        only_merges=True,
        num_threads=threads,
    )
    t_merges = time.perf_counter() - t_merge0

    clean_2p = evil = octopus = evil_octopus = 0
    for is_evil, is_octopus in classifications:
        if is_evil:
            evil += 1
            if is_octopus:
                evil_octopus += 1
        elif is_octopus:
            octopus += 1
        else:
            clean_2p += 1

    total_merges = len(classifications)
    elapsed_s = time.perf_counter() - t0

    def _pct(n: int) -> float:
        return round((100.0 * n / total_merges), 4) if total_merges > 0 else 0.0

    return {
        "total_commits": total_commits,
        "total_merges": total_merges,
        "clean_2parent": clean_2p,
        "evil_merges": evil,
        "octopus_merges": octopus,
        "evil_octopus": evil_octopus,
        "clean_2parent_pct": _pct(clean_2p),
        "evil_merges_pct": _pct(evil),
        "octopus_merges_pct": _pct(octopus),
        "iter_wall_s": round(t_iter, 3),
        "merge_wall_s": round(t_merges, 3),
        "elapsed_s": round(elapsed_s, 3),
    }


def _write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    if not rows:
        return
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compute full-history merge breakdown solely with drill_rs and plot pie charts."
    )
    parser.add_argument("--repos", nargs="+", default=DEFAULT_REPOS)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_RESULTS_DIR)
    parser.add_argument("--backend", default="gix", choices=["gix", "git2"])
    parser.add_argument("--threads", type=int, default=max(1, os.cpu_count() or 4))
    parser.add_argument("--replot", action="store_true")
    args = parser.parse_args()

    output_dir: Path = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "merge_breakdown.csv"
    json_path = output_dir / "merge_proportions.json"

    if args.replot:
        with csv_path.open("r", encoding="utf-8", newline="") as fh:
            merge_rows = list(csv.DictReader(fh))
        plot_merge_pies(merge_rows, output_dir)
        print(f"[Merge Pies] Re-plotted IEEEtran pie charts in {output_dir}.")
        return 0

    merge_rows: list[dict[str, object]] = []
    for repo_name in args.repos:
        repo_path = args.cache_dir / f"{repo_name}.git"
        if not repo_path.exists():
            raise FileNotFoundError(f"Cached repository not found: {repo_path}")
        print(f"[Merge Pies] Analyzing {repo_name} ({repo_path}, threads={args.threads}) ...", flush=True)
        mb = compute_merge_breakdown_drill(repo_path, backend=args.backend, threads=args.threads)
        row = {"repo": repo_name, **mb}
        merge_rows.append(row)
        print(
            f"  => {repo_name}: commits={mb['total_commits']:,}, merges={mb['total_merges']:,}, "
            f"clean_2p={mb['clean_2parent']:,} ({mb['clean_2parent_pct']:.2f}%), "
            f"evil={mb['evil_merges']:,} ({mb['evil_merges_pct']:.2f}%, evil_octopus={mb['evil_octopus']}), "
            f"octopus={mb['octopus_merges']:,} ({mb['octopus_merges_pct']:.2f}%), "
            f"elapsed={mb['elapsed_s']}s",
            flush=True,
        )
        _write_csv(csv_path, merge_rows)
        json_path.write_text(json.dumps({"merge_breakdown": merge_rows}, indent=2) + "\n", encoding="utf-8")

    plot_merge_pies(merge_rows, output_dir)
    print(f"[Merge Pies] Saved merge_breakdown.csv, merge_proportions.json, and pie charts to {output_dir}.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
