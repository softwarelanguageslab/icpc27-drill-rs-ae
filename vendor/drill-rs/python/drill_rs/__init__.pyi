"""Fast Git history mining and diff analysis in Rust for Python."""

import pathlib
from collections.abc import Callable, Iterator
from typing import Literal, TypeVar

T = TypeVar("T")

#: Git backend implementation name.
BackendName = Literal["git2", "gix"]

#: DAG traversal policy for walking commit parents.
TraversalPolicy = Literal["full_dag", "first_parent"]

#: Classification of a merge commit by parent count.
MergeType = Literal["two_parent", "octopus"]

#: Policy for computing diff churn on merge commits.
MergeHandling = Literal["skip", "first_parent", "net"]

class StringFilter:
    """Fast substring matcher for commit messages.

    Uses Aho-Corasick for multi-keyword ASCII matching when possible, falling back
    to substring checks for Unicode case-insensitive matching. An empty
    ``keywords`` list matches every string.
    """

    case_sensitive: bool
    """Whether keyword matching is case-sensitive."""
    keywords: list[str]
    """Keywords to match against (lowercased when ``case_sensitive=False``)."""

    def __init__(
        self, case_sensitive: bool = False, keywords: list[str] = []
    ) -> None:
        """Create a keyword substring filter.

        Args:
            case_sensitive: Whether matching respects character case.
            keywords: List of substrings to search for. Empty matches everything.
        """
        ...

    def match_any(self, to_match: str) -> bool:
        """Return ``True`` if ``to_match`` contains any keyword (or if ``keywords`` is empty)."""
        ...

    def match_all(self, to_match: str) -> bool:
        """Return ``True`` if ``to_match`` contains all keywords (or if ``keywords`` is empty)."""
        ...

Filter = StringFilter

class FieldRule:
    """Predicate evaluated against a named capture group extracted by ``RuleFilter``."""

    @staticmethod
    def not_empty() -> FieldRule:
        """Match non-empty field values."""
        ...

    @staticmethod
    def equals(target: str) -> FieldRule:
        """Match field values equal to ``target``."""
        ...

    @staticmethod
    def contains(sub: str) -> FieldRule:
        """Match field values containing the substring ``sub``."""
        ...

    @staticmethod
    def matches(pattern: str) -> FieldRule:
        """Match field values matching the regular expression ``pattern``.

        Raises:
            ValueError: If ``pattern`` is not a valid regular expression.
        """
        ...

    @staticmethod
    def min_len(len: int) -> FieldRule:
        """Match field values whose UTF-8 byte length is at least ``len``."""
        ...

    def check(self, val: str) -> bool:
        """Return ``True`` if ``val`` satisfies this rule."""
        ...

class RuleFilter:
    """Regex-based structured commit message filter using named capture groups.

    Extracts fields from commit messages via a regular expression with named
    capture groups (``(?P<name>...)``) and checks them against attached
    :class:`FieldRule` predicates. Unmatched optional capture groups default to ``""``.
    """

    def __init__(self, pattern: str) -> None:
        """Create a rule filter by compiling ``pattern`` with named capture groups.

        Raises:
            ValueError: If ``pattern`` is not a valid regular expression.
        """
        ...

    def with_rule(self, field: str, rule: FieldRule) -> RuleFilter:
        """Append a ``rule`` for ``field`` and return ``self`` for method chaining."""
        ...

    def add_rule(self, field: str, rule: FieldRule) -> None:
        """Append a ``rule`` for ``field`` in place."""
        ...

    def parse(self, raw: str) -> dict[str, str] | None:
        """Extract named capture groups from ``raw``, or return ``None`` if ``pattern`` does not match."""
        ...

    def check(self, fields: dict[str, str]) -> bool:
        """Return ``True`` if ``fields`` satisfies all configured rules."""
        ...

    def matches(self, raw: str) -> bool:
        """Return ``True`` if ``raw`` matches ``pattern`` and satisfies all configured rules."""
        ...

    def filter_parse(self, raw: str) -> dict[str, str] | None:
        """Parse ``raw`` and return extracted fields only if all rules pass; otherwise ``None``."""
        ...

class Hunk:
    """A contiguous unified-diff hunk within a :class:`FileChange`."""

    old_start: int
    """1-based starting line number in the old file."""
    old_lines: int
    """Number of lines from the old file covered by this hunk."""
    new_start: int
    """1-based starting line number in the new file."""
    new_lines: int
    """Number of lines in the new file covered by this hunk."""
    header: str
    """Unified diff hunk header (e.g. ``@@ -1,4 +1,5 @@``)."""
    lines: list[str]
    """Diff lines prefixed with ``+``, ``-``, or a leading space for context."""

