"""Print Table III (Analyzed Repositories Commit and Merge Statistics) from saved results."""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path

from rich import box
from rich.console import Console
from rich.table import Table

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_DEFAULT_MERGE_PIES_CSV = (
    _REPO_ROOT / "paper_results" / "experiments" / "merge_pies" / "merge_breakdown.csv"
)
_DEFAULT_HESEDING_JSON = (
    _REPO_ROOT / "paper_results" / "heseding" / "results_heseding.json"
)
_DEFAULT_RQ3_JSON = (
    _REPO_ROOT
    / "paper_results"
    / "experiments"
    / "rq3_linux_churn_policies"
    / "rq3_linux_churn_policies.json"
)
_DEFAULT_LINUX_MERGE_CSV = (
    _REPO_ROOT
    / "paper_results"
    / "experiments"
    / "linux_merge_breakdown"
    / "merge_breakdown.csv"
)
_DEFAULT_REPOS_DIR = _REPO_ROOT / "paper_results" / "paper_repos"

_MAIN_REPOS = ["numpy", "matplotlib", "pandas", "tensorflow"]
_FALLBACK_SPANS: dict[str, str] = {
    "numpy": "2001–2026",
    "matplotlib": "2003–2026",
    "pandas": "2009–2026",
    "tensorflow": "2015–2026",
    "linux": "2005–2026",
}


def _compute_date_span(repo_path: Path) -> str | None:
    if not repo_path.exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_path), "log", "--format=%ad", "--date=format:%Y"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    years = [int(line) for line in proc.stdout.splitlines() if line.strip().isdigit()]
    if not years:
        return None
    return f"{min(years)}–{max(years)}"


def _load_csv_by_repo(path: Path) -> dict[str, dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return {row["repo"]: row for row in csv.DictReader(fh)}


def _build_rows(
    merge_pies_csv: Path,
    heseding_json: Path,
    rq3_json: Path,
    linux_merge_csv: Path,
    repos_dir: Path,
    linux_repo: Path | None,
) -> list[tuple[str, dict[str, object]]]:
    mp_rows = _load_csv_by_repo(merge_pies_csv)
    heseding = json.loads(heseding_json.read_text(encoding="utf-8"))["results"]
    rq3 = json.loads(rq3_json.read_text(encoding="utf-8"))["policies"]
    linux_merge_rows = _load_csv_by_repo(linux_merge_csv)

    out: list[tuple[str, dict[str, object]]] = []
    for repo in _MAIN_REPOS:
        mp = mp_rows[repo]
        full_dag = int(mp["total_commits"])
        first_parent = int(heseding[f"{repo}.git"]["prm"]["commits"])
        total_merges = int(mp["total_merges"])
        three_way = int(mp["clean_2parent"])
        evil = int(mp["evil_merges"])
        evil_octopus = int(mp.get("evil_octopus", 0) or 0)
        span = _compute_date_span(repos_dir / f"{repo}.git") or _FALLBACK_SPANS[repo]
        out.append(
            (
                repo,
                {
                    "span": span,
                    "full_dag": full_dag,
                    "first_parent": first_parent,
                    "total_merges": total_merges,
                    "three_way": three_way,
                    "evil": evil,
                    "evil_octopus": evil_octopus,
                    "pct_decimals": 1,
                },
            )
        )

    lm = linux_merge_rows["linux"]
    linux_span = (
        _compute_date_span(linux_repo) if linux_repo is not None else None
    ) or _FALLBACK_SPANS["linux"]
    out.append(
        (
            "linux",
            {
                "span": linux_span,
                "full_dag": int(rq3["full_dag__skip"]["commits"]),
                "first_parent": int(rq3["fp_walk__first_parent"]["commits"]),
                "total_merges": int(lm["total_merges"]),
                "three_way": int(lm["clean_2parent"]),
                "evil": int(lm["evil_merges"]),
                "evil_octopus": 0,
                "pct_decimals": 2,
            },
        )
    )
    return out


def print_table(rows: list[tuple[str, dict[str, object]]]) -> None:
    table = Table(
        title="TABLE III\nAnalyzed Repositories Commit and Merge Statistics",
        box=box.SIMPLE_HEAVY,
        show_header=True,
        header_style="bold",
    )
    table.add_column("Repository", style="cyan", no_wrap=True)
    table.add_column("Date Span", justify="center", no_wrap=True)
    table.add_column("Full-DAG", justify="right", no_wrap=True)
    table.add_column("First-Parent", justify="right", no_wrap=True)
    table.add_column("FP Share", justify="right", no_wrap=True)
    table.add_column("Total", justify="right", no_wrap=True)
    table.add_column("Three way", justify="right", no_wrap=True)
    table.add_column("Evil", justify="right", no_wrap=True)

    footnotes: list[str] = []
    for repo, info in rows:
        if repo == "linux":
            table.add_section()
        full_dag = int(info["full_dag"])
        fp = int(info["first_parent"])
        total = int(info["total_merges"])
        three_way = int(info["three_way"])
        evil = int(info["evil"])
        evil_octopus = int(info["evil_octopus"])
        dec = int(info["pct_decimals"])

        fp_pct = 100.0 * fp / full_dag if full_dag else 0.0
        tw_pct = 100.0 * three_way / total if total else 0.0
        ev_pct = 100.0 * evil / total if total else 0.0

        dagger = ""
        if evil_octopus > 0:
            dagger = "†"
            noun = "merge" if evil_octopus == 1 else "merges"
            footnotes.append(f"† Includes {evil_octopus} evil octopus {noun}.")

        table.add_row(
            repo,
            str(info["span"]),
            f"{full_dag:,}",
            f"{fp:,}",
            f"{fp_pct:.{dec}f}%",
            f"{total:,}",
            f"{three_way:,} ({tw_pct:.{dec}f}%)",
            f"{evil:,} ({ev_pct:.{dec}f}%){dagger}",
        )

    if footnotes:
        table.caption = "\n".join(footnotes)
        table.caption_justify = "left"

    console = Console()
    natural_width = Console(force_terminal=False, width=300).measure(table).maximum
    if console.width < natural_width:
        console = Console(force_terminal=False, width=natural_width)
    console.print(table)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Render Table III (Analyzed Repositories Commit and Merge Statistics)."
    )
    parser.add_argument("--merge-pies-csv", type=Path, default=_DEFAULT_MERGE_PIES_CSV)
    parser.add_argument("--heseding-json", type=Path, default=_DEFAULT_HESEDING_JSON)
    parser.add_argument("--rq3-json", type=Path, default=_DEFAULT_RQ3_JSON)
    parser.add_argument("--linux-merge-csv", type=Path, default=_DEFAULT_LINUX_MERGE_CSV)
    parser.add_argument("--repos-dir", type=Path, default=_DEFAULT_REPOS_DIR)
    parser.add_argument(
        "--linux-repo",
        type=Path,
        default=None,
        help="Optional local Linux git repo path to compute its date span live.",
    )
    args = parser.parse_args()

    for path in (
        args.merge_pies_csv,
        args.heseding_json,
        args.rq3_json,
        args.linux_merge_csv,
    ):
        if not path.exists():
            print(f"Error: required input file not found: {path}", file=sys.stderr)
            return 1

    rows = _build_rows(
        args.merge_pies_csv,
        args.heseding_json,
        args.rq3_json,
        args.linux_merge_csv,
        args.repos_dir,
        args.linux_repo,
    )
    print_table(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
