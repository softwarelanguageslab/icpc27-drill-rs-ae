import argparse
import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt

try:
    from .common import (
        CONTENDER_SPECS,
        DEFAULT_OUTPUT,
        HESEDING_NUMBERS,
        ContenderSpec,
        summarize_runs,
    )
except ImportError:
    from common import (
        CONTENDER_SPECS,
        DEFAULT_OUTPUT,
        HESEDING_NUMBERS,
        ContenderSpec,
        summarize_runs,
    )

THIS_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = THIS_DIR / "figures"
DEFAULT_ABLATION_JSON = (
    THIS_DIR.parent.parent
    / "paper_results"
    / "experiments"
    / "backend_ablation"
    / "results.json"
)


def _merge_git2_from_ablation(
    results: dict[str, dict[str, dict[str, object]]], ablation_path: Path
) -> None:
    """Inject drill-rs (git2) runs from backend_ablation results.json when absent."""
    payload = json.loads(ablation_path.read_text(encoding="utf-8"))
    raw_by_repo: dict[str, list[float]] = {}
    for row in payload.get("raw_runs", []):
        if row.get("backend") == "git2":
            repo_key = f"{row['repo']}.git"
            raw_by_repo.setdefault(repo_key, []).append(float(row["commits_per_s"]))

    summary = payload.get("summary", {})
    for repo_key, repo_data in results.items():
        if "drill-rs (git2)" in repo_data:
            continue
        cps_list = raw_by_repo.get(repo_key)
        if cps_list:
            repo_data["drill-rs (git2)"] = {"cps": cps_list}
        else:
            repo_name = repo_key.removesuffix(".git")
            git2_sum = (
                summary.get(repo_name, {}).get("backends", {}).get("git2")
            )
            if isinstance(git2_sum, dict) and "median_cps" in git2_sum:
                repo_data["drill-rs (git2)"] = {
                    "median_cps": float(git2_sum["median_cps"])
                }

HESEDING_SPECS: list[ContenderSpec] = [
    ContenderSpec("pydriller", "PyDriller (Heseding '22)", "#7F7F7F", "//"),
    ContenderSpec("prm", "PRM (Heseding '22)", "#BDBDBD", ".."),
]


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
            "xtick.labelsize": 6.0 if single_col else 7.5,
            "ytick.labelsize": 6.5 if single_col else 7.5,
            "legend.fontsize": 5.8 if single_col else 7.0,
            "figure.titlesize": 8.0 if single_col else 9.5,
            "figure.titleweight": "bold",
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


def plot_histogram(
    results: dict[str, dict[str, dict[str, object]]], output_dir: Path
) -> list[Path]:
    repos = list(results.keys())
    repo_labels = [r.removesuffix(".git") for r in repos]
    xs = list(range(len(repos)))
    written: list[Path] = []
    output_dir.mkdir(parents=True, exist_ok=True)

    present_heseding = [
        spec
        for spec in HESEDING_SPECS
        if any(
            spec.key in HESEDING_NUMBERS.get(repo.removesuffix(".git"), {})
            for repo in repos
        )
    ]
    present_contenders = [
        spec
        for spec in CONTENDER_SPECS
        if any(spec.key in results[repo] for repo in repos)
    ]
    all_bars: list[tuple[ContenderSpec, bool]] = [
        (spec, True) for spec in present_heseding
    ] + [(spec, False) for spec in present_contenders]
    width = min(0.18, 0.78 / max(len(all_bars), 1))

    for single_col in (False, True):
        _apply_ieee_style(single_col=single_col)
        fig, ax = plt.subplots(figsize=(3.5, 2.65) if single_col else (7.16, 3.05))

        for idx, (spec, is_heseding) in enumerate(all_bars):
            offset = (idx - (len(all_bars) - 1) / 2.0) * width
            vals: list[float] = []
            errs: list[float] = []
            if is_heseding:
                for repo in repos:
                    ref_val = HESEDING_NUMBERS.get(repo.removesuffix(".git"), {}).get(
                        spec.key, 0
                    )
                    vals.append(ref_val / 1000.0)
            else:
                for repo in repos:
                    entry = results[repo].get(spec.key)
                    if entry is None:
                        vals.append(0.0)
                        errs.append(0.0)
                        continue
                    cps_list = entry.get("cps")
                    if isinstance(cps_list, list) and len(cps_list) > 0:
                        med_cps, std_cps = summarize_runs(
                            [float(x) for x in cps_list if isinstance(x, (int, float))]
                        )
                    else:
                        raw_med = entry.get("median_cps", 0.0)
                        med_cps = (
                            float(raw_med)
                            if isinstance(raw_med, (int, float))
                            else 0.0
                        )
                        std_cps = 0.0
                    vals.append(med_cps / 1000.0)
                    errs.append(std_cps / 1000.0)

            err_kwargs: dict[str, object] = (
                {}
                if is_heseding
                else {
                    "yerr": errs,
                    "capsize": 1.4 if single_col else 1.8,
                    "error_kw": {"elinewidth": 0.6, "capthick": 0.6},
                }
            )
            ax.bar(
                [x + offset for x in xs],
                vals,
                width,
                label=spec.label,
                color=spec.color,
                edgecolor="#222222",
                linewidth=0.4,
                hatch=spec.hatch,
                **err_kwargs,
            )

        ax.set_xticks(xs)
        ax.set_xticklabels(
            repo_labels,
            rotation=18 if single_col else 0,
            ha="right" if single_col else "center",
        )
        ax.set_ylabel("Throughput (k commits / s)")
        lo, hi = ax.get_ylim()
        ax.set_ylim(lo, hi * (1.34 if single_col else 1.20))
        ax.legend(ncol=2 if single_col else 4, loc="upper left")
        ax.grid(axis="y")
        fig.tight_layout()
        suffix = "_single_col" if single_col else ""
        for ext in ("png", "svg", "pdf"):
            out_path = output_dir / f"fig3_commit_iteration_throughput{suffix}.{ext}"
            fig.savefig(out_path, dpi=300, bbox_inches="tight")
            written.append(out_path)
        plt.close(fig)

    return written


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Plot Heseding Fig. 3 style throughput histogram from run.py JSON output"
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Path to the JSON output from run.py (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory to write the output figures (default: ./figures/)",
    )
    parser.add_argument(
        "--ablation-json",
        type=Path,
        default=DEFAULT_ABLATION_JSON,
        help=(
            "Optional backend_ablation results.json used to add the 'drill-rs (libgit2)' "
            f"series when absent from --input (default: {DEFAULT_ABLATION_JSON})"
        ),
    )
    args = parser.parse_args()

    payload = json.loads(args.input.read_text(encoding="utf-8"))
    results = payload.get("results", {})
    if not results:
        print(f"No results found in {args.input}", file=sys.stderr)
        return 1

    if args.ablation_json and args.ablation_json.exists():
        _merge_git2_from_ablation(results, args.ablation_json)

    written = plot_histogram(results, args.output_dir)
    for path in written:
        print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
