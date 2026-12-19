#!/usr/bin/env python3
"""RQ3: Full-history Linux kernel churn across traversal & merge policies."""
import argparse
import json
import os
import subprocess
import time
from pathlib import Path

os.environ.setdefault("RAYON_NUM_THREADS", "96")
import drill_rs  # noqa: E402

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_OUT = BASE_DIR / "results" / "rq3_linux_churn_policies.json"

POLICIES = [
    ("fp_walk__first_parent", "first_parent", "first_parent"),
    ("full_dag__skip",        "full_dag",     "skip"),
    ("full_dag__net",         "full_dag",     "net"),
]


def git_head_sha(repo: str) -> str:
    return subprocess.check_output(
        ["git", "-C", repo, "rev-parse", "--verify", "HEAD^{commit}"],
        text=True,
    ).strip()


def atomic_write(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n")
    os.replace(tmp, path)


def run_policy(repo: str, traversal: str, on_merge: str) -> dict:
    t0 = time.perf_counter()
    commits = adds = dels = 0

    for cm in drill_rs.iter_commits(
        repo,
        backend="gix",
        traversal_policy=traversal,
        track_renames=False,
        include_files=True,
        include_stats=True,
    ):
        st = cm.churn(on_merge=on_merge)
        commits += 1
        adds += st.additions
        dels += st.deletions

    wall_s = time.perf_counter() - t0
    return {
        "traversal_policy": traversal,
        "merge_policy": on_merge,
        "commits": commits,
        "additions": adds,
        "deletions": dels,
        "net_lines": adds - dels,
        "work_wall_s": round(wall_s, 3),
        "commits_per_s": round(commits / wall_s, 2) if wall_s > 0 else 0.0,
    }


def run_net_from_skip(repo: str, skip_res: dict, net_threads: int) -> dict:
    t0 = time.perf_counter()
    deltas = drill_rs.par_map(
        repo,
        lambda c: (st.additions, st.deletions)
        if (st := c.churn(on_merge="net")) and (st.additions or st.deletions)
        else None,
        include_files=False,
        include_stats=False,
        only_merges=True,
        skip_none=True,
        num_threads=net_threads,
    )
    merge_wall_s = time.perf_counter() - t0
    evil_adds = sum(a for a, _ in deltas)
    evil_dels = sum(d for _, d in deltas)

    commits = int(skip_res["commits"])
    adds = int(skip_res["additions"]) + evil_adds
    dels = int(skip_res["deletions"]) + evil_dels
    total_wall_s = float(skip_res["work_wall_s"]) + merge_wall_s
    return {
        "traversal_policy": "full_dag",
        "merge_policy": "net",
        "commits": commits,
        "additions": adds,
        "deletions": dels,
        "net_lines": adds - dels,
        "evil_merges": len(deltas),
        "evil_additions": evil_adds,
        "evil_deletions": evil_dels,
        "merge_net_wall_s": round(merge_wall_s, 3),
        "net_threads": net_threads,
        "work_wall_s": round(total_wall_s, 3),
        "commits_per_s": round(commits / total_wall_s, 2) if total_wall_s > 0 else 0.0,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--net-threads", type=int, default=48)
    args = ap.parse_args()

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    head_sha = git_head_sha(args.repo)

    data = json.loads(out_path.read_text()) if out_path.exists() else {
        "repo": args.repo,
        "head_sha": head_sha,
        "threads": int(os.environ["RAYON_NUM_THREADS"]),
        "policies": {},
    }
    assert data["head_sha"] == head_sha, "HEAD SHA mismatch on resume!"

    for key, traversal, on_merge in POLICIES:
        if key in data["policies"]:
            print(f"[skip] {key} already recorded", flush=True)
            continue
        print(f"[start] {key} (traversal={traversal}, merge={on_merge})", flush=True)
        if key == "full_dag__net":
            res = run_net_from_skip(args.repo, data["policies"]["full_dag__skip"], args.net_threads)
        else:
            res = run_policy(args.repo, traversal, on_merge)
        data["policies"][key] = res
        atomic_write(out_path, data)
        print(
            f"[done]  {key}: commits={res['commits']:,} "
            f"+{res['additions']:,}/-{res['deletions']:,} "
            f"wall={res['work_wall_s']}s",
            flush=True,
        )


if __name__ == "__main__":
    main()
