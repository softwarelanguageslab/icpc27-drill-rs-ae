"""Per-cell PRM driver executed inside an ephemeral cgroup v2 scope."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from matrix import (  # noqa: E402
    DEFAULT_CHUNKSIZE,
    PARITY_BY_HEAD,
    configure_libgit2_cache,
    get_libgit2_cached_memory,
)


def _aggregate_worker_stats(stats_dir: Path, chunksize: int, cache_mib: str) -> dict[str, object]:
    workers: list[dict[str, object]] = []
    for path in sorted(stats_dir.glob("*.json")):
        try:
            workers.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue

    commits_list = [int(w.get("commits", 0)) for w in workers]
    elapsed_list = [float(w.get("elapsed_s", 0.0)) for w in workers]
    after_current = [
        int((w.get("cache_after") or {}).get("current_bytes", 0)) for w in workers
    ]
    after_allowed = [
        int((w.get("cache_after") or {}).get("allowed_bytes", 0)) for w in workers
    ]

    if cache_mib.strip().lower() == "off" and workers:
        for w in workers:
            cb = w.get("cache_before") or {}
            ca = w.get("cache_after") or {}
            if cb.get("current_bytes", 0) != 0 or cb.get("allowed_bytes", 0) != 0:
                raise AssertionError(f"Worker PID {w.get('pid')} had non-zero cache_before with cache=off: {cb}")
            if ca.get("current_bytes", 0) != 0 or ca.get("allowed_bytes", 0) != 0:
                raise AssertionError(f"Worker PID {w.get('pid')} had non-zero cache_after with cache=off: {ca}")

    return {
        "chunksize": chunksize,
        "worker_count_observed": len(workers),
        "commits_min": min(commits_list) if commits_list else 0,
        "commits_median": statistics.median(commits_list) if commits_list else 0,
        "commits_max": max(commits_list) if commits_list else 0,
        "elapsed_min_s": round(min(elapsed_list), 3) if elapsed_list else 0.0,
        "elapsed_median_s": round(statistics.median(elapsed_list), 3) if elapsed_list else 0.0,
        "elapsed_max_s": round(max(elapsed_list), 3) if elapsed_list else 0.0,
        "max_cached_current_bytes": max(after_current) if after_current else 0,
        "max_cached_allowed_bytes": max(after_allowed) if after_allowed else 0,
        "workers": workers,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one PRM libgit2 cache ablation cell.")
    parser.add_argument("--repo", required=True, help="Path to Git repository.")
    parser.add_argument("--head", required=True, help="Expected 40-char HEAD commit SHA.")
    parser.add_argument("--workers", type=int, required=True, help="Worker process count.")
    parser.add_argument("--cache-mib", default=os.environ.get("PRM_LIBGIT2_CACHE_MIB", "default"))
    parser.add_argument("--chunksize", type=int, default=DEFAULT_CHUNKSIZE)
    parser.add_argument("--out", required=True, help="Output JSON path for this run.")
    parser.add_argument("--ready-file", default="", help="Optional marker file written before post-pause.")
    parser.add_argument("--post-pause-s", type=float, default=1.0, help="Pause after pool.join() so cgroup peak is captured.")
    parser.add_argument("--skip-parity-check", action="store_true")
    args = parser.parse_args()

    t_wall0 = time.perf_counter()

    # Configure process-global libgit2 caching ONCE before importing/forking workers.
    os.environ["PRM_LIBGIT2_CACHE_MIB"] = args.cache_mib
    configure_libgit2_cache(args.cache_mib)
    parent_cache_before = get_libgit2_cached_memory()
    if args.cache_mib.strip().lower() == "off":
        if parent_cache_before["current_bytes"] != 0 or parent_cache_before["allowed_bytes"] != 0:
            raise AssertionError(f"Parent cache not disabled: {parent_cache_before}")

    import pygit2
    from pyrepositoryminer.analyze import worker
    from pyrepositoryminer.commands.analyze import make_pool
    from pyrepositoryminer.commands.utils.commits import generate_walkers, iter_distinct

    with tempfile.TemporaryDirectory(prefix="prm_worker_stats_") as stats_tmp:
        stats_dir = Path(stats_tmp)
        os.environ["PRM_WORKER_STATS_DIR"] = str(stats_dir)

        t_work0 = time.perf_counter()
        repo = pygit2.Repository(args.repo)
        if repo.head_is_detached:
            raise RuntimeError("Repository HEAD is detached; checkout a named branch.")
        head_sha = str(repo.head.target)
        if head_sha != args.head:
            raise RuntimeError(f"HEAD SHA mismatch: {head_sha} != {args.head}")
        branch_name = repo.head.shorthand

        walkers = generate_walkers(
            repo,
            [branch_name],
            False,  # full DAG (matches main sweep)
            pygit2.GIT_SORT_TOPOLOGICAL | pygit2.GIT_SORT_REVERSE,
        )
        commit_ids = iter_distinct(str(c.id) for w in walkers for c in w)

        commits = 0
        additions = 0
        deletions = 0
        with make_pool(args.workers, Path(args.repo), [], ["prm_ablation_metrics:FirstParentChurn"]) as pool:
            for res in pool.imap(worker, commit_ids, chunksize=args.chunksize):
                if res is None:
                    continue
                payload = json.loads(res)
                m_val = next(
                    m["value"] for m in payload["metrics"] if m["name"].lower() == "firstparentchurn"
                )
                a, d = m_val
                commits += 1
                additions += int(a)
                deletions += int(d)

        work_wall_s = time.perf_counter() - t_work0
        wall_s = time.perf_counter() - t_wall0
        parent_cache_after = get_libgit2_cached_memory()

        expected = PARITY_BY_HEAD.get(head_sha)
        parity_checked = False
        parity_warning = None
        if args.skip_parity_check:
            parity_warning = "Skipped via --skip-parity-check"
        elif expected is None:
            parity_warning = f"No parity reference registered for HEAD {head_sha}; skipping assertion"
        else:
            exp_c, exp_a, exp_d = expected
            if (commits, additions, deletions) != (exp_c, exp_a, exp_d):
                raise AssertionError(
                    f"Parity mismatch for {head_sha}: got ({commits}, {additions}, {deletions}) "
                    f"!= expected ({exp_c}, {exp_a}, {exp_d})"
                )
            parity_checked = True

        worker_meta = _aggregate_worker_stats(stats_dir, args.chunksize, args.cache_mib)

    result = {
        "repo": args.repo,
        "head_sha": head_sha,
        "workers": args.workers,
        "cache_mib": args.cache_mib,
        "chunksize": args.chunksize,
        "wall_s": round(wall_s, 6),
        "work_wall_s": round(work_wall_s, 6),
        "throughput_cps": round(commits / work_wall_s, 2) if work_wall_s > 0 else 0.0,
        "commits": commits,
        "additions": additions,
        "deletions": deletions,
        "parity_checked": parity_checked,
        "parity_warning": parity_warning,
        "parent_cache_before": parent_cache_before,
        "parent_cache_after": parent_cache_after,
        "worker_meta": worker_meta,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")

    if args.ready_file:
        Path(args.ready_file).write_text("done\n", encoding="utf-8")
    if args.post_pause_s > 0:
        time.sleep(args.post_pause_s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
