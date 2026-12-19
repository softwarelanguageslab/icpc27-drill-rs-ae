"""Basic example of walking all commits in a Git repository using drill_rs."""

import sys
import drill_rs


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python basic_walk.py <repo-path>", file=sys.stderr)
        sys.exit(1)

    repo_path = sys.argv[1]
    commits = drill_rs.walk_commits(repo_path)

    print(f"Found {len(commits)} commits in {repo_path}\n")

    for commit in commits:
        subject = commit.title.splitlines()[0] if commit.title else ""
        stat = commit.churn()
        print(
            f"{commit.oid[:7]} | ts={commit.timestamp_seconds} | "
            f"+{stat.additions} -{stat.deletions} | {subject}"
        )
        for fc in commit.diff("parent" if commit.parents else None):
            print(f"  {fc.filename} (+{fc.additions} -{fc.deletions})")


if __name__ == "__main__":
    main()
