"""Unified, repo-agnostic walker script for comparing drill-rs, pydriller, and pyrepositoryminer.

Point this script at any Git repository to walk all commits reachable from HEAD
using all three tools and compare their commit counts, diff stats, and timings.

Usage:
    python -m experiments.synthetic_repos.walk_repo experiments/synthetic_repos/repos/linear_squash
    python -m experiments.synthetic_repos.walk_repo experiments/synthetic_repos/repos/two_parent_merges --verbose
    python -m experiments.synthetic_repos.walk_repo experiments/synthetic_repos/repos/octopus_merges --verbose
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

# Ensure the repository root is on sys.path so pyrepositoryminer worker
# processes can import ``experiments.synthetic_repos.walk_repo:ExperimentDiffStats`` even when
# invoked as ``python experiments/synthetic_repos/walk_repo.py <repo>``.
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from pyrepositoryminer.metrics.nativetree.main import NativeTreeMetric
from pyrepositoryminer.metrics.structs import Metric, NativeTreeMetricInput


@dataclass(frozen=True)
class CommitStats:
    """Per-commit diff statistics extracted by a walker."""

    oid: str
    files_changed: int
    additions: int
    deletions: int


@dataclass(frozen=True)
class WalkResult:
    """Aggregated walk output for one tool on one repository."""

    tool: str
    elapsed_s: float
    commit_count: int
    total_files_changed: int
    total_additions: int
    total_deletions: int
    per_commit: dict[str, CommitStats]


def _diff_stats_from_diff(diff: Any) -> tuple[int, int, int]:
    files_changed = 0
    additions = 0
    deletions = 0
    for patch in diff:
        if patch is None:
            continue
        delta = patch.delta
        if not (delta.new_file.path or delta.old_file.path):
            continue
        _, add, delete = patch.line_stats
        files_changed += 1
        additions += add
        deletions += delete
    return files_changed, additions, deletions


def _first_parent_diff_stats(tup: NativeTreeMetricInput) -> tuple[int, int, int]:
    tree = tup.tree.obj
    if tup.commit.parents:
        diff = tup.commit.parents[0].tree.obj.diff_to_tree(tree)
    else:
        diff = tree.diff_to_tree(swap=True)
    return _diff_stats_from_diff(diff)


def _all_parents_diff_stats(tup: NativeTreeMetricInput) -> tuple[int, int, int]:
    tree = tup.tree.obj
    diffs = (
        [p.tree.obj.diff_to_tree(tree) for p in tup.commit.parents]
        if tup.commit.parents
        else [tree.diff_to_tree(swap=True)]
    )
    tf = ta = td = 0
    for diff in diffs:
        f, a, d = _diff_stats_from_diff(diff)
        tf += f
        ta += a
        td += d
    return tf, ta, td


class ExperimentDiffStats(NativeTreeMetric):
    """Custom NativeTreeMetric for pyrepositoryminer extracting first-parent diff stats."""

    async def analyze(self, tup: NativeTreeMetricInput) -> Iterable[Metric]:
        return [Metric(self.name, _first_parent_diff_stats(tup), False)]


class ExperimentDiffStatsSkipMerges(NativeTreeMetric):
    """Custom NativeTreeMetric skipping diff computation on merge commits (>1 parent)."""

    async def analyze(self, tup: NativeTreeMetricInput) -> Iterable[Metric]:
        if len(tup.commit.parents) > 1:
            return [Metric(self.name, (0, 0, 0), False)]
        return [Metric(self.name, _first_parent_diff_stats(tup), False)]


class ExperimentDiffStatsAllParents(NativeTreeMetric):
    """Custom NativeTreeMetric summing diff stats across all parents on merge commits."""

    async def analyze(self, tup: NativeTreeMetricInput) -> Iterable[Metric]:
        return [Metric(self.name, _all_parents_diff_stats(tup), False)]


def walk_with_drill_rs(
    repo_path: Path, backend: str = "gix", skip_merges: bool = False
) -> WalkResult:
    """Walk all commits reachable from HEAD using ``drill_rs.walk_commits``."""
    import drill_rs

    start = time.perf_counter()
    commits = drill_rs.walk_commits(str(repo_path), backend=backend)  # type: ignore[arg-type]

    per_commit: dict[str, CommitStats] = {}
    total_files = 0
    total_adds = 0
    total_dels = 0
    mode = "skip" if skip_merges else "first_parent"
    for c in commits:
        stat = c.churn(on_merge=mode)
        per_commit[c.oid] = CommitStats(
            oid=c.oid,
            files_changed=stat.files_changed,
            additions=stat.additions,
            deletions=stat.deletions,
        )
        total_files += stat.files_changed
        total_adds += stat.additions
        total_dels += stat.deletions

    elapsed = time.perf_counter() - start
    return WalkResult(
        tool=f"drill-rs ({backend})",
        elapsed_s=elapsed,
        commit_count=len(per_commit),
        total_files_changed=total_files,
        total_additions=total_adds,
        total_deletions=total_dels,
        per_commit=per_commit,
    )


def walk_with_pydriller(repo_path: Path) -> WalkResult:
    """Walk all commits reachable from HEAD using ``pydriller.Repository``."""
    from pydriller import Repository

    start = time.perf_counter()
    per_commit: dict[str, CommitStats] = {}
    total_files = 0
    total_adds = 0
    total_dels = 0

    for commit in Repository(str(repo_path)).traverse_commits():
        files_changed = 0
        adds = 0
        dels = 0
        for mod in commit.modified_files:
            files_changed += 1
            adds += mod.added_lines
            dels += mod.deleted_lines

        per_commit[commit.hash] = CommitStats(
            oid=commit.hash,
            files_changed=files_changed,
            additions=adds,
            deletions=dels,
        )
        total_files += files_changed
        total_adds += adds
        total_dels += dels

    elapsed = time.perf_counter() - start
    return WalkResult(
        tool="pydriller",
        elapsed_s=elapsed,
        commit_count=len(per_commit),
        total_files_changed=total_files,
        total_additions=total_adds,
        total_deletions=total_dels,
        per_commit=per_commit,
    )


def walk_with_pyrepositoryminer(
    repo_path: Path, workers: int | None = None, skip_merges: bool = False
) -> WalkResult:
    """Walk all commits reachable from HEAD using ``pyrepositoryminer``."""
    import pygit2
    from pyrepositoryminer.analyze import worker
    from pyrepositoryminer.commands.analyze import make_pool
    from pyrepositoryminer.commands.utils.commits import generate_walkers, iter_distinct

    num_workers = workers if workers is not None else (os.cpu_count() or 1)
    start = time.perf_counter()

    repo = pygit2.Repository(str(repo_path))
    branch_names = [repo.head.shorthand]
    walkers = generate_walkers(repo, branch_names, False, pygit2.GIT_SORT_NONE)
    commit_ids = (str(c.id) for c in iter_distinct(c for w in walkers for c in w))

    per_commit: dict[str, CommitStats] = {}
    total_files = 0
    total_adds = 0
    total_dels = 0

    metric_cls = (
        "ExperimentDiffStatsSkipMerges" if skip_merges else "ExperimentDiffStats"
    )
    custom_metrics = [f"experiments.synthetic_repos.walk_repo:{metric_cls}"]
    with make_pool(num_workers, repo_path, [], custom_metrics) as pool:
        for raw_json in pool.imap(worker, commit_ids):
            if raw_json is None:
                continue
            payload: dict[str, Any] = json.loads(raw_json)
            oid = str(payload["id"])
            files, adds, dels = payload["metrics"][0]["value"]
            files_i, adds_i, dels_i = int(files), int(adds), int(dels)
            per_commit[oid] = CommitStats(
                oid=oid,
                files_changed=files_i,
                additions=adds_i,
                deletions=dels_i,
            )
            total_files += files_i
            total_adds += adds_i
            total_dels += dels_i

    elapsed = time.perf_counter() - start
    return WalkResult(
        tool=f"pyrepositoryminer (w={num_workers})",
        elapsed_s=elapsed,
        commit_count=len(per_commit),
        total_files_changed=total_files,
        total_additions=total_adds,
        total_deletions=total_dels,
        per_commit=per_commit,
    )


def _git_commit_metadata(repo_path: Path) -> list[tuple[str, int, str]]:
    """Return ``(oid, num_parents, subject)`` in topological order from HEAD."""
    out = subprocess.check_output(
        [
            "git",
            "-C",
            str(repo_path),
            "rev-list",
            "--topo-order",
            "--parents",
            "--format=%s",
            "HEAD",
        ],
        text=True,
    )
    rows: list[tuple[str, int, str]] = []
    lines = out.splitlines()
    # rev-list --parents --format=%s emits:
    # commit <oid> [<parent1> <parent2> ...]
    # <subject>
    i = 0
    while i < len(lines):
        header = lines[i]
        if header.startswith("commit "):
            parts = header.split()
            oid = parts[1]
            num_parents = len(parts) - 2
            subject = lines[i + 1] if i + 1 < len(lines) else ""
            rows.append((oid, num_parents, subject))
            i += 2
        else:
            i += 1
    return rows


def _print_summary(repo_path: Path, results: Sequence[WalkResult]) -> None:
    print(f"\n=== Repository: {repo_path} ===")
    header = f"{'Tool':<28} {'Commits':>8} {'Files':>8} {'+Lines':>9} {'-Lines':>9} {'Time (s)':>10}"
    print(header)
    print("-" * len(header))
    for r in results:
        print(
            f"{r.tool:<28} {r.commit_count:>8} {r.total_files_changed:>8} "
            f"{r.total_additions:>9} {r.total_deletions:>9} {r.elapsed_s:>10.4f}"
        )


def _print_verbose(repo_path: Path, results: Sequence[WalkResult]) -> None:
    meta = _git_commit_metadata(repo_path)
    print("\nPer-commit breakdown (topo order):")
    col_headers = " | ".join(f"{r.tool.split()[0]:<14}" for r in results)
    print(f"{'OID':<8} {'P':>2} | {col_headers} | Subject")
    print("-" * (16 + 17 * len(results) + 40))

    for oid, num_parents, subject in meta:
        cells: list[str] = []
        for r in results:
            st = r.per_commit.get(oid)
            if st is None:
                cells.append(f"{'MISSING':<14}")
            else:
                cells.append(
                    f"{st.files_changed}f +{st.additions}/-{st.deletions}".ljust(14)
                )
        marker = "*" if num_parents > 1 else " "
        print(
            f"{oid[:7]}{marker} {num_parents:>2} | {' | '.join(cells)} | {subject[:50]}"
        )


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Walk any Git repository with drill-rs, pydriller, and pyrepositoryminer.",
    )
    parser.add_argument(
        "repo_path",
        type=Path,
        help="Path to the Git repository to walk.",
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
        "--skip-merges",
        action="store_true",
        help="Skip diff stats on merge commits (>1 parent) in drill-rs and pyrepositoryminer.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print per-commit comparison across all three tools.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit results as JSON instead of formatted tables.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    repo_path = args.repo_path.resolve()
    if not (repo_path / ".git").exists() and not (repo_path / "HEAD").exists():
        print(
            f"Error: {repo_path} does not look like a Git repository.", file=sys.stderr
        )
        return 1

    results = [
        walk_with_drill_rs(
            repo_path, backend=args.backend, skip_merges=args.skip_merges
        ),
        walk_with_pydriller(repo_path),
        walk_with_pyrepositoryminer(
            repo_path, workers=args.workers, skip_merges=args.skip_merges
        ),
    ]

    if args.json:
        payload = {
            "repo_path": str(repo_path),
            "results": [
                {
                    "tool": r.tool,
                    "elapsed_s": r.elapsed_s,
                    "commit_count": r.commit_count,
                    "total_files_changed": r.total_files_changed,
                    "total_additions": r.total_additions,
                    "total_deletions": r.total_deletions,
                    "per_commit": {k: asdict(v) for k, v in r.per_commit.items()},
                }
                for r in results
            ],
        }
        print(json.dumps(payload, indent=2))
        return 0

    _print_summary(repo_path, results)
    if args.verbose:
        _print_verbose(repo_path, results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
