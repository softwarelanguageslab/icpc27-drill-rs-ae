"""Isolated drill-rs child worker for full-DAG first-parent churn."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def _inspect_drill_rs_build(pkg_dir: Path) -> tuple[str, str]:
    candidates = list(pkg_dir.glob("*.so"))
    if not candidates:
        candidates = list(Path(sys.executable).resolve().parent.parent.glob("lib/**/drill_rs/*.so"))
    build_mode = "unknown"
    if candidates:
        try:
            proc = subprocess.run(["readelf", "-S", str(candidates[0])], capture_output=True, text=True, check=True)
            build_mode = "debug_info_present" if ".debug_info" in proc.stdout else "release_stripped"
            if build_mode == "debug_info_present":
                print(
                    f"[warning] {candidates[0].name} contains .debug_info; verify wheel was built with --release.",
                    file=sys.stderr,
                )
        except Exception:
            pass
    try:
        ver = importlib.metadata.version("drill_rs")
    except Exception:
        ver = "unknown"
    return ver, build_mode


def main() -> int:
    parser = argparse.ArgumentParser(description="Run drill-rs (gix) churn worker.")
    parser.add_argument("--repo", required=True, help="Path to Git repository.")
    parser.add_argument("--head", required=True, help="Expected 40-char HEAD commit SHA.")
    parser.add_argument("--threads", type=int, required=True, help="Rayon thread count.")
    args = parser.parse_args()

    os.environ["RAYON_NUM_THREADS"] = str(args.threads)
    import drill_rs  # noqa: E402

    ver, build_mode = _inspect_drill_rs_build(Path(drill_rs.__file__).resolve().parent)

    t0 = time.perf_counter()
    commits = 0
    additions = 0
    deletions = 0
    for c in drill_rs.iter_commits(
        args.repo,
        backend="gix",
        track_renames=False,
        include_files=True,
        include_stats=True,
    ):
        commits += 1
        additions += c.total_additions
        deletions += c.total_deletions
    work_wall_s = time.perf_counter() - t0

    print(
        json.dumps(
            {
                "commits": commits,
                "additions": additions,
                "deletions": deletions,
                "work_wall_s": round(work_wall_s, 6),
                "drill_rs_version": ver,
                "drill_rs_build_mode": build_mode,
            }
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
