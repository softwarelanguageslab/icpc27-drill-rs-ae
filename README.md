# Artifacts

Below are two ways to re-create the tables and figures in the paper.

## Requirements

This artifact assumes Linux or macOS (although we have not tried it on the latter). Windows is not supported; it may be possible to run the experiments in WSL2, but *we give no guarantees of that being the case*.

On a standard Linux distribution, you will need:

- `git`
- Rust >= 1.95 (for `drill-rs`)
- `maturin >= 1.9, < 2.0` (for the Python bindings of `drill-rs`)
- Python >= 3.12 (for `pyrepositoryminer` and the experiment scripts)
- A C compiler, `pkg-config`, and OpenSSL development headers (if building `git2` / `pygit2` from source)

If you use Nix with flakes, you can use the provided `flake.nix` (`nix develop`) to enter a development shell with all dependencies installed.

### Installing `drill-rs` and Python dependencies

Create and activate a virtual environment, then build `drill-rs` in release mode and install the experiment dependencies (`bench` extra in `vendor/drill-rs/pyproject.toml`: `pydriller`, `pyrepositoryminer`, `gitpython`, `pygit2`, `rich`, `matplotlib`):

```bash
python3 -m venv .venv # or: uv venv .venv
source .venv/bin/activate
pip install "maturin>=1.9,<2.0"
maturin develop --release -m vendor/drill-rs/Cargo.toml --extras bench
```

## Re-create the tables and figures

### Table III: Analyzed repositories commit and merge statistics

To quickly re-render Table III from the precomputed results under `paper_results/`:

```bash
python3 experiments/repo_stats/print_table.py
```

