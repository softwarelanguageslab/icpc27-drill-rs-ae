"""Example of filtering commits, selecting backends, and tracking renames."""

import sys
import drill_rs


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python filter_and_backends.py <repo-path>", file=sys.stderr)
        sys.exit(1)

    repo_path = sys.argv[1]
    title_filter = drill_rs.StringFilter(case_sensitive=False, keywords=["fix", "refactor"])

    for backend in ("git2", "gix"):
        commits = drill_rs.walk_commits(
            repo_path,
            title_filter=title_filter,
            backend=backend,
            track_renames=True,
        )

        print(f"=== Backend: {backend} ({len(commits)} matching commits) ===")
        for commit in commits:
            subject = commit.title.splitlines()[0] if commit.title else ""
            stat = commit.churn()
            print(
                f"  {commit.oid[:7]} (+{stat.additions} -{stat.deletions}): {subject}"
            )
            for fc in commit.diff("parent" if commit.parents else None):
                if fc.old_filename is not None:
                    print(
                        f"    {fc.old_filename} -> {fc.filename} "
                        f"(+{fc.additions} -{fc.deletions})"
                    )
                else:
                    print(f"    {fc.filename} (+{fc.additions} -{fc.deletions})")
        print()


if __name__ == "__main__":
    main()
