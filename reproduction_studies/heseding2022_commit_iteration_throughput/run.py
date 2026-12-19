import argparse
import dataclasses
import itertools
import json
import subprocess
import sys
import time
from pathlib import Path

import drill_rs
import pydriller
from rich.bar import Bar
from rich.console import Console
from rich.table import Table

try:
    from .common import BASELINE, DEFAULT_NUMBER_OF_RUNS, DEFAULT_OUTPUT, summarize_runs
except ImportError:
    from common import BASELINE, DEFAULT_NUMBER_OF_RUNS, DEFAULT_OUTPUT, summarize_runs


@dataclasses.dataclass
class BenchOutput:
    duration: float
    cps: float
    nb_commits: int


def shm_bare_repo(repo_path: Path, use_cache: bool = True) -> Path:
    """Create a bare repository in shared memory and return its path."""
    shm_path = Path("/dev/shm") / repo_path.name
    if shm_path.exists():
        if use_cache:
            return shm_path

        # else remove the existing shm repo and re-clone
        subprocess.run(["rm", "-rf", str(shm_path)], check=True)
    subprocess.run(
        [
            "git",
            "clone",
            "--bare",
            "--single-branch",  # oly explore master
            str(repo_path),
            str(shm_path),
        ],
        check=True,
    )
    return shm_path