By default, date spans for `numpy`, `matplotlib`, `pandas`, and `tensorflow` are computed live from `paper_results/paper_repos/*.git` (with fallback to the paper's recorded spans). You can override any input with `--merge-pies-csv`, `--heseding-json`, `--rq3-json`, `--linux-merge-csv`, `--repos-dir`, or `--linux-repo`.

### Table IV: Synthetic topology ground truth and tool parity matrix

To quickly re-render Table IV from the precomputed paper results (`paper_results/experiments/synthetic_repos/results.csv`):

```bash
python3 experiments/synthetic_repos/helpers/print_table.py paper_results/experiments/synthetic_repos/results.csv
```

If no path is provided, the script defaults to `paper_results/experiments/synthetic_repos/results.csv`. It also accepts `--backend {gix,git2}` (default: `gix`) and `--seed <int>` (when a CSV contains multiple seeds).

### Table V & Figure 4: DAG coverage and commit-iteration throughput (`heseding`)

To quickly re-render Table V from the precomputed results (`paper_results/heseding/results_heseding.json`):

```bash
python3 reproduction_studies/heseding2022_commit_iteration_throughput/print_table.py \
  paper_results/heseding/results_heseding.json
```

To re-plot Figure 4 (output files `fig3_commit_iteration_throughput.{png,svg,pdf}` and `fig3_commit_iteration_throughput_single_col.{png,svg,pdf}`) from the same JSON into `results/heseding/` (automatically including the `drill-rs (libgit2)` series from `--ablation-json`, which defaults to `paper_results/experiments/backend_ablation/results.json`):

```bash
python3 reproduction_studies/heseding2022_commit_iteration_throughput/plot.py \
  --input paper_results/heseding/results_heseding.json \
  --ablation-json paper_results/experiments/backend_ablation/results.json \
  --output-dir results/heseding
```

If no path is provided to `print_table.py`, it defaults to `paper_results/heseding/results_heseding.json`.

### Figure 5: Multi-core churn scaling (`prm_vs_drillrs_churn_scaling`)

To quickly re-plot Figure 5 (output files `fig1_churn_scaling.{png,svg,pdf}`, `fig1_churn_scaling_single_col.{png,svg,pdf}`) and regenerate `fig1_churn_scaling_summary.csv` from `paper_results/experiments/prm_vs_drillrs_churn_scaling/results_linux.json` into `results/prm_vs_drillrs_churn_scaling/`:

```bash
python3 experiments/prm_vs_drillrs_churn_scaling/plot_scaling.py \
  --in paper_results/experiments/prm_vs_drillrs_churn_scaling/results_linux.json \
  --out-dir results/prm_vs_drillrs_churn_scaling
```

### Table VI: PRM libgit2 cache ablation (`cache_ablation`)

To quickly regenerate the Table VI summaries (`summary.{csv,md}`) and plot the companion figures (`fig_cache_ablation.{png,svg,pdf}`, `fig_cache_ablation_single_col.{png,svg,pdf}`) into `results/cache_ablation/` from the saved JSON files in `paper_results/experiments/cache_ablation/`:

```bash
python3 experiments/cache_ablation/plot_ablation.py \
  --input-dir paper_results/experiments/cache_ablation \
  --output-dir results/cache_ablation
```

### Table VII: Linux kernel churn across traversal & merge policies (`rq3_linux_churn_policies`)

There is no figure/plot script for Table VII; the precomputed results live in `paper_results/experiments/rq3_linux_churn_policies/rq3_linux_churn_policies.json` (and `rq3_net.log`).

### Supplementary: Merge-type breakdown pie charts (`merge_pies`, not in PDF)

This plot is not included as a figure in the paper PDF, but its underlying `merge_breakdown.csv` feeds **Table III**. To quickly re-plot the IEEEtran pie charts (`fig2_merge_types_pie.{png,svg,pdf}` and `fig2_merge_types_pie_single_col.{png,svg,pdf}`) from `paper_results/experiments/merge_pies/merge_breakdown.csv` without modifying `paper_results/`:

```bash
mkdir -p results/merge_pies
cp paper_results/experiments/merge_pies/merge_breakdown.csv results/merge_pies/
python3 experiments/merge_pies/run_merge_pies.py \
  --replot \
  --output-dir results/merge_pies
```

### Supplementary: Backend ablation (`backend_ablation`, feeds Figure 4)

Not a standalone figure in the paper PDF; its `drill-rs (git2)` data provides the `drill-rs (libgit2)` series in **Figure 4**. To quickly re-plot `fig_backend_ablation.{png,svg,pdf}` and `fig_backend_ablation_single_col.{png,svg,pdf}` from `paper_results/experiments/backend_ablation/results.json` into `results/backend_ablation/`:

```bash
python3 experiments/backend_ablation/plot_ablation.py \
  --input paper_results/experiments/backend_ablation/results.json \
  --output-dir results/backend_ablation
```

## Re-run the experiments

### Prerequisite: Fetch the repository submodules

The four smaller repositories (`matplotlib`, `numpy`, `pandas`, `tensorflow`) are tracked as Git submodules pinned to the exact commits used in the paper under `paper_results/paper_repos/`. Clone with `--recurse-submodules`, or initialize them after cloning:

```bash
git submodule update --init --recursive
```

This checks out `paper_results/paper_repos/{matplotlib,numpy,pandas,tensorflow}.git` at the pinned commits:
- `matplotlib`: `8aff9c314b5d3d1ff2cd3c47b0ab49bd7b1fc217`
- `numpy`: `c7ec8415ddf60962cea8a183baaaa25fca4aea35`
- `pandas`: `b38d356c4ab4817bb9e13345f2b8890b87d4ff9d`
- `tensorflow`: `a86837ad7199ba73acbf9441ab2851ca9326e806`

### Prerequisite: Linux kernel repository (for Linux-based experiments)

The four smaller repositories (`numpy`, `matplotlib`, `pandas`, `tensorflow`) are tracked as submodules under `paper_results/paper_repos/`. The Linux kernel repository is not bundled; to re-run **Table III** (Linux date span / merge breakdown), **Figure 5 (`prm_vs_drillrs_churn_scaling`)**, **Table VI (`cache_ablation`)**, or **Table VII (`rq3_linux_churn_policies`)** from scratch, clone it and pin `HEAD` to the commit recorded in `paper_results/experiments/rq3_linux_churn_policies/rq3_linux_churn_policies.json`:

```bash
git clone --bare https://github.com/torvalds/linux.git /path/to/linux.git
git -C /path/to/linux.git update-ref refs/heads/master 07aa4b02beee4a457f4d96b3a26d1a51faa2538f
git -C /path/to/linux.git symbolic-ref HEAD refs/heads/master
```

### Table III: Analyzed repositories commit and merge statistics (from scratch)

Table III aggregates outputs from the experiments below:
1. Run **Supplementary: `merge_pies`** below to produce `results/merge_pies/merge_breakdown.csv`.
2. Run **Table V & Figure 4 (`heseding`)** below to produce `results/heseding/results_heseding.json` (used for the first-parent commit counts).
3. Run **Table VII (`rq3_linux_churn_policies`)** below to produce `results/rq3_linux_churn_policies/rq3_linux_churn_policies.json` (used for Linux commit counts).
4. Compute the Linux merge breakdown with `experiments/merge_pies/run_merge_pies_drill.py --repo-paths /path/to/linux.git --output-dir results/linux_merge_pies`.

Then render Table III from the freshly generated files:

```bash
python3 experiments/repo_stats/print_table.py \
  --merge-pies-csv results/merge_pies/merge_breakdown.csv \
  --heseding-json results/heseding/results_heseding.json \
  --rq3-json results/rq3_linux_churn_policies/rq3_linux_churn_policies.json \
  --linux-merge-csv results/linux_merge_pies/merge_breakdown.csv \
  --repos-dir paper_results/paper_repos \
  --linux-repo /path/to/linux.git
```

### Table IV: Synthetic topology ground truth and tool parity matrix (from scratch)

The synthetic repositories are not committed to Git (re-running with `--seed 42` reproduces the exact repositories used in the paper). To only regenerate the repositories:

```bash
python3 experiments/synthetic_repos/generate_repos.py \
  --seed 42 \
  --output-dir results/synthetic_repos/repos
```

To generate the synthetic repositories, run all tool/policy traversals, and save the CSV:

```bash
python3 experiments/synthetic_repos/run_experiment.py \
  --seed 42 \
  --backend gix \
  --output-dir results/synthetic_repos/repos \
  --csv results/synthetic_repos/results.csv
```

Then render Table IV from the freshly generated CSV:

```bash
python3 experiments/synthetic_repos/helpers/print_table.py results/synthetic_repos/results.csv
```

### Supplementary: Merge-type breakdown pie charts (`merge_pies`, from scratch)

Compute the full-history merge classification across `pandas`, `numpy`, `matplotlib`, and `tensorflow` using `drill-rs` and regenerate the CSV (used by **Table III**), JSON, and pie charts:

```bash
python3 experiments/merge_pies/run_merge_pies.py \
  --cache-dir paper_results/paper_repos \
  --backend gix \
  --output-dir results/merge_pies
```

You can restrict the repositories with `--repos <name>...` or adjust parallelism with `--threads <n>`. (Note: `tensorflow` dominates runtime, taking ~15 minutes on a multi-core machine.)

### Table V & Figure 4: DAG coverage and commit-iteration throughput (from scratch)

Run the Heseding et al. (MSR '22) commit-iteration benchmark across the four repositories (the paper reports medians over 80 runs):

```bash
python3 reproduction_studies/heseding2022_commit_iteration_throughput/run.py \
  --runs 80 \
  --repos-folder paper_results/paper_repos \
  --output results/heseding/results_heseding.json
```

Then render Table V and plot Figure 4 from the freshly generated JSON:

```bash
python3 reproduction_studies/heseding2022_commit_iteration_throughput/print_table.py \
  results/heseding/results_heseding.json
python3 reproduction_studies/heseding2022_commit_iteration_throughput/plot.py \
  --input results/heseding/results_heseding.json \
  --ablation-json results/backend_ablation/results.json \
  --output-dir results/heseding
```

### Supplementary: Backend ablation (`backend_ablation`, from scratch; feeds Figure 4)

Compare `drill-rs` with `gix` vs. `git2` backends across the cached repositories (its `git2` runs supply the `drill-rs (libgit2)` series in **Figure 4**):

```bash
python3 experiments/backend_ablation/run_ablation.py \
  --cache-dir paper_results/paper_repos \
  --mode commit_dag \
  --traversal-policy full_dag \
  --warmups 1 \
  --runs 5 \
  --output-dir results/backend_ablation
```

Then plot the figures from the newly generated JSON:

```bash
python3 experiments/backend_ablation/plot_ablation.py \
  --input results/backend_ablation/results.json \
  --output-dir results/backend_ablation
```

### Figure 5: Multi-core churn scaling (`prm_vs_drillrs_churn_scaling`, from scratch)

Run the scaling benchmark comparing `drill-rs` and `pyrepositoryminer` across thread/worker counts against a local Linux kernel repository (or any other local Git repository):

```bash
python3 experiments/prm_vs_drillrs_churn_scaling/bench_scaling.py \
  --repo /path/to/linux.git \
  --threads 1,2,4,8,16,24,32,48,64,96 \
  --runs 5 \
  --warmup 1 \
  --out results/prm_vs_drillrs_churn_scaling/results_linux.json
```

Optional flags include `--tools drill-rs,prm`, `--stage-dir <ramdisk-dir>`, `--memory-probe {auto,cgroup,smaps}`, `--timeout <seconds>`, and `--resume`.

Then summarize and plot Figure 5 from the newly generated JSON:

```bash
python3 experiments/prm_vs_drillrs_churn_scaling/plot_scaling.py \
  --in results/prm_vs_drillrs_churn_scaling/results_linux.json \
  --out-dir results/prm_vs_drillrs_churn_scaling
```

### Table VI: PRM libgit2 cache ablation (`cache_ablation`, from scratch)

This benchmark requires `systemd-run` (cgroup v2 memory accounting) and a local Linux kernel repository checked out at the expected commit (check with `--preflight` first):

```bash
python3 experiments/cache_ablation/run.py --preflight --repo /path/to/linux
python3 experiments/cache_ablation/run.py \
  --repo /path/to/linux \
  --blocks A B \
  --runs 1
```

Optional flags include `--shm-repo <path>` (default: `/dev/shm/linux_cache_ablation`), `--head <sha>`, `--only <run_id>...`, `--include-smt`, `--sample-pss`, and `--no-perf`. Outputs (`*.json`, `summary.csv`, `summary.md`) are written to `experiments/cache_ablation/results/`.

Then plot the companion figures and regenerate Table VI summaries from the newly generated JSON files:

```bash
python3 experiments/cache_ablation/plot_ablation.py \
  --input-dir experiments/cache_ablation/results \
  --output-dir results/cache_ablation
```

### Table VII: Linux kernel churn across traversal & merge policies (`rq3_linux_churn_policies`, from scratch)

Run `drill-rs` across `fp_walk__first_parent`, `full_dag__skip`, and `full_dag__net` on a local Linux kernel repository:

```bash
python3 experiments/rq3_linux_churn_policies/run_rq3_kernel_churn.py \
  --repo /path/to/linux \
  --net-threads 48 \
  --out results/rq3_linux_churn_policies/rq3_linux_churn_policies.json
```

The script automatically resumes from an existing `--out` JSON (checking `HEAD` SHA consistency). Set `RAYON_NUM_THREADS` (default: `96`) to control parallelism for the `first_parent` and `skip` passes.
