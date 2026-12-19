"""Example of walking an optional `from_oid..to_oid` commit range."""

import sys
import drill_rs


def main() -> None:
    if len(sys.argv) < 2:
        print(
            "Usage: python range_walk.py <repo-path> [from-oid] [to-oid]",
            file=sys.stderr,
        )
        sys.exit(1)

    repo_path = sys.argv[1]
    from_oid = sys.argv[2] if len(sys.argv) > 2 else None
    to_oid = sys.argv[3] if len(sys.argv) > 3 else None

    commits = drill_rs.walk_commits(
        repo_path,
        from_oid=from_oid,
        to_oid=to_oid,
    )

    print(f"Found {len(commits)} commits in range from={from_oid!r} to={to_oid!r}")
    for commit in commits[:10]:
        subject = commit.title.splitlines()[0] if commit.title else ""
        print(
            f"{commit.oid[:7]} | {commit.timestamp_seconds} | "
            f"+{commit.total_additions} -{commit.total_deletions} | {subject}"
        )


if __name__ == "__main__":
    main()
