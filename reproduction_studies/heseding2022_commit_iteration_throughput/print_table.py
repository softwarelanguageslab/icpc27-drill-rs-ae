"""Print Table V (DAG Coverage and Throughput Speedup vs. PyDriller) from results_heseding.json."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from rich import box
from rich.console import Console
from rich.table import Table

try:
    from .common import HESEDING_NUMBERS
except ImportError:
    from common import HESEDING_NUMBERS

_REPOS: list[tuple[str, str]] = [
    ("numpy.git", "numpy"),
    ("pandas.git", "pandas"),
    ("matplotlib.git", "matplotlib"),
    ("tensorflow.git", "tensorflow"),
]

_ROWS: list[tuple[str, str]] = [
    ("pydriller", "PyDriller"),
    ("prm", "PRM (def.)"),
    ("prm_fair", "PRM (dag)"),
    ("drill-rs (git2)", "drill-rs (libgit2)"),
    ("drill-rs", "drill-rs (gix)"),
    ("git cli", "git-cli"),
]

_BAR_WIDTH = 8


def _coverage_bar(cov_pct: float, width: int = _BAR_WIDTH) -> str:
    filled = max(0, min(width, round(width * cov_pct / 100.0)))
    empty = width - filled
    return f"{'█' * filled}[dim]{'░' * empty}[/dim]"


def _compute_metrics(
    results: dict[str, dict[str, dict[str, object]]],
) -> tuple[
    dict[str, int],
    dict[tuple[str, str], tuple[float, float]],
]:
    full_commits: dict[str, int] = {}
    cells: dict[tuple[str, str], tuple[float, float]] = {}

    for repo_key, _ in _REPOS:
        repo_data = results[repo_key]
        full = int(repo_data["pydriller"]["commits"])  # type: ignore[arg-type]
        full_commits[repo_key] = full
        pydr_cps = float(repo_data["pydriller"]["median_cps"])  # type: ignore[arg-type]

        for tool_key, _ in _ROWS:
            if tool_key not in repo_data:
                continue
            entry = repo_data[tool_key]
            commits = int(entry["commits"])  # type: ignore[arg-type]
            cps = float(entry["median_cps"])  # type: ignore[arg-type]
            cov_pct = 100.0 * commits / full
            speedup = 1.0 if tool_key == "pydriller" else (cps / pydr_cps)
            cells[(repo_key, tool_key)] = (cov_pct, speedup)

    return full_commits, cells


def print_rich_table(
    full_commits: dict[str, int],
    cells: dict[tuple[str, str], tuple[float, float]],
    runs: int | None = None,
) -> None:
    runs_note = f" (median over {runs} runs)" if runs is not None else ""
    table = Table(
        title=(
            f"TABLE V\nDAG Coverage and Throughput Speedup vs. PyDriller{runs_note}"
        ),
        box=box.SIMPLE_HEAVY,
        show_header=True,
        header_style="bold",
    )
    table.add_column("Tool / Mode", style="bold", no_wrap=True)
    for _, repo_label in _REPOS:
        table.add_column(repo_label, justify="center", no_wrap=True)

    heseding_cells: list[str] = []
    for _, repo_label in _REPOS:
        ref = HESEDING_NUMBERS[repo_label]
        speedup = ref["prm"] / ref["pydriller"]
        heseding_cells.append(f"{'−':^{_BAR_WIDTH}}  {speedup:.1f}×")
    table.add_row("PRM (Heseding '22)", *heseding_cells)
    table.add_section()

    for tool_key, tool_label in _ROWS:
        if any((key, tool_key) not in cells for key, _ in _REPOS):
            continue
        row_cells: list[str] = []
        is_drill = tool_key == "drill-rs"
        for repo_key, _ in _REPOS:
            cov_pct, speedup = cells[(repo_key, tool_key)]
            bar = _coverage_bar(cov_pct)
            spd_str = f"[bold]{speedup:.1f}×[/bold]" if is_drill else f"{speedup:.1f}×"
            row_cells.append(f"{bar}  {spd_str}")
        table.add_row(tool_label, *row_cells)

    commits_note = ", ".join(
        f"{label} {full_commits[key] / 1000:.1f}k" for key, label in _REPOS
    )
    default_pcts = ", ".join(
        f"{cells[(key, 'prm')][0]:.0f}%" for key, _ in _REPOS
    )
    table.caption = (
        f"Note: Full-DAG commits: {commits_note}. "
        f"Bars show % walked ({default_pcts} for default). "
        "Speedup is median throughput (commits/s) relative to each study's PyDriller baseline; "
        "Heseding '22 ran PRM in default first-parent mode without reporting DAG coverage. "
        "pyrepositoryminer is abbreviated PRM."
    )
    table.caption_justify = "left"

    console = Console()
    natural_width = Console(force_terminal=False, width=300).measure(table).maximum
    if console.width < natural_width:
        console = Console(force_terminal=False, width=natural_width)
    console.print(table)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Print Table V (DAG Coverage and Throughput Speedup vs. PyDriller) from results_heseding.json."
    )
    default_json = (
        Path(__file__).resolve().parent.parent.parent
        / "paper_results"
        / "heseding"
        / "results_heseding.json"
    )
    parser.add_argument(
        "json_path",
        nargs="?",
        type=Path,
        default=default_json,
        help=f"Path to results_heseding.json (default: {default_json})",
    )
    args = parser.parse_args()

    if not args.json_path.exists():
        print(f"Error: JSON file not found: {args.json_path}", file=sys.stderr)
        return 1

    payload = json.loads(args.json_path.read_text(encoding="utf-8"))
    full_commits, cells = _compute_metrics(payload["results"])
    print_rich_table(full_commits, cells, runs=payload.get("runs"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