class FileChange:
    """Per-file diff entry for a commit."""

    filename: pathlib.Path
    """Path of the changed file (new path on renames)."""
    old_filename: pathlib.Path | None
    """Previous path if ``track_renames=True`` and the file was renamed; otherwise ``None``."""
    additions: int
    """Number of added lines in this file."""
    deletions: int
    """Number of deleted lines in this file."""
    hunks: list[Hunk] | None
    """Unified diff hunks when requested via ``diff(include_hunks=True)`` or evil-merge inspection; otherwise ``None``."""

class ChurnStat:
    """Aggregated line and file churn statistics for a commit."""

    additions: int
    """Total lines added."""
    deletions: int
    """Total lines deleted."""
    files_changed: int
    """Number of files changed."""

class CommitBridge:
    """Read-only representation of a Git commit and lazy/cached diff helpers."""

    title: str
    """Full commit message."""
    oid: str
    """Full 40-character hexadecimal commit SHA-1 OID."""
    timestamp_seconds: int
    """Commit timestamp in Unix epoch seconds."""
    parents: list[str]
    """List of parent commit OIDs (empty for root commits, length > 1 for merges)."""

    @property
    def num_files_changed(self) -> int:
        """Number of modified files in the cached first-parent diff (O(1), no list copy)."""
        ...

    @property
    def num_parents(self) -> int:
        """Number of parent commits (O(1), no list copy)."""
        ...

    @property
    def is_merge(self) -> bool:
        """``True`` if the commit has more than one parent."""
        ...

    @property
    def merge_type(self) -> MergeType | None:
        """``"two_parent"`` or ``"octopus"`` for merge commits; ``None`` for non-merges."""
        ...

    def diff(
        self,
        target: Literal["parent"] | str | None = "parent",
        include_hunks: bool = False,
        track_renames: bool | None = None,
    ) -> list[FileChange]:
        """Compute or return the diff for this commit.

        Args:
            target: ``"parent"`` to diff against the first parent, ``None`` to diff
                against an empty tree (useful for root commits), or an explicit commit OID.
            include_hunks: If ``True``, populate ``FileChange.hunks`` with unified diff hunks.
            track_renames: Override the walk's rename-tracking setting, or ``None`` to inherit it.

        Raises:
            RuntimeError: If ``target="parent"`` on a root commit, or if git diffing fails.
        """
        ...

    def get_evil_merge_diff(self) -> list[FileChange] | None:
        """Return ``FileChange`` entries (with hunks) for evil-merge lines absent from all parents.

        Returns ``None`` if the commit is not a merge or introduces no evil-merge lines.

        Raises:
            RuntimeError: If git diffing fails.
        """
        ...

    @property
    def is_evil_merge(self) -> bool:
        """``True`` if this merge commit introduces ``+``/``-`` line changes absent from all parents.

        Raises:
            RuntimeError: If git diffing fails.
        """
        ...

    def churn(self, on_merge: MergeHandling = "first_parent") -> ChurnStat:
        """Compute churn statistics (``additions``, ``deletions``, ``files_changed``).

        Args:
            on_merge: Policy for merge commits:
                - ``"first_parent"`` (default): diff against the first parent.
                - ``"skip"``: return zero churn for merge commits.
                - ``"net"``: count only evil-merge changes absent from all parents.

        Raises:
            ValueError: If ``on_merge`` is not one of ``"first_parent"``, ``"skip"``, ``"net"``.
            RuntimeError: If git diffing fails.
        """
        ...

class CommitStream(Iterator[CommitBridge]):
    """Batched streaming iterator yielding :class:`CommitBridge` objects from background workers."""

    def __iter__(self) -> CommitStream:
        """Return ``self``."""
        ...

    def __next__(self) -> CommitBridge:
        """Yield the next :class:`CommitBridge`, or raise ``StopIteration`` when exhausted.

        Raises:
            RuntimeError: If a background worker encounters a git error.
        """
        ...

