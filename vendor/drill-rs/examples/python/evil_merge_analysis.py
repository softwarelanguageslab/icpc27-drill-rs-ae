import sys

import drill_rs


def analyze(commit: drill_rs.CommitBridge) -> tuple[str | None, int, int]:
    stat = commit.churn(on_merge="net")
    evil_oid = (
        commit.oid
        if commit.is_merge and (stat.additions > 0 or stat.deletions > 0)
        else None
    )
    return evil_oid, stat.additions, stat.deletions


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python evil_merge_analysis.py <repo-path>", file=sys.stderr)
        sys.exit(1)

    repo_path = sys.argv[1]
    entries = drill_rs.par_map(repo_path, analyze)

    print(f"Found {len(entries)} commits in {repo_path}\n")

    adds = dels = 0
    for evil_oid, c_adds, c_dels in entries:
        if evil_oid is not None:
            print(f"Commit {evil_oid} is an evil merge commit")
        adds += c_adds
        dels += c_dels

    print(f"\nTotal additions: {adds}, total deletions: {dels}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
