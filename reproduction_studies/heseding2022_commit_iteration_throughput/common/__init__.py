import dataclasses
from pathlib import Path

import numpy as np

BASELINE: str = "pydriller"
DEFAULT_OUTPUT: Path = Path("results_heseding.json")
DEFAULT_NUMBER_OF_RUNS: int = 5


@dataclasses.dataclass(frozen=True)
class ContenderSpec:
    key: str
    label: str
    color: str
    hatch: str


CONTENDER_SPECS: list[ContenderSpec] = [
    ContenderSpec("pydriller", "PyDriller", "#D55E00", "//"),
    ContenderSpec("prm", "PRM (default)", "#E69F00", ".."),
    ContenderSpec("prm_fair", "PRM (FD)", "#56B4E9", "xx"),
    ContenderSpec("git cli", "git-cli (rev-list)", "#882255", "--"),
    ContenderSpec("drill-rs", "drill-rs (gix)", "#009E73", ""),
    ContenderSpec("drill-rs (git2)", "drill-rs (libgit2)", "#0072B2", "\\\\"),
]


def summarize_runs(values: list[float]) -> tuple[float, float]:
    """Return (median, sample_std_dev) for a list of run measurements."""
    if not values:
        return 0.0, 0.0
    arr = np.asarray(values, dtype=float)
    med = float(np.median(arr))
    std = float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0
    return med, std


HESEDING_NUMBERS: dict[str, dict[str, int]] = {
    "numpy": {"pydriller": 6_778, "prm": 28_442},
    "pandas": {"pydriller": 7_109, "prm": 30_496},
    "matplotlib": {"pydriller": 4_983, "prm": 27_625},
    "tensorflow": {"pydriller": 6_763, "prm": 35_604},
}
