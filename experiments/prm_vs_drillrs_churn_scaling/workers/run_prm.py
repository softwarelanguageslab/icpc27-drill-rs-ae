"""Isolated pyrepositoryminer child worker for full-DAG first-parent churn."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import pygit2
from pyrepositoryminer.analyze import worker
from pyrepositoryminer.commands.analyze import make_pool
from pyrepositoryminer.commands.utils.commits import generate_walkers, iter_distinct


def main() -> int:
    parser = argparse.ArgumentParser(description="Run pyrepositoryminer FirstParentChurn worker.")
    parser.add_argument("--repo", required=True, help="Path to Git repository.")
    parser.add_argument("--head", required=True, help="Expected 40-char HEAD commit SHA.")
    parser.add_argument("--threads", type=int, required=True, help="Worker process count.")
    args = parser.parse_args()

    t0 = time.perf_counter()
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
        False,  # simplify_first_parent = False (full DAG)
        pygit2.GIT_SORT_TOPOLOGICAL | pygit2.GIT_SORT_REVERSE,
    )
    commit_ids = iter_distinct(str(c.id) for w in walkers for c in w)

    commits = 0
    additions = 0
    deletions = 0
    with make_pool(args.threads, Path(args.repo), [], ["workers.prm_metrics:FirstParentChurn"]) as pool:
        for res in pool.imap(worker, commit_ids):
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

    work_wall_s = time.perf_counter() - t0
    print(
        json.dumps(
            {
                "commits": commits,
                "additions": additions,
                "deletions": deletions,
                "work_wall_s": round(work_wall_s, 6),
            }
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
