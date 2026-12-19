"""Programmatic, seed-deterministic generator for synthetic GitHub-style Git repos.

Generates four repository topologies under ``experiments/synthetic_repos/repos/`` (by default):
1. ``linear_squash``: Linear history simulating GitHub squash-merged PRs.
2. ``two_parent_merges``: Non-fast-forward diamond history with 2-parent PR merges.
3. ``octopus_merges``: History with multi-parent (3+) octopus merge commits.
4. ``evil_merges``: History with 2-parent merge commits that introduce extra changes
   present in neither parent.
"""

from __future__ import annotations

import argparse
import io
import json
import random
import shutil
import subprocess
from pathlib import Path
from typing import Sequence

DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "repos"

_PR_PREFIXES = ("feat", "fix", "refactor", "perf", "docs", "chore", "test")
_COMPONENTS = ("auth", "parser", "api", "cache", "cli", "metrics", "storage", "config")


def _make_line(commit_idx: int, file_idx: int, line_idx: int) -> str:
    return f"c{commit_idx:04d}_f{file_idx:03d}_l{line_idx:04d} = {(commit_idx * 31 + line_idx) ^ file_idx}\n"


def _mutate_file_with_stats(
    lines: list[str],
    commit_idx: int,
    file_idx: int,
    rng: random.Random,
    min_lines: int = 5,
    max_lines: int = 25,
) -> tuple[list[str], int, int]:
    """Deterministically create or mutate a file's lines and return `(lines, add_count, del_count)`."""
    count = rng.randint(min_lines, max_lines)
    if not lines:
        return [_make_line(commit_idx, file_idx, i) for i in range(count)], count, 0

    updated = list(lines)
    del_count = min(len(updated) - 1, max(0, count // 3)) if len(updated) > 4 else 0
    if del_count > 0:
        start = rng.randint(0, len(updated) - del_count)
        del updated[start : start + del_count]

    add_count = max(1, count - del_count)
    insert_pos = rng.randint(0, len(updated))
    new_lines = [_make_line(commit_idx, file_idx, i) for i in range(add_count)]
    updated[insert_pos:insert_pos] = new_lines
    return updated, add_count, del_count


def _mutate_file(
    lines: list[str],
    commit_idx: int,
    file_idx: int,
    rng: random.Random,
    min_lines: int = 5,
    max_lines: int = 25,
) -> list[str]:
    """Deterministically create or mutate a file's lines."""
    updated, _, _ = _mutate_file_with_stats(lines, commit_idx, file_idx, rng, min_lines, max_lines)
    return updated


def _build_ground_truth(
    *,
    seed: int,
    total_commits: int,
    first_parent_commits: int,
    merges: int,
    octopus_merges: int,
    evil_merges: int,
    skip_adds: int,
    skip_dels: int,
    evil_adds: int,
    evil_dels: int,
    merge_p0_adds: int,
    merge_p0_dels: int,
    merge_all_adds: int,
    merge_all_dels: int,
    fp_walk_adds: int,
    fp_walk_dels: int,
) -> dict[str, object]:
    net_adds = skip_adds + evil_adds
    net_dels = skip_dels + evil_dels
    full_fp_adds = skip_adds + merge_p0_adds
    full_fp_dels = skip_dels + merge_p0_dels
    all_parents_adds = skip_adds + merge_all_adds
    all_parents_dels = skip_dels + merge_all_dels
    return {
        "seed": seed,
        "total_commits": total_commits,
        "first_parent_commits": first_parent_commits,
        "merges": merges,
        "octopus_merges": octopus_merges,
        "evil_merges": evil_merges,
        "policies": {
            "full_dag__skip": {
                "commits": total_commits,
                "additions": skip_adds,
                "deletions": skip_dels,
                "total_churn": skip_adds + skip_dels,
            },
            "evil_merge_delta": {
                "commits": evil_merges,
                "additions": evil_adds,
                "deletions": evil_dels,
                "total_churn": evil_adds + evil_dels,
            },
            "full_dag__net": {
                "commits": total_commits,
                "additions": net_adds,
                "deletions": net_dels,
                "total_churn": net_adds + net_dels,
            },
            "full_dag__first_parent": {
                "commits": total_commits,
                "additions": full_fp_adds,
                "deletions": full_fp_dels,
                "total_churn": full_fp_adds + full_fp_dels,
            },
            "full_dag__all_parents": {
                "commits": total_commits,
                "additions": all_parents_adds,
                "deletions": all_parents_dels,
                "total_churn": all_parents_adds + all_parents_dels,
            },
            "fp_walk__first_parent": {
                "commits": first_parent_commits,
                "additions": fp_walk_adds,
                "deletions": fp_walk_dels,
                "total_churn": fp_walk_adds + fp_walk_dels,
            },
        },
    }


def _write_commit(
    stream: io.BufferedWriter,
    *,
    ref: str,
    mark: int,
    timestamp: int,
    message: str,
    parents: Sequence[int],
    files: Sequence[tuple[str, bytes]],
) -> None:
    """Emit a ``git fast-import`` commit with 0, 1, 2, or N (octopus) parents."""
    msg_bytes = message.encode("utf-8")
    header = (
        f"commit {ref}\n"
        f"mark :{mark}\n"
        f"author Experiment Bot <bot@example.com> {timestamp} +0000\n"
        f"committer Experiment Bot <bot@example.com> {timestamp} +0000\n"
        f"data {len(msg_bytes)}\n"
    ).encode("utf-8")
    stream.write(header)
    stream.write(msg_bytes)

    if parents:
        stream.write(f"from :{parents[0]}\n".encode("utf-8"))
        for merge_parent in parents[1:]:
            stream.write(f"merge :{merge_parent}\n".encode("utf-8"))

    for rel_path, content in files:
        stream.write(f"M 100644 inline {rel_path}\ndata {len(content)}\n".encode("utf-8"))
        stream.write(content)
    stream.write(b"\n")


def _init_repo_from_stream(repo_dir: Path, payload: bytes) -> None:
    """Initialize a fresh Git repo at ``repo_dir`` and import ``payload``."""
    if repo_dir.exists():
        shutil.rmtree(repo_dir)
    repo_dir.mkdir(parents=True, exist_ok=True)

    subprocess.run(
        ["git", "init", "-b", "main", "-q", str(repo_dir)],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Experiment Bot"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "bot@example.com"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "fast-import", "--quiet"],
        input=payload,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "checkout", "-q", "main"],
        check=True,
    )


def _generate_linear_squash(
    repo_dir: Path,
    *,
    seed: int,
    num_prs: int,
) -> dict[str, object]:
    """Generate a linear history simulating GitHub squash-based PRs."""
    rng = random.Random(seed)
    buf = io.BytesIO()
    stream = io.BufferedWriter(buf)

    num_files = 16
    file_paths = [f"src/{_COMPONENTS[i % len(_COMPONENTS)]}/mod_{i:02d}.py" for i in range(num_files)]
    file_state: dict[int, list[str]] = {}
    base_ts = 1_700_000_000
    mark = 1
    total_adds = total_dels = 0

    # Initial commit
    init_files = []
    for fidx in range(3):
        lines, add_c, del_c = _mutate_file_with_stats([], mark, fidx, rng)
        total_adds += add_c
        total_dels += del_c
        file_state[fidx] = lines
        init_files.append((file_paths[fidx], "".join(lines).encode("utf-8")))

    _write_commit(
        stream,
        ref="refs/heads/main",
        mark=mark,
        timestamp=base_ts,
        message="chore: initial repository setup\n",
        parents=[],
        files=init_files,
    )

    for pr_num in range(1, num_prs + 1):
        prev_mark = mark
        mark += 1
        touched = rng.sample(range(num_files), k=rng.randint(1, 4))
        payload = []
        for fidx in touched:
            lines, add_c, del_c = _mutate_file_with_stats(file_state.get(fidx, []), mark, fidx, rng)
            total_adds += add_c
            total_dels += del_c
            file_state[fidx] = lines
            payload.append((file_paths[fidx], "".join(lines).encode("utf-8")))

        prefix = rng.choice(_PR_PREFIXES)
        comp = rng.choice(_COMPONENTS)
        _write_commit(
            stream,
            ref="refs/heads/main",
            mark=mark,
            timestamp=base_ts + mark * 3600,
            message=f"{prefix}: update {comp} module (#{pr_num})\n",
            parents=[prev_mark],
            files=payload,
        )

    stream.flush()
    _init_repo_from_stream(repo_dir, buf.getvalue())
    return _build_ground_truth(
        seed=seed,
        total_commits=mark,
        first_parent_commits=mark,
        merges=0,
        octopus_merges=0,
        evil_merges=0,
        skip_adds=total_adds,
        skip_dels=total_dels,
        evil_adds=0,
        evil_dels=0,
        merge_p0_adds=0,
        merge_p0_dels=0,
        merge_all_adds=0,
        merge_all_dels=0,
        fp_walk_adds=total_adds,
        fp_walk_dels=total_dels,
    )


def _generate_two_parent_merges(
    repo_dir: Path,
    *,
    seed: int,
    num_prs: int,
) -> dict[str, object]:
    """Generate a diamond history with 2-parent non-fast-forward PR merges."""
    rng = random.Random(seed)
    buf = io.BytesIO()
    stream = io.BufferedWriter(buf)

    # Partition files between main (lane 0) and PR branches (lanes 1..num_prs)
    # so merges are conflict-free and deterministic.
    files_per_lane = 4
    total_lanes = num_prs + 1
    file_paths = [
        f"src/lane_{lane:02d}/mod_{j:02d}.py"
        for lane in range(total_lanes)
        for j in range(files_per_lane)
    ]
    file_state: dict[int, list[str]] = {}
    base_ts = 1_700_100_000
    mark = 1
    skip_adds = skip_dels = 0
    merge_p0_adds = merge_p0_dels = 0
    merge_all_adds = merge_all_dels = 0
    fp_walk_adds = fp_walk_dels = 0
    fp_commits = 1

    # Initial commit on main
    init_files = []
    for fidx in range(files_per_lane):
        lines, add_c, del_c = _mutate_file_with_stats([], mark, fidx, rng)
        skip_adds += add_c
        skip_dels += del_c
        fp_walk_adds += add_c
        fp_walk_dels += del_c
        file_state[fidx] = lines
        init_files.append((file_paths[fidx], "".join(lines).encode("utf-8")))

    _write_commit(
        stream,
        ref="refs/heads/main",
        mark=mark,
        timestamp=base_ts,
        message="chore: initial repository setup\n",
        parents=[],
        files=init_files,
    )
    main_tip = mark

    for pr_num in range(1, num_prs + 1):
        branch_ref = f"refs/heads/pr-{pr_num:02d}"
        branch_tip = main_tip
        lane_offset = pr_num * files_per_lane
        lane_indices = list(range(lane_offset, lane_offset + files_per_lane))

        # 2 to 3 commits on the feature branch (disjoint lane files, created fresh per PR)
        branch_commits = rng.randint(2, 3)
        branch_modified_files: set[int] = set()
        for step in range(branch_commits):
            mark += 1
            touched = rng.sample(lane_indices, k=rng.randint(1, 2))
            branch_modified_files.update(touched)
            payload = []
            for fidx in touched:
                lines, add_c, del_c = _mutate_file_with_stats(file_state.get(fidx, []), mark, fidx, rng)
                skip_adds += add_c
                skip_dels += del_c
                file_state[fidx] = lines
                payload.append((file_paths[fidx], "".join(lines).encode("utf-8")))

            prefix = rng.choice(_PR_PREFIXES)
            _write_commit(
                stream,
                ref=branch_ref,
                mark=mark,
                timestamp=base_ts + mark * 3600,
                message=f"{prefix}: work on pr-{pr_num:02d} step {step + 1}\n",
                parents=[branch_tip],
                files=payload,
            )
            branch_tip = mark

        # Advance main independently so the merge is a true 2-parent non-FF merge
        mark += 1
        fp_commits += 1
        main_touched = rng.sample(range(files_per_lane), k=rng.randint(1, 2))
        main_payload = []
        main_adds = main_dels = 0
        for fidx in main_touched:
            lines, add_c, del_c = _mutate_file_with_stats(file_state.get(fidx, []), mark, fidx, rng)
            skip_adds += add_c
            skip_dels += del_c
            fp_walk_adds += add_c
            fp_walk_dels += del_c
            main_adds += add_c
            main_dels += del_c
            file_state[fidx] = lines
            main_payload.append((file_paths[fidx], "".join(lines).encode("utf-8")))

        _write_commit(
            stream,
            ref="refs/heads/main",
            mark=mark,
            timestamp=base_ts + mark * 3600,
            message=f"chore: main maintenance before PR #{pr_num}\n",
            parents=[main_tip],
            files=main_payload,
        )
        main_tip = mark

        # 2-parent merge commit on main: lane files do not exist in main_tip, so
        # diffing merge vs parents[0] adds every final line of branch_modified_files,
        # while diffing merge vs parents[1] captures the main maintenance commit.
        mark += 1
        fp_commits += 1
        m_adds = sum(len(file_state[fidx]) for fidx in branch_modified_files)
        merge_p0_adds += m_adds
        merge_all_adds += m_adds + main_adds
        merge_all_dels += main_dels
        fp_walk_adds += m_adds
        merge_payload = [
            (file_paths[fidx], "".join(file_state[fidx]).encode("utf-8"))
            for fidx in sorted(branch_modified_files)
        ]
        _write_commit(
            stream,
            ref="refs/heads/main",
            mark=mark,
            timestamp=base_ts + mark * 3600,
            message=f"Merge pull request #{pr_num} from org/pr-{pr_num:02d}\n",
            parents=[main_tip, branch_tip],
            files=merge_payload,
        )
        main_tip = mark

    stream.flush()
    _init_repo_from_stream(repo_dir, buf.getvalue())
    return _build_ground_truth(
        seed=seed,
        total_commits=mark,
        first_parent_commits=fp_commits,
        merges=num_prs,
        octopus_merges=0,
        evil_merges=0,
        skip_adds=skip_adds,
        skip_dels=skip_dels,
        evil_adds=0,
        evil_dels=0,
        merge_p0_adds=merge_p0_adds,
        merge_p0_dels=merge_p0_dels,
        merge_all_adds=merge_all_adds,
        merge_all_dels=merge_all_dels,
        fp_walk_adds=fp_walk_adds,
        fp_walk_dels=fp_walk_dels,
    )


def _generate_octopus_merges(
    repo_dir: Path,
    *,
    seed: int,
    num_rounds: int,
    branches_per_round: int,
) -> dict[str, object]:
    """Generate a history with multi-parent (3+) octopus merge commits."""
    rng = random.Random(seed)
    buf = io.BytesIO()
    stream = io.BufferedWriter(buf)

    files_per_lane = 3
    total_lanes = 1 + num_rounds * branches_per_round
    file_paths = [
        f"src/topic_{lane:02d}/mod_{j:02d}.py"
        for lane in range(total_lanes)
        for j in range(files_per_lane)
    ]
    file_state: dict[int, list[str]] = {}
    base_ts = 1_700_200_000
    mark = 1
    skip_adds = skip_dels = 0
    merge_p0_adds = merge_p0_dels = 0
    merge_all_adds = merge_all_dels = 0
    fp_walk_adds = fp_walk_dels = 0
    fp_commits = 1

    # Initial commit on main
    init_files = []
    for fidx in range(files_per_lane):
        lines, add_c, del_c = _mutate_file_with_stats([], mark, fidx, rng)
        skip_adds += add_c
        skip_dels += del_c
        fp_walk_adds += add_c
        fp_walk_dels += del_c
        file_state[fidx] = lines
        init_files.append((file_paths[fidx], "".join(lines).encode("utf-8")))

    _write_commit(
        stream,
        ref="refs/heads/main",
        mark=mark,
        timestamp=base_ts,
        message="chore: initial repository setup\n",
        parents=[],
        files=init_files,
    )
    main_tip = mark

    lane_counter = 1
    for round_idx in range(1, num_rounds + 1):
        branch_tips: list[int] = []
        branch_names: list[str] = []
        round_modified_files: set[int] = set()
        per_branch_files: list[set[int]] = []

        for b_idx in range(1, branches_per_round + 1):
            branch_name = f"topic-r{round_idx}-b{b_idx}"
            branch_ref = f"refs/heads/{branch_name}"
            branch_names.append(branch_name)
            branch_tip = main_tip
            branch_modified_files: set[int] = set()

            lane_offset = lane_counter * files_per_lane
            lane_counter += 1
            lane_indices = list(range(lane_offset, lane_offset + files_per_lane))

            for step in range(rng.randint(1, 2)):
                mark += 1
                touched = rng.sample(lane_indices, k=rng.randint(1, 2))
                branch_modified_files.update(touched)
                round_modified_files.update(touched)
                payload = []
                for fidx in touched:
                    lines, add_c, del_c = _mutate_file_with_stats(file_state.get(fidx, []), mark, fidx, rng)
                    skip_adds += add_c
                    skip_dels += del_c
                    file_state[fidx] = lines
                    payload.append((file_paths[fidx], "".join(lines).encode("utf-8")))

                prefix = rng.choice(_PR_PREFIXES)
                _write_commit(
                    stream,
                    ref=branch_ref,
                    mark=mark,
                    timestamp=base_ts + mark * 3600,
                    message=f"{prefix}: {branch_name} commit {step + 1}\n",
                    parents=[branch_tip],
                    files=payload,
                )
                branch_tip = mark

            branch_tips.append(branch_tip)
            per_branch_files.append(branch_modified_files)

        # Advance main once before octopus merge
        mark += 1
        fp_commits += 1
        main_touched = rng.sample(range(files_per_lane), k=1)
        main_payload = []
        main_adds = main_dels = 0
        for fidx in main_touched:
            lines, add_c, del_c = _mutate_file_with_stats(file_state.get(fidx, []), mark, fidx, rng)
            skip_adds += add_c
            skip_dels += del_c
            fp_walk_adds += add_c
            fp_walk_dels += del_c
            main_adds += add_c
            main_dels += del_c
            file_state[fidx] = lines
            main_payload.append((file_paths[fidx], "".join(lines).encode("utf-8")))

        _write_commit(
            stream,
            ref="refs/heads/main",
            mark=mark,
            timestamp=base_ts + mark * 3600,
            message=f"chore: main commit before octopus round {round_idx}\n",
            parents=[main_tip],
            files=main_payload,
        )
        main_tip = mark

        # Octopus merge commit (1 main parent + N branch parents): diffing vs parents[0]
        # adds every line in round_modified_files; diffing vs each branch parent b adds
        # the main maintenance commit plus every line from the other branches.
        mark += 1
        fp_commits += 1
        m_adds = sum(len(file_state[fidx]) for fidx in round_modified_files)
        other_branch_adds = sum(
            len(file_state[fidx])
            for b_files in per_branch_files
            for fidx in (round_modified_files - b_files)
        )
        merge_p0_adds += m_adds
        merge_all_adds += m_adds + len(per_branch_files) * main_adds + other_branch_adds
        merge_all_dels += len(per_branch_files) * main_dels
        fp_walk_adds += m_adds
        joined = ", ".join(f"'{name}'" for name in branch_names)
        octopus_payload = [
            (file_paths[fidx], "".join(file_state[fidx]).encode("utf-8"))
            for fidx in sorted(round_modified_files)
        ]
        _write_commit(
            stream,
            ref="refs/heads/main",
            mark=mark,
            timestamp=base_ts + mark * 3600,
            message=f"Merge branches {joined} into main (round {round_idx})\n",
            parents=[main_tip, *branch_tips],
            files=octopus_payload,
        )
        main_tip = mark

    stream.flush()
    _init_repo_from_stream(repo_dir, buf.getvalue())
    return _build_ground_truth(
        seed=seed,
        total_commits=mark,
        first_parent_commits=fp_commits,
        merges=num_rounds,
        octopus_merges=num_rounds,
        evil_merges=0,
        skip_adds=skip_adds,
        skip_dels=skip_dels,
        evil_adds=0,
        evil_dels=0,
        merge_p0_adds=merge_p0_adds,
        merge_p0_dels=merge_p0_dels,
        merge_all_adds=merge_all_adds,
        merge_all_dels=merge_all_dels,
        fp_walk_adds=fp_walk_adds,
        fp_walk_dels=fp_walk_dels,
    )


def _generate_evil_merges(
    repo_dir: Path,
    *,
    seed: int,
    num_prs: int,
) -> dict[str, object]:
    """Generate a diamond history with 2-parent evil merge commits.

    Each merge commit brings in the PR branch's changes *and* introduces extra
    modifications (to a main-owned file and/or an evil-only file) that do not
    exist in either parent.
    """
    rng = random.Random(seed)
    buf = io.BytesIO()
    stream = io.BufferedWriter(buf)

    files_per_lane = 4
    total_lanes = num_prs + 1
    file_paths = [
        f"src/lane_{lane:02d}/mod_{j:02d}.py"
        for lane in range(total_lanes)
        for j in range(files_per_lane)
    ]
    file_state: dict[int, list[str]] = {}
    base_ts = 1_700_300_000
    mark = 1
    skip_adds = skip_dels = 0
    evil_adds = evil_dels = 0
    merge_p0_adds = merge_p0_dels = 0
    merge_all_adds = merge_all_dels = 0
    fp_walk_adds = fp_walk_dels = 0
    fp_commits = 1

    # Initial commit on main
    init_files = []
    for fidx in range(files_per_lane):
        lines, add_c, del_c = _mutate_file_with_stats([], mark, fidx, rng)
        skip_adds += add_c
        skip_dels += del_c
        fp_walk_adds += add_c
        fp_walk_dels += del_c
        file_state[fidx] = lines
        init_files.append((file_paths[fidx], "".join(lines).encode("utf-8")))

    _write_commit(
        stream,
        ref="refs/heads/main",
        mark=mark,
        timestamp=base_ts,
        message="chore: initial repository setup\n",
        parents=[],
        files=init_files,
    )
    main_tip = mark

    for pr_num in range(1, num_prs + 1):
        branch_ref = f"refs/heads/evil-pr-{pr_num:02d}"
        branch_tip = main_tip
        lane_offset = pr_num * files_per_lane
        lane_indices = list(range(lane_offset, lane_offset + files_per_lane))

        branch_commits = rng.randint(1, 2)
        branch_modified_files: set[int] = set()
        for step in range(branch_commits):
            mark += 1
            touched = rng.sample(lane_indices, k=rng.randint(1, 2))
            branch_modified_files.update(touched)
            payload = []
            for fidx in touched:
                lines, add_c, del_c = _mutate_file_with_stats(file_state.get(fidx, []), mark, fidx, rng)
                skip_adds += add_c
                skip_dels += del_c
                file_state[fidx] = lines
                payload.append((file_paths[fidx], "".join(lines).encode("utf-8")))

            prefix = rng.choice(_PR_PREFIXES)
            _write_commit(
                stream,
                ref=branch_ref,
                mark=mark,
                timestamp=base_ts + mark * 3600,
                message=f"{prefix}: work on evil-pr-{pr_num:02d} step {step + 1}\n",
                parents=[branch_tip],
                files=payload,
            )
            branch_tip = mark

        # Advance main independently
        mark += 1
        fp_commits += 1
        evil_fidx = 0
        pre_main_evil_lines = set(file_state.get(evil_fidx, []))
        main_touched = rng.sample(range(files_per_lane), k=1)
        main_payload = []
        main_adds = main_dels = 0
        for fidx in main_touched:
            lines, add_c, del_c = _mutate_file_with_stats(file_state.get(fidx, []), mark, fidx, rng)
            skip_adds += add_c
            skip_dels += del_c
            fp_walk_adds += add_c
            fp_walk_dels += del_c
            main_adds += add_c
            main_dels += del_c
            file_state[fidx] = lines
            main_payload.append((file_paths[fidx], "".join(lines).encode("utf-8")))

        _write_commit(
            stream,
            ref="refs/heads/main",
            mark=mark,
            timestamp=base_ts + mark * 3600,
            message=f"chore: main maintenance before evil PR #{pr_num}\n",
            parents=[main_tip],
            files=main_payload,
        )
        main_tip = mark

        # Evil merge commit: includes merged branch files PLUS an unparented edit
        # on a main-owned file (fidx=0) that exists in neither parent.
        mark += 1
        fp_commits += 1
        evil_lines, e_add, e_del = _mutate_file_with_stats(file_state.get(evil_fidx, []), mark, evil_fidx, rng)
        file_state[evil_fidx] = evil_lines
        evil_adds += e_add
        evil_dels += e_del
        m_adds = sum(len(file_state[fidx]) for fidx in branch_modified_files) + e_add
        m_dels = e_del
        merge_p0_adds += m_adds
        merge_p0_dels += m_dels
        # diff(p1, M): if main also edited evil_fidx, compare pre-main vs post-evil
        # sets directly (all generated lines are globally unique) so deletions of lines
        # introduced by main are not double-counted.
        if evil_fidx in main_touched:
            post_evil_lines = set(evil_lines)
            p1_adds = len(post_evil_lines - pre_main_evil_lines)
            p1_dels = len(pre_main_evil_lines - post_evil_lines)
        else:
            p1_adds = main_adds + e_add
            p1_dels = main_dels + e_del
        merge_all_adds += m_adds + p1_adds
        merge_all_dels += m_dels + p1_dels
        fp_walk_adds += m_adds
        fp_walk_dels += m_dels

        merge_payload = [
            (file_paths[fidx], "".join(file_state[fidx]).encode("utf-8"))
            for fidx in sorted(branch_modified_files | {evil_fidx})
        ]
        _write_commit(
            stream,
            ref="refs/heads/main",
            mark=mark,
            timestamp=base_ts + mark * 3600,
            message=f"Merge pull request #{pr_num} (evil merge) from org/evil-pr-{pr_num:02d}\n",
            parents=[main_tip, branch_tip],
            files=merge_payload,
        )
        main_tip = mark

    stream.flush()
    _init_repo_from_stream(repo_dir, buf.getvalue())
    return _build_ground_truth(
        seed=seed,
        total_commits=mark,
        first_parent_commits=fp_commits,
        merges=num_prs,
        octopus_merges=0,
        evil_merges=num_prs,
        skip_adds=skip_adds,
        skip_dels=skip_dels,
        evil_adds=evil_adds,
        evil_dels=evil_dels,
        merge_p0_adds=merge_p0_adds,
        merge_p0_dels=merge_p0_dels,
        merge_all_adds=merge_all_adds,
        merge_all_dels=merge_all_dels,
        fp_walk_adds=fp_walk_adds,
        fp_walk_dels=fp_walk_dels,
    )


def generate_all(
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    *,
    seed: int = 42,
    linear_prs: int = 15,
    two_parent_prs: int = 6,
    octopus_rounds: int = 3,
    octopus_branches: int = 3,
    evil_prs: int = 4,
) -> dict[str, Path]:
    """Generate all four synthetic GitHub repositories, write ``ground_truth.json``, and return their paths."""
    output_dir.mkdir(parents=True, exist_ok=True)
    repos = {
        "linear_squash": output_dir / "linear_squash",
        "two_parent_merges": output_dir / "two_parent_merges",
        "octopus_merges": output_dir / "octopus_merges",
        "evil_merges": output_dir / "evil_merges",
    }

    ground_truth = {
        "linear_squash": _generate_linear_squash(repos["linear_squash"], seed=seed, num_prs=linear_prs),
        "two_parent_merges": _generate_two_parent_merges(repos["two_parent_merges"], seed=seed + 1, num_prs=two_parent_prs),
        "octopus_merges": _generate_octopus_merges(
            repos["octopus_merges"],
            seed=seed + 2,
            num_rounds=octopus_rounds,
            branches_per_round=octopus_branches,
        ),
        "evil_merges": _generate_evil_merges(repos["evil_merges"], seed=seed + 3, num_prs=evil_prs),
    }
    gt_path = output_dir / "ground_truth.json"
    gt_path.write_text(
        json.dumps({"base_seed": seed, "repos": ground_truth}, indent=2) + "\n",
        encoding="utf-8",
    )
    return repos


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Programmatically generate synthetic GitHub-style Git repositories.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Directory to write generated repos (default: {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Random seed for deterministic generation (default: 42)",
    )
    parser.add_argument(
        "--linear-prs",
        type=int,
        default=15,
        help="Number of squash PR commits in linear_squash (default: 15)",
    )
    parser.add_argument(
        "--two-parent-prs",
        type=int,
        default=6,
        help="Number of 2-parent PR merges in two_parent_merges (default: 6)",
    )
    parser.add_argument(
        "--octopus-rounds",
        type=int,
        default=3,
        help="Number of octopus merge rounds in octopus_merges (default: 3)",
    )
    parser.add_argument(
        "--octopus-branches",
        type=int,
        default=3,
        help="Number of branches merged per octopus commit (default: 3)",
    )
    parser.add_argument(
        "--evil-prs",
        type=int,
        default=4,
        help="Number of 2-parent evil PR merges in evil_merges (default: 4)",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    repos = generate_all(
        output_dir=args.output_dir,
        seed=args.seed,
        linear_prs=args.linear_prs,
        two_parent_prs=args.two_parent_prs,
        octopus_rounds=args.octopus_rounds,
        octopus_branches=args.octopus_branches,
        evil_prs=args.evil_prs,
    )
    for name, path in repos.items():
        count = subprocess.check_output(
            ["git", "-C", str(path), "rev-list", "--count", "HEAD"],
            text=True,
        ).strip()
        merges = subprocess.check_output(
            ["git", "-C", str(path), "rev-list", "--count", "--merges", "HEAD"],
            text=True,
        ).strip()
        print(f"Generated {name:20s} at {path} (commits={count}, merges={merges}, seed={args.seed})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
