# Commit Iteration Throughput — Fig. 3 (Heseding et al., MSR '22)

Reproduces **Section 4.1 & Figure 3** of Heseding, Scheibel, and Döllner (*"Tooling for Time- and Space-efficient git Repository Mining"*, MSR '22) on `numpy`, `pandas`, `matplotlib`, and `tensorflow`, comparing `PyDriller`, `pyrepositoryminer` (both paper default and full-DAG), `pygit2`, `git-cli` (`git rev-list HEAD`), and **`drill-rs` (`git2` and streaming `gix`, release build)**.

## Experimental Protocol
- **Full bare clones on RAM disk**: Clones full histories of `numpy`, `pandas`, `matplotlib`, and `tensorflow` into `.cache/repos/` and stages them onto `/dev/shm/heseding2022_commit_iter` (`staged_on_dev_shm = true`; unconditionally deleted in `try ... finally`), with hardlinked `--no-checkout` working clones for `PyDriller`.
- **Fresh subprocess isolation**: Every contender executes in a separate Python or CLI subprocess (`1` warmup + `3` measured runs) so libgit2/`gix`/Python allocator caches do not leak across runs (`drill_rs_build_mode = release`).
- **Commit-count parity check**: `pyrepositoryminer commits` defaults to `simplify_first_parent=True` (traversing first-parent linear history only), whereas `PyDriller`, `pygit2`, `git-cli`, `pyrepositoryminer --no-simplify-first-parent`, and `drill-rs` walk the full HEAD DAG (**exact parity**: `42,720` on `numpy`, `40,062` on `pandas`, `55,741` on `matplotlib`, `204,992` on `tensorflow`).

## Reproduced vs. Paper Results (Mean of 3 Measured Runs)

| Repository | Tool / Mode | Commits Walked | Mean Time (s) | Throughput (commits/s) | Speedup vs PyDriller | Paper Fig. 3 Reference (commits/s) |
|---|---|---:|---:|---:|---:|---|
| `numpy` | `pydriller` | 42,720 | 1.6525 ± 0.0832 | 25,852.05 | 1.00x | ~5,750 (`17,122` commits) |
| `numpy` | `pyrepositoryminer (paper-default)` | 20,648 | 0.3438 ± 0.0091 | 60,055.60 | 2.32x | ~31,400 (`17,122` commits) |
| `numpy` | `pyrepositoryminer (full-dag)` | 42,720 | 0.5514 ± 0.0105 | 77,481.09 | 3.00x | — |
| `numpy` | `pygit2` | 42,720 | 0.3785 ± 0.0077 | 112,875.57 | 4.37x | — |
| `numpy` | `git-cli` | 42,720 | **0.1963 ± 0.0062** | **217,670.64** | **8.42x** | — |
| `numpy` | **`drill-rs (git2)`** | 42,720 | 0.5193 ± 0.0019 | 82,270.54 | 3.18x | — |
| `numpy` | **`drill-rs (gix, stream)`** | 42,720 | 0.2166 ± 0.0049 | 197,203.60 | 7.63x | — |
| `pandas` | `pydriller` | 40,062 | 1.8568 ± 0.1291 | 21,575.82 | 1.00x | ~4,983 (`25,464` commits) |
| `pandas` | `pyrepositoryminer (paper-default)` | 35,188 | 0.4477 ± 0.0055 | 78,595.46 | 3.64x | ~27,625 (`25,464` commits) |
| `pandas` | `pyrepositoryminer (full-dag)` | 40,062 | 0.5109 ± 0.0262 | 78,413.18 | 3.63x | — |
| `pandas` | `pygit2` | 40,062 | 0.4162 ± 0.0197 | 96,246.36 | 4.46x | — |
| `pandas` | `git-cli` | 40,062 | **0.2017 ± 0.0036** | **198,589.35** | **9.20x** | — |
| `pandas` | **`drill-rs (git2)`** | 40,062 | 0.5081 ± 0.0218 | 78,842.75 | 3.65x | — |
| `pandas` | **`drill-rs (gix, stream)`** | 40,062 | 0.2341 ± 0.0088 | 171,123.35 | 7.93x | — |
| `matplotlib` | `pydriller` | 55,741 | 2.1386 ± 0.0717 | 26,063.87 | 1.00x | ~7,109 (`17,183` commits) |
| `matplotlib` | `pyrepositoryminer (paper-default)` | 19,420 | 0.3107 ± 0.0239 | 62,510.95 | 2.40x | ~35,604 (`17,183` commits) |
| `matplotlib` | `pyrepositoryminer (full-dag)` | 55,741 | 0.6257 ± 0.0044 | 89,083.32 | 3.42x | — |
| `matplotlib` | `pygit2` | 55,741 | 0.4528 ± 0.0012 | 123,114.69 | 4.72x | — |
| `matplotlib` | `git-cli` | 55,741 | **0.2420 ± 0.0028** | **230,344.02** | **8.84x** | — |
| `matplotlib` | **`drill-rs (git2)`** | 55,741 | 0.6306 ± 0.0094 | 88,391.61 | 3.39x | — |
| `matplotlib` | **`drill-rs (gix, stream)`** | 55,741 | 0.2723 ± 0.0077 | 204,681.06 | 7.85x | — |
| `tensorflow` | `pydriller` | 204,992 | 9.5922 ± 0.4642 | 21,370.71 | 1.00x | ~6,155 (`76,299` commits) |
| `tensorflow` | `pyrepositoryminer (paper-default)` | 146,860 | 1.6652 ± 0.0947 | 88,193.71 | 4.13x | ~28,899 (`76,299` commits) |
| `tensorflow` | `pyrepositoryminer (full-dag)` | 204,992 | 2.6173 ± 0.3053 | 78,323.39 | 3.66x | — |
| `tensorflow` | `pygit2` | 204,992 | 1.7129 ± 0.2178 | 119,676.43 | 5.60x | — |
| `tensorflow` | `git-cli` | 204,992 | **1.0539 ± 0.0760** | **194,504.86** | **9.10x** | — |
| `tensorflow` | **`drill-rs (git2)`** | 204,992 | 2.6451 ± 0.1276 | 77,499.38 | 3.63x | — |
| `tensorflow` | **`drill-rs (gix, stream)`** | 204,992 | 1.1447 ± 0.1780 | 179,081.90 | 8.38x | — |

- **Mean full-DAG speedup vs `PyDriller`**: `pyrepositoryminer (full-dag)` = **`3.43x`**, `drill-rs (git2)` = **`3.46x`**, `pygit2` = **`4.79x`**, **`drill-rs (gix, stream)`** = **`7.95x`** (`171.1k–204.7k` commits/s), and raw `git-cli` (`git rev-list HEAD` outputting SHAs only) = **`8.89x`** (`194.5k–230.3k` commits/s).

## How to Run
```bash
nix develop --command bash -c '
  maturin develop --release &&
  python3 reproduction_studies/heseding2022_commit_iteration_throughput/run_experiment.py
'
```

## Files & Outputs
- [`run_experiment.py`](run_experiment.py)
- [`results/results.csv`](results/results.csv), [`results/results.json`](results/results.json)
- Plot (standard + `_single_col` in PNG/SVG/PDF): [`results/fig3_commit_iteration_throughput.png`](results/fig3_commit_iteration_throughput.png)
