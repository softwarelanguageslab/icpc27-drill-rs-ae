"""Pretty-print Table IV (synthetic topology ground truth and tool parity matrix) from results.csv."""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from rich import box
from rich.console import Console
from rich.table import Table

_REPO_COLUMNS: list[tuple[str, str]] = [
    ("linear_squash", "Linear"),
    ("two_parent_merges", "Three-way"),
    ("octopus_merges", "Octopus"),
    ("evil_merges", "Evil"),
]

_TOOL_COLUMNS: list[tuple[str, str]] = [
    ("pydriller", "PyDriller"),
    ("git-cli", "git-cli"),
    ("drill-rs", "drill-rs"),
    ("pyrepositoryminer", "PRM"),
]


def _policy_rows(backend: str) -> list[tuple[str, str, dict[str, tuple[str, str] | None]]]:
    """Return (policy_label, gt_git_cli_mode, {tool: (mode, note) | None})."""
    return [
        (
            "fp, 1st",
            "first_parent",
            {
                "pydriller": None,
                "git-cli": ("first_parent", ""),
                "drill-rs": (f"{backend}, tp=first_parent, first_parent", ""),
                "pyrepositoryminer": ("paper-default", " (def.)"),
            },
        ),
        (
            "dag, 1st",
            "combined",
            {
                "pydriller": ("insertions", " (ins.)"),
                "git-cli": ("combined", ""),
                "drill-rs": (f"{backend}, first_parent", ""),
                "pyrepositoryminer": ("full-dag, first_parent", ""),
            },
        ),
        (
            "dag, skip",
            "skip",
            {
                "pydriller": ("modified_files", " (mod.)"),
                "git-cli": ("skip", ""),
                "drill-rs": (f"{backend}, skip", ""),
                "pyrepositoryminer": ("full-dag, skip_merge", ""),
            },
        ),
        (
            "dag, net",
            "remerge",
            {
                "pydriller": None,
                "git-cli": ("remerge", " (remerge)"),
                "drill-rs": (f"{backend}, net", ""),
                "pyrepositoryminer": None,
            },
        ),
        (
            "dag, all",
            "all_parents",
            {
                "pydriller": None,
                "git-cli": ("all_parents", ""),
                "drill-rs": None,
                "pyrepositoryminer": ("full-dag, all_parents", ""),
            },
        ),
    ]


def _load_results(
    csv_path: Path, seed: int | None
) -> tuple[dict[tuple[str, str, str], tuple[int, int, int]], int | None]:
    lookup: dict[tuple[str, str, str], tuple[int, int, int]] = {}
    selected_seed = seed
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            row_seed = int(row["seed"]) if row.get("seed") else None
            if selected_seed is None:
                selected_seed = row_seed
            if row_seed != selected_seed:
                continue
            lookup[(row["repo"], row["tool"], row["mode"])] = (
                int(row["commits"]),
                int(row["additions"]),
                int(row["deletions"]),
            )
    return lookup, selected_seed


def _format_parity(
    lookup: dict[tuple[str, str, str], tuple[int, int, int]],
    tool: str,
    spec: tuple[str, str] | None,
    gt_by_repo: dict[str, tuple[int, int, int] | None],
) -> tuple[str, list[str]]:
    if spec is None:
        return "−", []
    mode, note = spec
    diffs: list[str] = []
    notes: list[str] = []
    any_present = False
    for repo_key, repo_label in _REPO_COLUMNS:
        gt = gt_by_repo[repo_key]
        actual = lookup.get((repo_key, tool, mode))
        if gt is None or actual is None:
            continue
        any_present = True
        if actual != gt:
            gc, ga, gd = gt
            ac, aa, ad = actual
            parts: list[str] = []
            if ac != gc:
                parts.append(f"{ac} commits")
            if aa != ga:
                parts.append(f"+{aa}")
            if ad != gd:
                parts.append(f"−{ad}")
            diffs.append(f"{repo_label}: {', '.join(parts)}")
            if ac == gc and aa == ga and ad != gd:
                notes.append(
                    f"† {tool} matches ground truth on commits/additions, "
                    f"but reports −{ad} vs. −{gd} deletions on {repo_label}."
                )
            else:
                notes.append(
                    f"† {tool} differs on {repo_label}: "
                    f"{ac}/+{aa}/−{ad} vs. {gc}/+{ga}/−{gd}."
                )
    if not any_present:
        return "−", []
    if not diffs:
        return f"={note}", []
    return f"[bold yellow]{'; '.join(diffs)}†[/bold yellow]", notes


