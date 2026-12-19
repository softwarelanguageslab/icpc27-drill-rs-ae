"""Generate all synthetic GitHub-style repositories for one or more seeds,
walk them across all tool/mode combinations from `experiments/dag_traversal`,
and accumulate all metrics into a CSV file.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import drill_rs
from experiments.synthetic_repos.generate_repos import generate_all

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_REPOS_DIR = BASE_DIR / "repos"
DEFAULT_CSV_PATH = BASE_DIR / "results" / "results.csv"


def _make_row(
    seed: int,
    repo_name: str,
    tool: str,
    mode: str,
    elapsed_s: float,
    commits: int,
    files_changed: int,
    additions: int,
    deletions: int,
) -> dict[str, object]:
    cps = commits / elapsed_s if elapsed_s > 0 else 0.0
    return {
        "seed": seed,
        "repo": repo_name,
        "tool": tool,
        "mode": mode,
        "elapsed_s": round(elapsed_s, 6),
        "commits": commits,
        "commits_per_s": round(cps, 2),
        "files_changed": files_changed,
        "additions": additions,
        "deletions": deletions,
        "total_churn": additions + deletions,
    }


def _run_pydriller(repo_path: Path, mode: str) -> tuple[float, int, int, int, int]:
    from pydriller import Repository

    t0 = time.perf_counter()
    commits = files_changed = adds = dels = 0
    for cm in Repository(str(repo_path), order="reverse").traverse_commits():
        commits += 1
        if mode == "insertions":
            adds += cm.insertions
            dels += cm.deletions
            files_changed += len(cm.modified_files)
        else:
            for m in cm.modified_files:
                files_changed += 1
                adds += m.added_lines
                dels += m.deleted_lines
    return time.perf_counter() - t0, commits, files_changed, adds, dels


def _run_git_cli(repo_path: Path, mode: str) -> tuple[float, int, int, int, int]:
    cmd = ["git", "-C", str(repo_path), "log"]
    if mode == "first_parent":
        cmd.extend(["-m", "--first-parent"])
    elif mode == "all_parents":
        cmd.append("-m")
    elif mode == "combined":
        cmd.append("--cc")
    elif mode == "remerge":
        cmd.append("--remerge-diff")
    cmd.extend(["--numstat", "--format=COMMIT:%H", "HEAD"])

    t0 = time.perf_counter()
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    dt = time.perf_counter() - t0
    seen_commits: set[str] = set()
    files_changed = adds = dels = 0
    for line in proc.stdout.splitlines():
        if line.startswith("COMMIT:"):
            seen_commits.add(line)
        elif line:
            parts = line.split("\t", 2)
            if len(parts) == 3:
                files_changed += 1
                if parts[0].isdigit():
                    adds += int(parts[0])
                if parts[1].isdigit():
                    dels += int(parts[1])
    return dt, len(seen_commits), files_changed, adds, dels


def _run_drill_rs(
    repo_path: Path,
    backend: str,
    tp_policy: str,
    on_merge: str,
) -> tuple[float, int, int, int, int]:
    t0 = time.perf_counter()
    commits = files_changed = adds = dels = 0
    for cm in drill_rs.iter_commits(
        str(repo_path),
        backend=backend,  # type: ignore[arg-type]
        track_renames=True,
        include_files=True,
        include_stats=True,
        traversal_policy=tp_policy,  # type: ignore[arg-type]
    ):
        st = cm.churn(on_merge=on_merge)  # type: ignore[arg-type]
        commits += 1
        files_changed += st.files_changed
        adds += st.additions
        dels += st.deletions
    return time.perf_counter() - t0, commits, files_changed, adds, dels


def _run_pyrepositoryminer(
    repo_path: Path,
    workers: int,
    simplify_fp: bool,
    metric_cls: str,
) -> tuple[float, int, int, int, int]:
    import pygit2
    from pyrepositoryminer.analyze import worker
    from pyrepositoryminer.commands.analyze import make_pool
    from pyrepositoryminer.commands.utils.commits import generate_walkers, iter_distinct

    t0 = time.perf_counter()
    repo = pygit2.Repository(str(repo_path))
    walkers = generate_walkers(repo, [repo.head.shorthand], simplify_fp, pygit2.GIT_SORT_TIME)
    ids = (str(cm.id) for cm in iter_distinct(cm for w in walkers for cm in w))
    commits = files_changed = adds = dels = 0
    with make_pool(
        workers,
        repo_path,
        [],
        [f"experiments.synthetic_repos.walk_repo:{metric_cls}"],
    ) as pool:
        for raw_json in pool.imap(worker, ids):
            if raw_json is None:
                continue
            payload: dict[str, Any] = json.loads(raw_json)
            f, a, d = payload["metrics"][0]["value"]
            commits += 1
            files_changed += int(f)
            adds += int(a)
            dels += int(d)
    return time.perf_counter() - t0, commits, files_changed, adds, dels


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run all dag_traversal tool/mode policies across synthetic repositories and save metrics to CSV."
    )
    parser.add_argument(
        "--seed",
        type=int,
        nargs="+",
        default=[42],
        help="One or more random seeds for repository generation (default: 42).",
    )
    parser.add_argument(
        "--backend",
        choices=("gix", "git2"),
        default="gix",
        help="Backend for drill-rs (default: gix).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Worker processes for pyrepositoryminer (default: os.cpu_count()).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_REPOS_DIR,
        help=f"Base directory for generated synthetic repos (default: {DEFAULT_REPOS_DIR}).",
    )
    parser.add_argument(
        "--csv",
        type=Path,
        default=DEFAULT_CSV_PATH,
        help=f"Output CSV path (default: {DEFAULT_CSV_PATH}).",
    )
    args = parser.parse_args()

    workers = args.workers if args.workers is not None else (os.cpu_count() or 1)
    rows: list[dict[str, object]] = []
    multi_seed = len(args.seed) > 1

    for seed in args.seed:
        seed_dir = args.output_dir / f"seed_{seed}" if multi_seed else args.output_dir
        print(f"[Synthetic] Generating repositories (seed={seed}) in {seed_dir} ...", flush=True)
        repos = generate_all(output_dir=seed_dir, seed=seed)

        for repo_name, repo_path in repos.items():
            print(f"[Synthetic] Walking {repo_name} (seed={seed}) ...", flush=True)

            runs: list[tuple[str, str, tuple[float, int, int, int, int]]] = [
                ("pydriller", "insertions", _run_pydriller(repo_path, "insertions")),
                ("pydriller", "modified_files", _run_pydriller(repo_path, "modified_files")),
                ("git-cli", "skip", _run_git_cli(repo_path, "skip")),
                ("git-cli", "first_parent", _run_git_cli(repo_path, "first_parent")),
                ("git-cli", "all_parents", _run_git_cli(repo_path, "all_parents")),
                ("git-cli", "combined", _run_git_cli(repo_path, "combined")),
                ("git-cli", "remerge", _run_git_cli(repo_path, "remerge")),
                (
                    "drill-rs",
                    f"{args.backend}, tp=first_parent, first_parent",
                    _run_drill_rs(repo_path, args.backend, "first_parent", "first_parent"),
                ),
                (
                    "drill-rs",
                    f"{args.backend}, first_parent",
                    _run_drill_rs(repo_path, args.backend, "full_dag", "first_parent"),
                ),
                (
                    "drill-rs",
                    f"{args.backend}, skip",
                    _run_drill_rs(repo_path, args.backend, "full_dag", "skip"),
                ),
                (
                    "drill-rs",
                    f"{args.backend}, net",
                    _run_drill_rs(repo_path, args.backend, "full_dag", "net"),
                ),
                (
                    "pyrepositoryminer",
                    "paper-default",
                    _run_pyrepositoryminer(repo_path, workers, True, "ExperimentDiffStats"),
                ),
                (
                    "pyrepositoryminer",
                    "full-dag, first_parent",
                    _run_pyrepositoryminer(repo_path, workers, False, "ExperimentDiffStats"),
                ),
                (
                    "pyrepositoryminer",
                    "full-dag, skip_merge",
                    _run_pyrepositoryminer(repo_path, workers, False, "ExperimentDiffStatsSkipMerges"),
                ),
                (
                    "pyrepositoryminer",
                    "full-dag, all_parents",
                    _run_pyrepositoryminer(repo_path, workers, False, "ExperimentDiffStatsAllParents"),
                ),
            ]

            for tool, mode, (dt, commits, files_ch, adds, dels) in runs:
                row = _make_row(seed, repo_name, tool, mode, dt, commits, files_ch, adds, dels)
                rows.append(row)
                print(
                    f"  - {tool} [{mode}]: {dt:.4f}s, commits={commits}, files={files_ch}, +{adds}/-{dels}",
                    flush=True,
                )

    args.csv.parent.mkdir(parents=True, exist_ok=True)
    with args.csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"[Synthetic] Saved {len(rows)} rows to {args.csv}.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