def walk_commits(
    path: str,
    title_filter: StringFilter | RuleFilter | None = None,
    backend: BackendName = "gix",
    track_renames: bool = False,
    include_files: bool = True,
    include_stats: bool = True,
    from_oid: str | None = None,
    to_oid: str | None = None,
    traversal_policy: TraversalPolicy = "full_dag",
) -> list[CommitBridge]:
    """Walk commits in a Git repository in parallel and collect matching commits.

    Args:
        path: Path to the Git repository.
        title_filter: Optional :class:`StringFilter` or :class:`RuleFilter` applied to
            commit messages. ``None`` includes all commits.
        backend: Git backend to use: ``"gix"`` (default) or ``"git2"``.
        track_renames: Detect file renames (50% similarity threshold, no copy detection).
        include_files: Collect per-file diff entries. Set to ``False`` to skip tree/blob
            loading entirely (commit metadata only).
        include_stats: Compute per-file line additions/deletions (requires ``include_files=True``).
        from_oid: Optional exclusive base commit OID (``from_oid..to_oid`` range).
        to_oid: Optional inclusive tip commit OID (defaults to ``HEAD`` when ``None``).
        traversal_policy: Parent traversal policy: ``"full_dag"`` (default) or ``"first_parent"``.

    Returns:
        Unordered list of matching :class:`CommitBridge` objects.

    Raises:
        RuntimeError: If the repository cannot be opened, OIDs are invalid, or traversal fails.
    """
    ...

def iter_commits(
    path: str,
    title_filter: StringFilter | RuleFilter | None = None,
    backend: BackendName = "gix",
    track_renames: bool = False,
    include_files: bool = True,
    include_stats: bool = True,
    from_oid: str | None = None,
    to_oid: str | None = None,
    traversal_policy: TraversalPolicy = "full_dag",
) -> CommitStream:
    """Stream commits from a Git repository in parallel batches without eager collection.

    Args:
        path: Path to the Git repository.
        title_filter: Optional :class:`StringFilter` or :class:`RuleFilter` applied to
            commit messages. ``None`` includes all commits.
        backend: Git backend to use: ``"gix"`` (default) or ``"git2"``.
        track_renames: Detect file renames (50% similarity threshold, no copy detection).
        include_files: Collect per-file diff entries. Set to ``False`` to skip tree/blob
            loading entirely (commit metadata only).
        include_stats: Compute per-file line additions/deletions (requires ``include_files=True``).
        from_oid: Optional exclusive base commit OID (``from_oid..to_oid`` range).
        to_oid: Optional inclusive tip commit OID (defaults to ``HEAD`` when ``None``).
        traversal_policy: Parent traversal policy: ``"full_dag"`` (default) or ``"first_parent"``.

    Returns:
        A :class:`CommitStream` iterator yielding matching :class:`CommitBridge` objects.

    Raises:
        RuntimeError: If the repository cannot be opened or OIDs are invalid.
    """
    ...

def par_map(
    path: str,
    func: Callable[[CommitBridge], T],
    title_filter: StringFilter | RuleFilter | None = None,
    backend: BackendName = "gix",
    track_renames: bool = False,
    include_files: bool = True,
    include_stats: bool = True,
    from_oid: str | None = None,
    to_oid: str | None = None,
    traversal_policy: TraversalPolicy = "full_dag",
    only_merges: bool = False,
    skip_none: bool = False,
    num_threads: int | None = None,
) -> list[T]:
    """Stream commits and map ``func`` over each :class:`CommitBridge` in parallel.

    Uses an internal Rayon consumer pool. When ``func`` calls GIL-releasing
    :class:`CommitBridge` methods (such as ``is_evil_merge``, ``get_evil_merge_diff()``,
    ``churn(on_merge="net")``, or ``diff()``), multiple worker threads execute git/diff
    work concurrently.

    Args:
        path: Path to the Git repository.
        func: Callable receiving a :class:`CommitBridge` and returning a result.
        title_filter: Optional :class:`StringFilter` or :class:`RuleFilter` applied to
            commit messages.
        backend: Git backend to use: ``"gix"`` (default) or ``"git2"``.
        track_renames: Detect file renames (50% similarity threshold, no copy detection).
        include_files: Collect per-file diff entries.
        include_stats: Compute per-file line additions/deletions.
        from_oid: Optional exclusive base commit OID (``from_oid..to_oid`` range).
        to_oid: Optional inclusive tip commit OID (defaults to ``HEAD`` when ``None``).
        traversal_policy: Parent traversal policy: ``"full_dag"`` (default) or ``"first_parent"``.
        only_merges: If ``True``, skip non-merge commits in Rust before diffing or acquiring the GIL.
        skip_none: If ``True``, drop ``None`` return values from ``func``.
        num_threads: Override the consumer thread pool size (defaults to half of available
            Rayon threads).

    Returns:
        List of results in unordered parallel completion order.

    Raises:
        TypeError: If ``func`` is not callable.
        RuntimeError: If repository traversal fails.
    """
    ...
