"""Compute full-history merge-type breakdown and proportions using `drill_rs`
and generate IEEEtran pie charts (based on `run_merge_pies.py`).
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import os
import sys
import time
from pathlib import Path

import drill_rs

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from experiments.common import common


def compute_merge_breakdown_drill(
    repo_path: Path,
    *,
    backend: str = "gix",
    threads: int = 96,
    chunk_size: int = 2000,
) -> dict[str, object]:
    """Compute full-history merge classification using `drill_rs`."""
    t0 = time.perf_counter()
    total = 0
    merges: list[drill_rs.CommitBridge] = []

    for commit in drill_rs.iter_commits(
        str(repo_path),
        backend=backend,
        include_files=False,
        include_stats=False,
    ):
        total += 1
        if commit.is_merge:
            merges.append(commit)

    t_iter = time.perf_counter() - t0
    print(
        f"  - Traversed {total:,} commits ({len(merges):,} merges) in {t_iter:.2f}s; "
        f"checking evil merges with {threads} threads ...",
        flush=True,
    )

    clean_2p = evil = octopus = 0
    done = 0
    t_evil_start = time.perf_counter()

    with ThreadPoolExecutor(max_workers=threads) as executor:
        for i in range(0, len(merges), chunk_size):
            batch = merges[i : i + chunk_size]
            is_evil_list = list(executor.map(lambda c: c.is_evil_merge, batch))
            for commit, is_evil in zip(batch, is_evil_list):
                if is_evil:
                    evil += 1
                elif commit.merge_type == "octopus":
                    octopus += 1
                else:
                    clean_2p += 1
            done += len(batch)
            if done % 10000 == 0 or done == len(merges):
                elapsed = time.perf_counter() - t_evil_start
                rate = done / elapsed if elapsed > 0 else 0.0
                print(
                    f"    [{done:,}/{len(merges):,}] elapsed={elapsed:.1f}s ({rate:.1f} merges/s) "
                    f"clean_2p={clean_2p:,} evil={evil:,} octopus={octopus:,}",
                    flush=True,
                )

    total_merges = clean_2p + evil + octopus
    elapsed_total = time.perf_counter() - t0

    def _pct(n: int) -> float:
        return round((100.0 * n / total_merges), 4) if total_merges > 0 else 0.0

    return {
        "total_commits": total,
        "total_merges": total_merges,
        "clean_2parent": clean_2p,
        "evil_merges": evil,
        "octopus_merges": octopus,
        "clean_2parent_pct": _pct(clean_2p),
        "evil_merges_pct": _pct(evil),
        "octopus_merges_pct": _pct(octopus),
        "elapsed_s": round(elapsed_total, 2),
    }


def main() -> int:
    default_output_dir = _REPO_ROOT / "results" / "merge_pies_drill"
    parser = argparse.ArgumentParser(
        description="Compute merge breakdown and proportions with drill-rs and plot pie charts."
    )
    parser.add_argument(
        "--repos",
        nargs="+",
        default=common.DEFAULT_REPOS,
        choices=sorted(common.REPO_URLS.keys()),
        help=f"Named repositories from REPO_URLS (default: {' '.join(common.DEFAULT_REPOS)}).",
    )
    parser.add_argument(
        "--repo-paths",
        nargs="+",
        type=Path,
        help="Optional paths to local Git repositories (overrides --repos).",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=min(96, os.cpu_count() or 32),
        help="Worker threads for parallel is_evil_merge checks.",
    )
    parser.add_argument(
        "--backend",
        default="gix",
        choices=["gix", "git2"],
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=default_output_dir,
        help=f"Output directory for merge_breakdown.csv and pie charts (default: {default_output_dir}).",
    )
    parser.add_argument(
        "--replot",
        action="store_true",
        help="Regenerate pie charts from existing merge_breakdown.csv.",
    )
    args = parser.parse_args()

    output_dir: Path = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "merge_breakdown.csv"
    json_path = output_dir / "merge_proportions.json"

    if args.replot:
        with csv_path.open("r", encoding="utf-8", newline="") as fh:
            merge_rows = list(csv.DictReader(fh))
        common.plot_merge_pies(merge_rows, output_dir)
        print("[Merge Pies] Re-plotted IEEEtran pie charts from saved breakdown.")
        return 0

    stage_root: Path | None = None
    merge_rows: list[dict[str, object]] = []
    try:
        if args.repo_paths:
            targets = [
                (common.repo_name_from_path(p.resolve()), p.resolve())
                for p in args.repo_paths
            ]
        else:
            stage_root, _ = common.stage_repos(args.repos, with_worktrees=False)
            targets = [(name, stage_root / f"{name}.git") for name in args.repos]

        for repo_name, repo_path in targets:
            print(f"[Merge Pies] Computing full-history merge breakdown for {repo_name} ({repo_path}) ...", flush=True)
            mb = compute_merge_breakdown_drill(
                repo_path,
                backend=args.backend,
                threads=args.threads,
            )
            row = {"repo": repo_name, **mb}
            merge_rows.append(row)
            print(
                f"  => {repo_name}: total_commits={mb['total_commits']:,}, total_merges={mb['total_merges']:,}, "
                f"clean_2parent={mb['clean_2parent']:,} ({mb['clean_2parent_pct']:.2f}%), "
                f"evil={mb['evil_merges']:,} ({mb['evil_merges_pct']:.2f}%), "
                f"octopus={mb['octopus_merges']:,} ({mb['octopus_merges_pct']:.2f}%)",
                flush=True,
            )
            common.write_csv(csv_path, merge_rows)
            json_path.write_text(json.dumps({"merge_breakdown": merge_rows}, indent=2), encoding="utf-8")
    finally:
        if stage_root is not None:
            print("[Merge Pies] Cleaning up staged repositories ...", flush=True)
            common.cleanup_stage(stage_root)

    common.plot_merge_pies(merge_rows, output_dir)
    print(f"[Merge Pies] Saved merge_breakdown.csv, merge_proportions.json, and pie charts to {output_dir}.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
