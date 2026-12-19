"""Shared repository staging, CSV writing, merge-breakdown computation, and IEEEtran plotting helpers
for `experiments/dag_traversal/`.
"""

from __future__ import annotations

import csv
import shutil
import subprocess
import tempfile
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent.parent
CACHE_DIR = REPO_ROOT / "reproduction_studies" / ".cache"
RESULTS_DIR = BASE_DIR / "results"
SHM_STAGE_DIR = Path("/dev/shm/dag_traversal")

REPO_URLS = {
    "numpy": "https://github.com/numpy/numpy.git",
    "matplotlib": "https://github.com/matplotlib/matplotlib.git",
    "pandas": "https://github.com/pandas-dev/pandas.git",
    "tensorflow": "https://github.com/tensorflow/tensorflow.git",
}
DEFAULT_REPOS = ["numpy", "matplotlib", "pandas", "tensorflow"]


def ensure_bare_repo(name: str, url: str) -> Path:
    repos_dir = CACHE_DIR / "repos"
    repos_dir.mkdir(parents=True, exist_ok=True)
    bare = repos_dir / f"{name}.git"
    if (bare / "HEAD").exists():
        return bare
    subprocess.run(["git", "clone", "--bare", url, str(bare)], check=True)
    return bare


def _alloc_stage_root() -> tuple[Path, bool]:
    shm_root = Path("/dev/shm")
    use_shm = shm_root.exists() and shutil.disk_usage(shm_root).free >= 3 * 1024**3
    if use_shm:
        shutil.rmtree(SHM_STAGE_DIR, ignore_errors=True)
        SHM_STAGE_DIR.mkdir(parents=True, exist_ok=True)
        return SHM_STAGE_DIR, True
    return Path(tempfile.mkdtemp(prefix="dag_traversal_")), False


def _clone_worktree(dst_bare: Path, dst_work: Path) -> None:
    subprocess.run(
        ["git", "clone", "--local", "--no-checkout", str(dst_bare), str(dst_work)],
        capture_output=True,
        text=True,
        check=True,
    )


def repo_name_from_path(repo_path: Path) -> str:
    return repo_path.name[:-4] if repo_path.name.endswith(".git") else repo_path.name


def stage_repos(names: list[str], *, with_worktrees: bool = True) -> tuple[Path, bool]:
    stage_root, use_shm = _alloc_stage_root()

    for idx, name in enumerate(names, start=1):
        print(f"[DAG Traversal] Staging repo {idx}/{len(names)}: {name} -> {stage_root} ...", flush=True)
        src_bare = ensure_bare_repo(name, REPO_URLS[name])
        dst_bare = stage_root / f"{name}.git"
        shutil.copytree(src_bare, dst_bare)
        if with_worktrees:
            _clone_worktree(dst_bare, stage_root / f"{name}_work")
    return stage_root, use_shm


def stage_local_repos(repo_paths: list[Path], *, with_worktrees: bool = True) -> tuple[Path, bool]:
    stage_root, use_shm = _alloc_stage_root()

    for idx, repo_path in enumerate(repo_paths, start=1):
        resolved = repo_path.resolve()
        if not (resolved / ".git").exists() and not (resolved / "HEAD").exists():
            raise FileNotFoundError(f"Repository path does not look like a Git repository: {resolved}")
        name = repo_name_from_path(resolved)
        print(f"[DAG Traversal] Staging local repo {idx}/{len(repo_paths)}: {name} ({resolved}) -> {stage_root} ...", flush=True)
        dst_bare = stage_root / f"{name}.git"
        subprocess.run(
            ["git", "clone", "--bare", "--no-hardlinks", str(resolved), str(dst_bare)],
            capture_output=True,
            text=True,
            check=True,
        )
        if with_worktrees:
            _clone_worktree(dst_bare, stage_root / f"{name}_work")
    return stage_root, use_shm


def cleanup_stage(stage_root: Path | None) -> None:
    if stage_root is not None:
        shutil.rmtree(stage_root, ignore_errors=True)
    shutil.rmtree(SHM_STAGE_DIR, ignore_errors=True)


def write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def apply_ieee_style(single_col: bool = False) -> None:
    plt.rcParams.update(
        {
            "font.family": "serif",
            "font.serif": ["Times New Roman", "Times", "Nimbus Roman", "DejaVu Serif"],
            "mathtext.fontset": "stix",
            "font.size": 7.0 if single_col else 8.5,
            "axes.titlesize": 7.5 if single_col else 9.0,
            "axes.labelsize": 7.0 if single_col else 8.5,
            "xtick.labelsize": 6.0 if single_col else 7.5,
            "ytick.labelsize": 6.5 if single_col else 7.5,
            "legend.fontsize": 5.2 if single_col else 6.6,
            "axes.linewidth": 0.7,
            "axes.edgecolor": "#222222",
            "axes.spines.top": False,
            "axes.spines.right": False,
            "xtick.direction": "in",
            "ytick.direction": "in",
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
        }
    )


