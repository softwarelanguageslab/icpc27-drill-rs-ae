"""Streaming example of iterating over Git commits using drill_rs.iter_commits."""

import sys
import drill_rs


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python streaming_walk.py <repo-path>", file=sys.stderr)
        sys.exit(1)

    repo_path = sys.argv[1]
    title_filter = drill_rs.StringFilter(case_sensitive=False, keywords=["fix", "feat"])

    total_commits = 0
    total_files = 0
    total_additions = 0
    total_deletions = 0

    for commit in drill_rs.iter_commits(
        repo_path,
        title_filter=title_filter,
        backend="gix",
    ):
        stat = commit.churn()
        total_commits += 1
        total_files += stat.files_changed
        total_additions += stat.additions
        total_deletions += stat.deletions

        subject = commit.title.splitlines()[0] if commit.title else ""
        print(
            f"{commit.oid[:7]} | files={stat.files_changed} | "
            f"+{stat.additions} -{stat.deletions} | {subject}"
        )

    print(
        f"\nStreamed {total_commits} matching commits "
        f"({total_files} file changes, +{total_additions}/-{total_deletions})"
    )


if __name__ == "__main__":
    main()
