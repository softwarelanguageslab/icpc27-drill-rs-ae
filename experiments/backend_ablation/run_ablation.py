"""Ablation benchmark comparing `drill-rs (gix)` vs. `drill-rs (git2 / libgit2)`
on pure tree traversal throughput across cached Git repositories.

Outputs raw per-run timings and summary statistics to `results/results.json`
and `results/results.csv`. Plotting is decoupled into `plot_ablation.py`.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import statistics
import subprocess
import time
from pathlib import Path

import drill_rs

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent.parent
DEFAULT_CACHE_DIR = REPO_ROOT / "reproduction_studies" / ".cache" / "repos"
DEFAULT_RESULTS_DIR = BASE_DIR / "results"
DEFAULT_REPOS = ["numpy", "pandas", "matplotlib", "tensorflow"]


def _git_head_sha(repo_path: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo_path), "rev-parse", "--verify", "HEAD^{commit}"],
        text=True,
    ).strip()


def _run_once(
    repo_path: Path,
    backend: str,
    mode: str,
    traversal_policy: str,
) -> tuple[float, int, int]:
    """Run one traversal pass and return `(elapsed_s, commit_count, file_entries)`."""
    include_files = mode == "tree_diff"
    include_stats = False

    t0 = time.perf_counter()
    commits = 0
    file_entries = 0
    for cm in drill_rs.iter_commits(
        str(repo_path),
        backend=backend,  # type: ignore[arg-type]
        track_renames=False,
        include_files=include_files,
        include_stats=include_stats,
        traversal_policy=traversal_policy,  # type: ignore[arg-type]
    ):
        commits += 1
        if include_files:
            file_entries += cm.num_files_changed
    elapsed_s = time.perf_counter() - t0
    return elapsed_s, commits, file_entries


def _summarize_runs(run_rows: list[dict[str, object]]) -> dict[str, object]:
    times = [float(r["elapsed_s"]) for r in run_rows]
    cps_vals = [float(r["commits_per_s"]) for r in run_rows]
    mean_s = statistics.mean(times)
    std_s = statistics.stdev(times) if len(times) > 1 else 0.0
    median_s = statistics.median(times)
    mean_cps = statistics.mean(cps_vals)
    std_cps = statistics.stdev(cps_vals) if len(cps_vals) > 1 else 0.0
    median_cps = statistics.median(cps_vals)
    return {
        "n_runs": len(run_rows),
        "commits": int(run_rows[0]["commits"]),
        "file_entries": int(run_rows[0]["file_entries"]),
        "mean_s": round(mean_s, 4),
        "std_s": round(std_s, 4),
        "median_s": round(median_s, 4),
        "min_s": round(min(times), 4),
        "max_s": round(max(times), 4),
        "mean_cps": round(mean_cps, 2),
        "std_cps": round(std_cps, 2),
        "median_cps": round(median_cps, 2),
    }


def _atomic_write_json(path: Path, payload: dict[str, object]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Benchmark drill-rs (gix) vs. drill-rs (libgit2) pure traversal throughput."
    )
    parser.add_argument(
        "--repos",
        nargs="+",
        default=DEFAULT_REPOS,
        help=f"Repository names under --cache-dir (default: {' '.join(DEFAULT_REPOS)}).",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help=f"Directory containing bare <repo>.git clones (default: {DEFAULT_CACHE_DIR}).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_RESULTS_DIR,
        help=f"Directory for results.json and results.csv (default: {DEFAULT_RESULTS_DIR}).",
    )
    parser.add_argument(
        "--mode",
        choices=("tree_diff", "commit_dag"),
        default="commit_dag",
        help=(
            "Traversal mode: 'commit_dag' (default; include_files=False, include_stats=False; "
            "pure commit-DAG metadata traversal with no tree/blob diffing) or 'tree_diff' "
            "(include_files=True, include_stats=False; tree-object diff without line stats)."
        ),
    )
    parser.add_argument(
        "--traversal-policy",
        choices=("full_dag", "first_parent"),
        default="full_dag",
        help="DAG traversal policy passed to drill_rs.iter_commits (default: full_dag).",
    )
    parser.add_argument(
        "--warmups",
        type=int,
        default=1,
        help="Number of warmup passes per (repo, backend) before timing (default: 1).",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=5,
        help="Number of timed runs per (repo, backend) (default: 5).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    backends = ("gix", "git2")
    raw_rows: list[dict[str, object]] = []
    summary_by_repo: dict[str, dict[str, object]] = {}

    for repo_name in args.repos:
        repo_path = args.cache_dir / f"{repo_name}.git"
        if not repo_path.exists():
            raise FileNotFoundError(f"Repository not found: {repo_path}")
        head_sha = _git_head_sha(repo_path)
        print(
            f"[ablation] repo={repo_name} head={head_sha[:12]} mode={args.mode} "
            f"policy={args.traversal_policy} warmups={args.warmups} runs={args.runs}",
            flush=True,
        )

        repo_summary: dict[str, object] = {
            "repo_path": str(repo_path),
            "head_sha": head_sha,
            "backends": {},
        }
        backends_summary: dict[str, object] = {}

        for backend in backends:
            for w in range(args.warmups):
                dt, commits, file_entries = _run_once(
                    repo_path, backend, args.mode, args.traversal_policy
                )
                print(
                    f"  [warmup {w + 1}/{args.warmups}] {backend}: "
                    f"{dt:.3f}s ({commits:,} commits, {file_entries:,} file entries)",
                    flush=True,
                )

            backend_rows: list[dict[str, object]] = []
            for r in range(args.runs):
                dt, commits, file_entries = _run_once(
                    repo_path, backend, args.mode, args.traversal_policy
                )
                cps = commits / dt if dt > 0 else 0.0
                row = {
                    "repo": repo_name,
                    "backend": backend,
                    "mode": args.mode,
                    "traversal_policy": args.traversal_policy,
                    "run": r + 1,
                    "commits": commits,
                    "file_entries": file_entries,
                    "elapsed_s": round(dt, 4),
                    "commits_per_s": round(cps, 2),
                }
                backend_rows.append(row)
                raw_rows.append(row)
                print(
                    f"  [run {r + 1}/{args.runs}] {backend}: "
                    f"{dt:.3f}s -> {cps:,.1f} commits/s",
                    flush=True,
                )

            backends_summary[backend] = _summarize_runs(backend_rows)

        gix_sum = backends_summary["gix"]
        git2_sum = backends_summary["git2"]
        assert isinstance(gix_sum, dict) and isinstance(git2_sum, dict)

        gix_commits = int(gix_sum["commits"])
        git2_commits = int(git2_sum["commits"])
        if gix_commits != git2_commits:
            raise RuntimeError(
                f"Commit count mismatch on {repo_name}: gix={gix_commits} vs git2={git2_commits}"
            )

        speedup_mean = float(gix_sum["mean_cps"]) / float(git2_sum["mean_cps"])
        speedup_median = float(gix_sum["median_cps"]) / float(git2_sum["median_cps"])
        repo_summary["backends"] = backends_summary
        repo_summary["gix_vs_git2_speedup_mean"] = round(speedup_mean, 3)
        repo_summary["gix_vs_git2_speedup_median"] = round(speedup_median, 3)
        summary_by_repo[repo_name] = repo_summary

        print(
            f"  [summary] {repo_name}: gix={gix_sum['mean_cps']:,.1f} cps "
            f"vs git2={git2_sum['mean_cps']:,.1f} cps "
            f"({speedup_mean:.2f}x mean, {speedup_median:.2f}x median)",
            flush=True,
        )

    csv_path = args.output_dir / "results.csv"
    fieldnames = [
        "repo",
        "backend",
        "mode",
        "traversal_policy",
        "run",
        "commits",
        "file_entries",
        "elapsed_s",
        "commits_per_s",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(raw_rows)

    json_path = args.output_dir / "results.json"
    payload: dict[str, object] = {
        "mode": args.mode,
        "traversal_policy": args.traversal_policy,
        "warmups": args.warmups,
        "runs": args.runs,
        "repos": list(args.repos),
        "summary": summary_by_repo,
        "raw_runs": raw_rows,
    }
    _atomic_write_json(json_path, payload)
    print(f"[ablation] Saved {json_path} and {csv_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