def compute_merge_breakdown(bare: Path) -> dict[str, int]:
    """Un-timed full-history merge classification using `git log --merges --cc --raw`."""
    total_proc = subprocess.run(
        ["git", "-C", str(bare), "rev-list", "--count", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    total = int(total_proc.stdout.strip())

    proc = subprocess.run(
        ["git", "-C", str(bare), "log", "--merges", "--cc", "--raw", "--format=COMMIT:%H:%P", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    clean_2p = evil = octopus = 0
    cur_parents = 0
    cur_has_diff = False
    in_commit = False

    def _flush() -> None:
        nonlocal clean_2p, evil, octopus
        if not in_commit or cur_parents < 2:
            return
        if cur_has_diff:
            evil += 1
        elif cur_parents >= 3:
            octopus += 1
        else:
            clean_2p += 1

    for line in proc.stdout.splitlines():
        if line.startswith("COMMIT:"):
            _flush()
            _, _, parents_str = line.split(":", 2)
            cur_parents = len(parents_str.split())
            cur_has_diff = False
            in_commit = True
        elif line.strip():
            cur_has_diff = True
    _flush()

    return {
        "total_commits": total,
        "clean_2parent": clean_2p,
        "evil_merges": evil,
        "octopus_merges": octopus,
    }


def plot_merge_pies(merge_rows: list[dict[str, object]], output_dir: Path) -> None:
    categories = [
        ("clean_2parent", "Clean 2-parent (3-way)", "#56B4E9"),
        ("evil_merges", "Evil merges", "#D55E00"),
        ("octopus_merges", "Octopus merges (3+)", "#009E73"),
    ]
    n_repos = len(merge_rows)
    ncols = 2
    nrows = (n_repos + 1) // 2

    for single_col in (False, True):
        apply_ieee_style(single_col=single_col)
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


def plot_throughput(repos: list[str], rows: list[dict[str, object]], output_dir: Path) -> None:
    contenders = [
        ("pydriller", "PyDriller (stats)", "#D55E00", "//"),
        ("pydriller (modified_files)", "PyDriller (mod_files)", "#CC6677", "oo"),
        ("git-cli (skip)", "git-cli (skip)", "#882255", "--"),
        ("git-cli (first_parent)", "git-cli (first_parent)", "#AA4499", ".."),
        ("git-cli (combined)", "git-cli (combined)", "#332288", "xx"),
        ("drill-rs (gix, tp=first_parent, first_parent)", "drill-rs (gix, tp=first_parent)", "#228833", ".."),
        ("drill-rs (gix, first_parent)", "drill-rs (gix, first_parent)", "#009E73", ""),
        ("drill-rs (gix, skip)", "drill-rs (gix, skip)", "#117733", "++"),
        ("drill-rs (gix, net)", "drill-rs (gix, net)", "#44AA99", "\\\\"),
        ("pyrepositoryminer (paper-default)", "prm (default)", "#E69F00", ".."),
        ("pyrepositoryminer (full-dag, first_parent)", "prm (full-dag, first)", "#56B4E9", "//"),
        ("pyrepositoryminer (full-dag, skip_merge)", "prm (full-dag, skip)", "#0072B2", "xx"),
        ("pyrepositoryminer (full-dag, all_parents)", "prm (full-dag, all)", "#CC79A7", "\\\\"),
    ]
    xs = list(range(len(repos)))
    width = 0.062

    for single_col in (False, True):
        apply_ieee_style(single_col=single_col)
        fig, ax = plt.subplots(figsize=(3.5, 2.8) if single_col else (7.16, 3.2))
        for idx, (key, label, col, hatch) in enumerate(contenders):
            offset = (idx - (len(contenders) - 1) / 2.0) * width
            vals, errs = [], []
            for repo in repos:
                match = next(r for r in rows if r["repo"] == repo and r["contender"] == key)
                vals.append(float(match["commits_per_s"]))
                errs.append(float(match["commits_per_s_stdev"]))
            ax.bar(
                [x + offset for x in xs],
                vals,
                width,
                yerr=errs,
                capsize=1.0 if single_col else 1.3,
                error_kw={"elinewidth": 0.5, "capthick": 0.5},
                label=label,
                color=col,
                edgecolor="#222222",
                linewidth=0.35,
                hatch=hatch,
            )

        ax.set_xticks(xs)
        ax.set_xticklabels(repos, rotation=18 if single_col else 0, ha="right" if single_col else "center")
        ax.set_ylabel("Throughput (commits / s)")
        ax.set_yscale("log")
        lo, hi = ax.get_ylim()
        ax.set_ylim(lo, hi * (2.5 if single_col else 2.0))
        ax.legend(ncol=2 if single_col else 4, loc="upper left")
        ax.grid(axis="y")
        fig.tight_layout()
        suffix = "_single_col" if single_col else ""
        for ext in ("png", "svg", "pdf"):
            fig.savefig(output_dir / f"fig1_dag_traversal_throughput{suffix}.{ext}", dpi=300, bbox_inches="tight")
        plt.close(fig)