def run_git_cli(repo_path: Path) -> BenchOutput:
    before: float = time.monotonic()
    commits = subprocess.run(
        ["git", "-C", str(repo_path), "rev-list", "HEAD"],
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    after: float = time.monotonic()
    return BenchOutput(
        duration=after - before,
        cps=len(commits.stdout.splitlines()) / (after - before),
        nb_commits=len(commits.stdout.splitlines()),
    )


def run_drillrs(repo_path: Path, backend: str = "gix") -> BenchOutput:
    before: float = time.monotonic()
    commits: list[drill_rs.CommitBridge] = [
        *drill_rs.iter_commits(
            str(repo_path),
            backend=backend,  # type: ignore[arg-type]
            include_files=False,
            include_stats=False,
        )
    ]
    after: float = time.monotonic()
    duration: float = after - before
    nb_commits: int = len(commits)
    return BenchOutput(duration, cps=nb_commits / duration, nb_commits=nb_commits)


def run_drillrs_git2(repo_path: Path) -> BenchOutput:
    return run_drillrs(repo_path, backend="git2")


def run_pydriller(repo_path: Path) -> BenchOutput:
    before: float = time.monotonic()
    commits: list[pydriller.Commit] = [
        *pydriller.Repository(repo_path).traverse_commits()
    ]  # force evaluation
    after: float = time.monotonic()
    duration: float = after - before
    nb_commits: int = len(commits)
    return BenchOutput(duration, cps=nb_commits / duration, nb_commits=nb_commits)


def run_prm(repo_path: Path, paper_default: bool = True) -> BenchOutput:
    """
    Heseding et al. paper default traversal does not traverse as many commits as the other two libraries
    """

    commits_cmd = ["pyrepositoryminer", "commits", str(repo_path)]
    if not paper_default:
        commits_cmd.append("--no-simplify-first-parent")

    before: float = time.monotonic()
    branch = subprocess.Popen(
        ["pyrepositoryminer", "branch", "--no-remote", str(repo_path)],
        stdout=subprocess.PIPE,
    )

    commits = subprocess.Popen(
        commits_cmd, stdin=branch.stdout, stdout=subprocess.PIPE, text=True
    )
    if branch.stdout is not None:
        branch.stdout.close()
    output, _ = commits.communicate()
    branch.wait()

    after: float = time.monotonic()
    duration: float = after - before
    nb_commits: int = len(output.splitlines())

    return BenchOutput(duration, cps=nb_commits / duration, nb_commits=nb_commits)


def run_prm_fair(repo_path: Path) -> BenchOutput:
    return run_prm(repo_path, paper_default=False)


def render_summary(
    repos: list[Path],
    workload_names: list[str],
    durations: dict[str, dict[str, list[float]]],
    cps_runs: dict[str, dict[str, list[float]]],
    commits_count: dict[str, dict[str, int]],
    runs: int,
) -> None:
    """Render a rich summary table with throughput bars for each repository."""
    console = Console()
    console.print()

    for repo in repos:
        duration_stats = {
            name: summarize_runs(durations[repo.name][name]) for name in workload_names
        }
        med_cps = {
            name: summarize_runs(cps_runs[repo.name][name])[0]
            for name in workload_names
        }
        max_cps = max(med_cps.values(), default=0.0)
        baseline_duration = duration_stats.get(BASELINE, (0.0, 0.0))[0]

        table = Table(
            title=f"{repo.name} ({runs} runs)",
            show_header=True,
            header_style="bold cyan",
        )
        table.add_column("Workload", style="bold", no_wrap=True)
        table.add_column("Commits", justify="right", no_wrap=True)
        table.add_column("Median (s)", justify="right", no_wrap=True)
        table.add_column("Std Dev (s)", justify="right", no_wrap=True)
        table.add_column("Throughput", width=16)
        table.add_column(f"vs {BASELINE}", justify="right", no_wrap=True)

        for name in workload_names:
            med_duration, std_duration = duration_stats[name]
            cps = med_cps[name]
            is_drill = name in ("drill-rs", "drill-rs (git2)")
            is_baseline = name == BASELINE
            style = "green" if name == "drill-rs" else ("cyan" if name == "drill-rs (git2)" else ("dim" if is_baseline else ""))
            bar = Bar(
                size=max_cps if max_cps > 0 else 1.0,
                begin=0.0,
                end=cps,
                width=16,
                color="green" if name == "drill-rs" else "cyan",
            )
            if is_baseline:
                rel = "1.0x"
            elif baseline_duration > 0 and med_duration > 0:
                rel = f"{baseline_duration / med_duration:.1f}x"
            else:
                rel = "-"

            table.add_row(
                name,
                f"{commits_count[repo.name][name]:,}",
                f"{med_duration:.4f}",
                f"{std_duration:.4f}",
                bar,
                rel,
                style=style,
            )

        console.print(table)


def save_results(
    output_path: Path,
    repos: list[Path],
    workload_names: list[str],
    durations: dict[str, dict[str, list[float]]],
    cps_runs: dict[str, dict[str, list[float]]],
    commits_count: dict[str, dict[str, int]],
    runs: int,
) -> None:
    """Write benchmark results and summary statistics to a JSON file."""
    results: dict[str, dict[str, object]] = {}
    for repo in repos:
        duration_stats = {
            name: summarize_runs(durations[repo.name][name]) for name in workload_names
        }
        baseline_duration = duration_stats.get(BASELINE, (0.0, 0.0))[0]
        repo_results: dict[str, object] = {}
        for name in workload_names:
            d_runs = durations[repo.name][name]
            med_duration, std_duration = duration_stats[name]
            med_cps, _ = summarize_runs(cps_runs[repo.name][name])
            speedup = (
                1.0
                if name == BASELINE
                else (
                    baseline_duration / med_duration
                    if baseline_duration > 0 and med_duration > 0
                    else None
                )
            )
            repo_results[name] = {
                "commits": commits_count[repo.name][name],
                "median_duration_s": med_duration,
                "std_duration_s": std_duration,
                "median_cps": med_cps,
                "speedup_vs_pydriller": speedup,
                "durations_s": d_runs,
                "cps": cps_runs[repo.name][name],
            }
        results[repo.name] = repo_results

    payload = {
        "runs": runs,
        "baseline": BASELINE,
        "results": results,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def main() -> int:

    parser = argparse.ArgumentParser(
        description="Run commit traversal throughput experiments on a repository"
    )
    parser.add_argument(
        "--repos-folder",
        type=Path,
        default=Path("reproduction_studies/.cache/repos"),
        help="Path to the folder containing the repositories to analyze",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Path to the output JSON file (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=DEFAULT_NUMBER_OF_RUNS,
        help=f"Number of runs to perform for each workload (default: {DEFAULT_NUMBER_OF_RUNS})",
    )

    args = parser.parse_args()

    repos: list[Path] = sorted(args.repos_folder.glob("*.git"))
    if not repos:
        print(f"No *.git repositories found in {args.repos_folder}", file=sys.stderr)
        return 1

    workloads = [
        ("prm", run_prm),
        ("prm_fair", run_prm_fair),
        ("git cli", run_git_cli),
        ("pydriller", run_pydriller),
        ("drill-rs", run_drillrs),
        ("drill-rs (git2)", run_drillrs_git2),
    ]
    workload_names = [name for name, _ in workloads]

    durations: dict[str, dict[str, list[float]]] = {
        repo.name: {name: [] for name in workload_names} for repo in repos
    }
    cps_runs: dict[str, dict[str, list[float]]] = {
        repo.name: {name: [] for name in workload_names} for repo in repos
    }
    commits_count: dict[str, dict[str, int]] = {
        repo.name: {name: 0 for name in workload_names} for repo in repos
    }

    for run_idx in range(args.runs):
        for repo, (name, workload) in itertools.product(repos, workloads):
            bench_output: BenchOutput = workload(shm_bare_repo(repo))
            durations[repo.name][name].append(bench_output.duration)
            cps_runs[repo.name][name].append(bench_output.cps)
            commits_count[repo.name][name] = bench_output.nb_commits
            print(
                f"[run {run_idx + 1}/{args.runs}] {repo.name} {name} duration : {bench_output.duration} s, "
                f"{bench_output.cps} cps, {bench_output.nb_commits} commits"
            )

    render_summary(repos, workload_names, durations, cps_runs, commits_count, args.runs)
    save_results(
        args.output,
        repos,
        workload_names,
        durations,
        cps_runs,
        commits_count,
        args.runs,
    )

    return 0


if __name__ == "__main__":
    sys.exit(main())