def print_table(csv_path: Path, backend: str = "gix", seed: int | None = None) -> None:
    lookup, selected_seed = _load_results(csv_path, seed)

    caption_lines = [
        "=: exact match with ground truth across all four topologies; "
        "−: not evaluated / unsupported; "
        "ins.: commit.insertions/deletions; mod.: commit.modified_files; def.: PRM default."
    ]
    footnotes: list[str] = []

    seed_suffix = f" (seed={selected_seed})" if selected_seed is not None else ""
    table = Table(
        title=(
            f"TABLE IV\nSynthetic Topology Ground Truth (#Commits / +Add / −Del) "
            f"and Tool Parity Matrix{seed_suffix}"
        ),
        box=box.SIMPLE_HEAVY,
        show_header=True,
        header_style="bold",
    )
    table.add_column("Policy", style="cyan", no_wrap=True)
    for _, col_title in _REPO_COLUMNS:
        table.add_column(col_title, justify="center", no_wrap=True)
    for _, tool_title in _TOOL_COLUMNS:
        table.add_column(tool_title, justify="center", no_wrap=True)

    for policy_label, gt_mode, tool_specs in _policy_rows(backend):
        gt_by_repo = {
            repo_key: lookup.get((repo_key, "git-cli", gt_mode))
            for repo_key, _ in _REPO_COLUMNS
        }
        gt_cells: list[str] = []
        for repo_key, _ in _REPO_COLUMNS:
            stats = gt_by_repo[repo_key]
            if stats is None:
                gt_cells.append("−")
            else:
                commits, adds, dels = stats
                gt_cells.append(f"{commits}/[green]{adds}[/green]/[red]{dels}[/red]")

        parity_cells: list[str] = []
        for tool_key, _ in _TOOL_COLUMNS:
            cell, cell_notes = _format_parity(lookup, tool_key, tool_specs[tool_key], gt_by_repo)
            parity_cells.append(cell)
            footnotes.extend(cell_notes)

        table.add_row(policy_label, *gt_cells, *parity_cells)

    if footnotes:
        caption_lines.extend(footnotes)
    table.caption = "\n".join(caption_lines)
    table.caption_justify = "left"

    console = Console()
    natural_width = Console(force_terminal=False, width=300).measure(table).maximum
    if console.width < natural_width:
        console = Console(force_terminal=False, width=natural_width)
    console.print(table)


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent.parent.parent
    default_csv = repo_root / "paper_results" / "experiments" / "synthetic_repos" / "results.csv"

    parser = argparse.ArgumentParser(
        description="Render Table IV (synthetic topology ground truth and tool parity matrix) from results.csv."
    )
    parser.add_argument(
        "csv_path",
        nargs="?",
        type=Path,
        default=default_csv,
        help=f"Path to results.csv (default: {default_csv}).",
    )
    parser.add_argument(
        "--backend",
        choices=("gix", "git2"),
        default="gix",
        help="drill-rs backend prefix to match in results.csv (default: gix).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Seed to filter if results.csv contains multiple seeds (default: first seed found).",
    )
    args = parser.parse_args()

    if not args.csv_path.exists():
        print(f"Error: CSV file not found: {args.csv_path}", file=sys.stderr)
        return 1
    print_table(args.csv_path, backend=args.backend, seed=args.seed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
