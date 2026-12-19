# drill-rs

A fast Python extension module written in Rust for walking and analyzing Git commit history in parallel. Built with [PyO3](https://pyo3.rs/), [git2](https://docs.rs/git2/), and [Rayon](https://docs.rs/rayon/), and packaged with [Maturin](https://www.maturin.rs/).

## Features

- **Parallel commit traversal**: Walks all commits reachable from `HEAD` and computes per-commit and per-file diff statistics concurrently across threads using `rayon`.
- **Keyword filtering**: Optional `Filter` class to match commit messages against a list of keywords (case-sensitive or case-insensitive).
- **Nix-ready**: Includes `flake.nix` and `default.nix` for reproducible builds and development shells.

## Project Structure

```text
.
├── src/
│   ├── lib.rs       # PyO3 module, CommitBridge, FileChange, and walk_commits
│   ├── filter.rs    # Filter class for keyword matching
│   └── error.rs     # Error bridging between git2::Error and PyRuntimeError
├── __init__.pyi     # Python type stubs for drill_rs
├── Cargo.toml       # Rust crate manifest (drill_rs cdylib)
├── pyproject.toml   # Python/Maturin build configuration
├── default.nix      # Nix package derivation (buildPythonPackage)
└── flake.nix        # Nix flake with package and devShell outputs
```

## Building & Installation

### Using Nix (Flakes)

Enter the development shell (which sets up `.venv` with `maturin`, `rustc`, `cargo`, `python3`, `ruff`, `ty`, and `openssl`):

```bash
nix develop
```

Or build the package directly:

```bash
nix build
```

### Using Maturin

Ensure you have Rust, Python (>= 3.8), `maturin` (`>=1.9,<2.0`), and OpenSSL development headers installed, then build and install into your active virtual environment:

```bash
maturin develop --release
```

To build a wheel:

```bash
maturin build --release
```

## Usage

```python
import drill_rs

# Walk all commits reachable from HEAD
commits = drill_rs.walk_commits("/path/to/repo")

# Or filter commits by message keywords (case-insensitive by default)
title_filter = drill_rs.Filter(case_sensitive=False, keywords=["fix", "bug"])
filtered_commits = drill_rs.walk_commits("/path/to/repo", title_filter=title_filter)

for commit in filtered_commits:
    print(f"{commit.oid[:7]} ({commit.timestamp_seconds}): {commit.title.splitlines()[0]}")
    print(f"  +{commit.total_additions} -{commit.total_deletions}")
    for fc in commit.files_changes:
        print(f"    {fc.filename}: +{fc.additions} -{fc.deletions}")
```

## API Reference

### `walk_commits(path: str, title_filter: Filter | RuleFilter | None = None, backend: str = "gix", track_renames: bool = False, include_files: bool = True, include_stats: bool = True) -> list[CommitBridge]`

Opens the Git repository at `path`, walks commits reachable from `HEAD` (unsorted), and returns a list of `CommitBridge` objects for commits whose message matches `title_filter` (via `match_any`). If `title_filter` is `None`, all commits are included. When `track_renames` is `True`, file renames are detected (50% similarity threshold, no copy detection) and reported as a single `FileChange` with `old_filename` set. When `include_files` is `False`, tree and blob loading are skipped entirely (commit metadata only). When `include_files` is `True` and `include_stats` is `False`, tree diffs are performed without loading or diffing file blobs for line statistics. Raises `RuntimeError` if the repository cannot be opened or traversed.

### `Filter(case_sensitive: bool = False, keywords: list[str] = [])`

Keyword matcher for strings. An empty `keywords` list matches everything.

- `match_any(to_match: str) -> bool`: Returns `True` if any keyword is contained in `to_match`.
- `match_all(to_match: str) -> bool`: Returns `True` if all keywords are contained in `to_match`.

### `CommitBridge`

Read-only representation of a commit and its diff stats (compared against its first parent, or an empty tree for the initial commit):

- `title: str` — Full commit message.
- `oid: str` — Commit SHA-1 hash.
- `files_changes: list[FileChange]` — Per-file diff statistics.
- `total_additions: int` — Total lines added across the diff.
- `total_deletions: int` — Total lines deleted across the diff.
- `timestamp_seconds: int` — Commit timestamp in Unix seconds.

### `FileChange`

Read-only per-file diff statistics:

- `filename: pathlib.Path` — Path of the changed file.
- `old_filename: pathlib.Path | None` — Previous path if `track_renames=True` and the file was renamed; otherwise `None`.
- `additions: int` — Lines added in this file.
- `deletions: int` — Lines deleted in this file.

## Ideas

- instead of walk build an *analysis* that uses a builder design pattern : a user can define stuff like

```python 
def foo(input: str) -> bool: ...
def main() -> None:
    run = Analysis()
    .filter_on("message", foo)
    .filter_on("description", bar)
    .build()
    
    commits = run.start()
    
    for c in commits:
        continue
```
