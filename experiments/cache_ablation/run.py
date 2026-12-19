"""Standalone server-side orchestrator for the PRM libgit2 cache ablation.

Usage on the benchmark server:
    python3 run.py --preflight
    python3 run.py --blocks A B --runs 1
    python3 run.py --blocks A B --runs 1 --include-smt --sample-pss
"""

from __future__ import annotations

import argparse
import csv
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from matrix import (  # noqa: E402
    DEFAULT_CHUNKSIZE,
    DEFAULT_HEAD_SHA,
    PARITY_BY_HEAD,
    Cell,
    configure_libgit2_cache,
    get_libgit2_cached_memory,
    select_cells,
)

DEFAULT_SHM_REPO = Path("/dev/shm/linux_cache_ablation")
RESULTS_DIR = HERE / "results"
STAT_KEYS = ("anon", "file", "kernel", "slab", "pagetables")


def _run(cmd: list[str], check: bool = True, timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=check, timeout=timeout)


def _dir_size_bytes(path: Path) -> int:
    try:
        out = _run(["du", "-sb", str(path)], timeout=60).stdout.strip()
        return int(out.split()[0])
    except Exception:
        return 0


def _shm_free_bytes() -> int:
    st = os.statvfs("/dev/shm")
    return int(st.f_bavail * st.f_frsize)


def _git_head(repo: Path) -> str:
    return _run(["git", "-C", str(repo), "rev-parse", "--verify", "HEAD^{commit}"]).stdout.strip()


def _detect_systemd_mode() -> str | None:
    if shutil.which("systemd-run") is None:
        return None
    if os.geteuid() == 0:
        p = _run(["systemd-run", "--scope", "--quiet", "true"], check=False, timeout=5)
        if p.returncode == 0:
            return "system"
    if shutil.which("sudo") is not None:
        p = _run(["sudo", "-n", "systemd-run", "--scope", "--quiet", "true"], check=False, timeout=5)
        if p.returncode == 0:
            return "sudo-system"
    p = _run(["systemd-run", "--user", "--scope", "--quiet", "true"], check=False, timeout=5)
    if p.returncode == 0:
        return "user"
    return None


def _detect_perf() -> tuple[bool, str]:
    if shutil.which("perf") is None:
        return False, "perf binary not found"
    paranoid_path = Path("/proc/sys/kernel/perf_event_paranoid")
    paranoid = paranoid_path.read_text(encoding="utf-8").strip() if paranoid_path.exists() else "unknown"
    if os.geteuid() == 0:
        return True, f"root (perf_event_paranoid={paranoid})"
    if shutil.which("sudo") is not None:
        p = _run(["sudo", "-n", "perf", "stat", "-e", "cycles", "--", "true"], check=False, timeout=5)
        if p.returncode == 0:
            return True, f"sudo (perf_event_paranoid={paranoid})"
    p = _run(["perf", "stat", "-e", "cycles", "--", "true"], check=False, timeout=5)
    if p.returncode == 0:
        return True, f"user (perf_event_paranoid={paranoid})"
    return False, f"permission denied (perf_event_paranoid={paranoid})"


def _parse_lscpu_topology() -> list[dict[str, int]]:
    out = _run(["lscpu", "-e=CPU,CORE,SOCKET,NODE"]).stdout.strip().splitlines()
    rows: list[dict[str, int]] = []
    for line in out[1:]:
        parts = line.split()
        if len(parts) < 4:
            continue
        rows.append(
            {
                "cpu": int(parts[0]),
                "core": int(parts[1]),
                "socket": int(parts[2]),
                "node": int(parts[3]),
            }
        )
    return rows


def _select_pin_cpus(topology: list[dict[str, int]], workers: int, mode: str) -> tuple[str, dict[str, object]]:
    """Select balanced physical-only or sibling-packed CPU lists aware of socket/NUMA."""
    by_core: dict[tuple[int, int, int], list[int]] = {}
    for row in topology:
        key = (row["socket"], row["node"], row["core"])
        by_core.setdefault(key, []).append(row["cpu"])
    for key in by_core:
        by_core[key].sort()

    nodes = sorted({k[1] for k in by_core})
    cores_by_node: dict[int, list[tuple[tuple[int, int, int], list[int]]]] = {n: [] for n in nodes}
    for key in sorted(by_core):
        cores_by_node[key[1]].append((key, by_core[key]))

    selected: list[int] = []
    node_counts: dict[int, int] = {n: 0 for n in nodes}

    if mode == "phys":
        # Pick 1 logical thread per distinct physical core, round-robin across NUMA nodes.
        max_len = max(len(v) for v in cores_by_node.values())
        for i in range(max_len):
            for n in nodes:
                if len(selected) >= workers:
                    break
                if i < len(cores_by_node[n]):
                    _, cpus = cores_by_node[n][i]
                    selected.append(cpus[0])
                    node_counts[n] += 1
    elif mode == "smt":
        # Pick sibling pairs (2 threads per physical core), round-robin across NUMA nodes.
        max_len = max(len(v) for v in cores_by_node.values())
        for i in range(max_len):
            for n in nodes:
                if len(selected) >= workers:
                    break
                if i < len(cores_by_node[n]):
                    _, cpus = cores_by_node[n][i]
                    for cpu in cpus:
                        if len(selected) >= workers:
                            break
                        selected.append(cpu)
                        node_counts[n] += 1
    else:
        raise ValueError(f"Unknown pin mode: {mode}")

    if len(selected) != workers:
        raise RuntimeError(f"Could not select {workers} CPUs for pin_mode={mode} (got {len(selected)})")

    selected.sort()
    cpu_list = ",".join(str(c) for c in selected)
    return cpu_list, {"mode": mode, "cpu_list": cpu_list, "node_counts": node_counts}


def _parse_memory_stat(text: str) -> dict[str, int]:
    parsed: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in STAT_KEYS and parts[1].isdigit():
            parsed[parts[0]] = int(parts[1])
    return parsed


def _parse_perf_outputs(report_txt: str, stat_txt: str) -> dict[str, object]:
    cache_pct = 0.0
    zlib_pct = 0.0
    for line in report_txt.splitlines():
        m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)%\s+\S+\s+\S+\s+\[.\]\s+(.+)$", line)
        if not m:
            continue
        pct = float(m.group(1))
        sym = m.group(2).strip()
        if any(tok in sym for tok in ("git_oid_equal", "cache_store", "git_cache_get")):
            cache_pct += pct
        if any(tok in sym.lower() for tok in ("inflate", "zlib", "adler32", "libz")):
            zlib_pct += pct

    def _extract_counter(name: str) -> int | None:
        pat = re.compile(rf"^\s*([0-9,]+)\s+{re.escape(name)}\b", re.MULTILINE)
        m = pat.search(stat_txt)
        return int(m.group(1).replace(",", "")) if m else None

    cycles = _extract_counter("cycles")
    instructions = _extract_counter("instructions")
    llc_loads = _extract_counter("LLC-loads")
    llc_misses = _extract_counter("LLC-load-misses")
    ipc = round(instructions / cycles, 4) if (cycles and instructions is not None) else None
    llc_miss_rate = round(llc_misses / llc_loads, 6) if (llc_loads and llc_misses is not None) else None

    return {
        "git_cache_symbols_pct": round(cache_pct, 3),
        "zlib_inflate_symbols_pct": round(zlib_pct, 3),
        "cycles": cycles,
        "instructions": instructions,
        "ipc": ipc,
        "llc_loads": llc_loads,
        "llc_load_misses": llc_misses,
        "llc_load_miss_rate": llc_miss_rate,
    }


def _find_cgroup_dir(pid: int, expected_unit: str | None = None) -> Path | None:
    cg_file = Path(f"/proc/{pid}/cgroup")
    try:
        for line in cg_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("0::"):
                rel = line.split("::", 1)[1].strip()
                if rel and rel != "/":
                    cg_dir = Path("/sys/fs/cgroup") / rel.lstrip("/")
                    if expected_unit is not None and cg_dir.name != expected_unit:
                        return None
                    return cg_dir
    except OSError:
        return None
    return None


def _sample_cgroup_pss_bytes(cg_dir: Path) -> tuple[int, int] | None:
    procs_file = cg_dir / "cgroup.procs"
    if not procs_file.exists():
        return None
    total_pss_kb = 0
    total_pss_anon_kb = 0
    matched = 0
    try:
        pids = procs_file.read_text(encoding="utf-8").split()
    except OSError:
        return None
    for pid in pids:
        try:
            smaps = Path(f"/proc/{pid}/smaps_rollup").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        matched += 1
        for line in smaps.splitlines():
            if line.startswith("Pss:"):
                total_pss_kb += int(line.split()[1])
            elif line.startswith("Pss_Anon:"):
                total_pss_anon_kb += int(line.split()[1])
    if matched == 0:
        return None
    return total_pss_kb * 1024, total_pss_anon_kb * 1024


def _parse_sar_iowait(text: str) -> float | None:
    vals: list[float] = []
    for line in text.splitlines():
        if "all" not in line:
            continue
        parts = line.split()
        # Typical sar -u format: time AM/PM CPU %user %nice %system %iowait %steal %idle
        if "all" in parts:
            idx = parts.index("all")
            if len(parts) > idx + 4:
                try:
                    vals.append(float(parts[idx + 4]))
                except ValueError:
                    continue
    if not vals:
        return None
    return round(sum(vals) / len(vals), 3)


def _stage_repo(source_repo: Path, shm_repo: Path, expected_head: str) -> Path:
    if not source_repo.exists():
        raise FileNotFoundError(f"Source repo does not exist: {source_repo}")
    src_head = _git_head(source_repo)
    if src_head != expected_head:
        raise RuntimeError(f"Source repo HEAD {src_head} != expected {expected_head}")

    if shm_repo.exists():
        try:
            if _git_head(shm_repo) == expected_head:
                print(f"[stage] Reusing {shm_repo} (HEAD={expected_head[:12]})", flush=True)
                return shm_repo
        except Exception:
            pass
        print(f"[stage] Removing stale {shm_repo}", flush=True)
        shutil.rmtree(shm_repo)

    src_size = _dir_size_bytes(source_repo)
    free_shm = _shm_free_bytes()
    headroom = int(src_size * 1.15)
    if free_shm < headroom:
        raise RuntimeError(
            f"Insufficient /dev/shm headroom: free={free_shm / (1024**3):.1f} GiB, "
            f"needed>={headroom / (1024**3):.1f} GiB"
        )

    print(
        f"[stage] Copying {source_repo} ({src_size / (1024**3):.1f} GiB) -> {shm_repo} "
        f"(free={free_shm / (1024**3):.1f} GiB)",
        flush=True,
    )
    shutil.copytree(source_repo, shm_repo, symlinks=True)
    staged_head = _git_head(shm_repo)
    if staged_head != expected_head:
        raise RuntimeError(f"Staged repo HEAD mismatch: {staged_head} != {expected_head}")
    return shm_repo


def _preflight(args: argparse.Namespace) -> int:
    print("=== cache_ablation preflight ===", flush=True)
    source_repo = Path(args.repo)
    shm_repo = Path(args.shm_repo)
    src_size = _dir_size_bytes(source_repo) if source_repo.exists() else 0
    free_shm = _shm_free_bytes()
    print(f"source_repo: {source_repo} (exists={source_repo.exists()}, size={src_size / (1024**3):.2f} GiB)")
    if source_repo.exists():
        print(f"source_head: {_git_head(source_repo)} (expected={args.head}, parity_registered={args.head in PARITY_BY_HEAD})")
    print(f"dev_shm: free={free_shm / (1024**3):.2f} GiB, target={shm_repo} (exists={shm_repo.exists()})")

    systemd_mode = _detect_systemd_mode()
    print(f"systemd_run_mode: {systemd_mode}")

    has_sar = shutil.which("sar") is not None
    print(f"sar_available: {has_sar}")

    perf_ok, perf_reason = _detect_perf()
    print(f"perf_available: {perf_ok} ({perf_reason})")

    try:
        topo = _parse_lscpu_topology()
        _, phys_meta = _select_pin_cpus(topo, 48, "phys")
        _, smt_meta = _select_pin_cpus(topo, 48, "smt")
        print(f"lscpu_logical_cpus: {len(topo)}")
        print(f"pin_48_phys: {phys_meta}")
        print(f"pin_48_smt: {smt_meta}")
    except Exception as exc:
        print(f"lscpu_topology_error: {exc}")

    if shutil.which("numactl") is not None:
        print("numactl_hardware:")
        print(_run(["numactl", "--hardware"], check=False).stdout.strip())
    else:
        print("numactl_hardware: not installed")

    for pkg in ("pyrepositoryminer", "pygit2"):
        try:
            ver = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            ver = "NOT INSTALLED"
        print(f"package {pkg}: {ver}")

    # Verify pygit2 cache disable behavior on installed bindings
    try:
        configure_libgit2_cache("off")
        after_off = get_libgit2_cached_memory()
        print(f"pygit2_cache_off_check: {after_off} (ok={after_off['current_bytes'] == 0 and after_off['allowed_bytes'] == 0})")
    except Exception as exc:
        print(f"pygit2_cache_off_check_error: {exc}")

    return 0


def _write_summaries(results_dir: Path, records: list[dict[str, object]]) -> None:
    if not records:
        return
    csv_path = results_dir / "summary.csv"
    fieldnames = [
        "run_id",
        "block",
        "rep",
        "workers",
        "cache_mib",
        "chunksize",
        "wall_s",
        "work_wall_s",
        "throughput_cps",
        "commits",
        "additions",
        "deletions",
        "parity_checked",
        "cgroup_memory_peak_gib",
        "peak_anon_gib",
        "peak_file_gib",
        "peak_slab_gib",
        "peak_pagetables_gib",
        "peak_pss_gib",
        "peak_pss_anon_gib",
        "max_worker_cached_mib",
        "iowait_pct",
        "perf_status",
        "perf_ipc",
        "perf_git_cache_pct",
        "perf_zlib_pct",
        "perf_llc_miss_rate",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        for r in records:
            ms = r.get("peak_memory_stat") or {}
            wm = r.get("worker_meta") or {}
            ps = r.get("perf_summary") or {}
            w.writerow(
                {
                    "run_id": r["run_id"],
                    "block": r["block"],
                    "rep": r["rep"],
                    "workers": r["workers"],
                    "cache_mib": r["cache_mib"],
                    "chunksize": r["chunksize"],
                    "wall_s": r["wall_s"],
                    "work_wall_s": r["work_wall_s"],
                    "throughput_cps": r["throughput_cps"],
                    "commits": r["commits"],
                    "additions": r["additions"],
                    "deletions": r["deletions"],
                    "parity_checked": r["parity_checked"],
                    "cgroup_memory_peak_gib": _bytes_to_gib(r.get("cgroup_memory_peak_bytes")),
                    "peak_anon_gib": _bytes_to_gib(ms.get("anon")),
                    "peak_file_gib": _bytes_to_gib(ms.get("file")),
                    "peak_slab_gib": _bytes_to_gib(ms.get("slab")),
                    "peak_pagetables_gib": _bytes_to_gib(ms.get("pagetables")),
                    "peak_pss_gib": _bytes_to_gib(r.get("peak_pss_bytes")),
                    "peak_pss_anon_gib": _bytes_to_gib(r.get("peak_pss_anon_bytes")),
                    "max_worker_cached_mib": round(wm.get("max_cached_current_bytes", 0) / (1024**2), 2),
                    "iowait_pct": r.get("iowait_pct"),
                    "perf_status": r.get("perf_status"),
                    "perf_ipc": ps.get("ipc"),
                    "perf_git_cache_pct": ps.get("git_cache_symbols_pct"),
                    "perf_zlib_pct": ps.get("zlib_inflate_symbols_pct"),
                    "perf_llc_miss_rate": ps.get("llc_load_miss_rate"),
                }
            )

    md_path = results_dir / "summary.md"
    lines = [
        "# cache_ablation Summary",
        "",
        "| Run ID | Block | Workers | Cache (MiB) | Wall (s) | Throughput (c/s) | cgroup Peak (GiB) | Anon Peak (GiB) | File Peak (GiB) | iowait (%) | perf IPC | git_cache (%) |",
        "| :--- | :---: | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in records:
        ms = r.get("peak_memory_stat") or {}
        ps = r.get("perf_summary") or {}
        lines.append(
            f"| `{r['run_id']}` | {r['block']} | {r['workers']} | `{r['cache_mib']}` | "
            f"{r['work_wall_s']:.1f} | {r['throughput_cps']:.1f} | "
            f"{_bytes_to_gib(r.get('cgroup_memory_peak_bytes'))} | "
            f"{_bytes_to_gib(ms.get('anon'))} | "
            f"{_bytes_to_gib(ms.get('file'))} | "
            f"{r.get('iowait_pct') if r.get('iowait_pct') is not None else '-'} | "
            f"{ps.get('ipc') if ps.get('ipc') is not None else '-'} | "
            f"{ps.get('git_cache_symbols_pct') if ps.get('git_cache_symbols_pct') is not None else '-'} |"
        )
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _bytes_to_gib(val: object) -> str:
    if val is None or not isinstance(val, (int, float)):
        return ""
    return f"{val / (1024**3):.2f}"


def _run_cell(
    cell: Cell,
    rep: int,
    repo_path: Path,
    args: argparse.Namespace,
    systemd_mode: str,
    perf_ok: bool,
    perf_reason: str,
    topology: list[dict[str, int]] | None,
) -> dict[str, object]:
    tag = cell.run_id if args.runs == 1 else f"{cell.run_id}_r{rep}"
    unit = f"prm-ablation-{tag}-{uuid.uuid4().hex[:6]}"
    out_json = RESULTS_DIR / f"{tag}.json"
    ready_file = RESULTS_DIR / f".{tag}.ready"
    if ready_file.exists():
        ready_file.unlink()

    pin_meta = None
    cmd_prefix: list[str] = []
    if systemd_mode == "sudo-system":
        cmd_prefix.extend(["sudo", "-n"])
    cmd_prefix.extend(["systemd-run"])
    if systemd_mode == "user":
        cmd_prefix.append("--user")
    cmd_prefix.extend(
        [
            "--scope",
            f"--unit={unit}",
            "-p",
            "MemoryAccounting=yes",
            "-p",
            "CPUAccounting=yes",
            f"--setenv=PRM_LIBGIT2_CACHE_MIB={cell.cache_mib}",
            f"--setenv=PYTHONPATH={HERE}",
        ]
    )
    if cell.pin_mode is not None:
        if not topology:
            topology = _parse_lscpu_topology()
        cpu_list, pin_meta = _select_pin_cpus(topology, cell.workers, cell.pin_mode)
        cmd_prefix.extend(["taskset", "-c", cpu_list])

    cmd = cmd_prefix + [
        sys.executable,
        str(HERE / "run_prm_ablation.py"),
        "--repo",
        str(repo_path),
        "--head",
        args.head,
        "--workers",
        str(cell.workers),
        "--cache-mib",
        cell.cache_mib,
        "--chunksize",
        str(args.chunksize),
        "--out",
        str(out_json),
        "--ready-file",
        str(ready_file),
        "--post-pause-s",
        "1.0",
    ]

    print(f"\n[run] Starting {tag}: workers={cell.workers} cache_mib={cell.cache_mib} chunksize={args.chunksize} pin={pin_meta}", flush=True)

    # Optional sar background capture
    sar_proc: subprocess.Popen[str] | None = None
    if shutil.which("sar") is not None:
        sar_proc = subprocess.Popen(
            ["sar", "-u", "5"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )

    proc = subprocess.Popen(cmd)

    # Continuous 1 Hz cgroup v2 monitor
    stop_event = threading.Event()
    cg_state: dict[str, object] = {
        "cg_dir": None,
        "peak_bytes": None,
        "peak_current_bytes": 0,
        "peak_memory_stat": {},
        "peak_pss_bytes": None,
        "peak_pss_anon_bytes": None,
        "samples": 0,
    }

    def _snapshot(cg_dir: Path, sample_pss: bool) -> None:
        try:
            peak_txt = (cg_dir / "memory.peak").read_text(encoding="utf-8").strip()
            if peak_txt.isdigit():
                val = int(peak_txt)
                prev = cg_state["peak_bytes"]
                if prev is None or val > int(prev):
                    cg_state["peak_bytes"] = val
        except OSError:
            pass
        try:
            cur_txt = (cg_dir / "memory.current").read_text(encoding="utf-8").strip()
            cur = int(cur_txt) if cur_txt.isdigit() else 0
            stat_txt = (cg_dir / "memory.stat").read_text(encoding="utf-8")
            if cur >= int(cg_state["peak_current_bytes"]):
                cg_state["peak_current_bytes"] = cur
                cg_state["peak_memory_stat"] = _parse_memory_stat(stat_txt)
        except OSError:
            pass
        if sample_pss:
            pss = _sample_cgroup_pss_bytes(cg_dir)
            if pss is not None:
                tot_pss, tot_anon = pss
                if cg_state["peak_pss_bytes"] is None or tot_pss > int(cg_state["peak_pss_bytes"]):
                    cg_state["peak_pss_bytes"] = tot_pss
                if cg_state["peak_pss_anon_bytes"] is None or tot_anon > int(cg_state["peak_pss_anon_bytes"]):
                    cg_state["peak_pss_anon_bytes"] = tot_anon
        cg_state["samples"] = int(cg_state["samples"]) + 1

    expected_unit = f"{unit}.scope"

    def _monitor_loop() -> None:
        cg_dir: Path | None = None
        tick = 0
        while not stop_event.is_set():
            if cg_dir is None:
                cg_dir = _find_cgroup_dir(proc.pid, expected_unit=expected_unit)
                if cg_dir is not None:
                    cg_state["cg_dir"] = str(cg_dir)
            if cg_dir is not None and cg_dir.exists():
                _snapshot(cg_dir, sample_pss=(args.sample_pss and tick % 5 == 0))
            if ready_file.exists() and cg_dir is not None and cg_dir.exists():
                # Take final snapshot right before the driver exits the scope
                _snapshot(cg_dir, sample_pss=args.sample_pss)
                break
            tick += 1
            stop_event.wait(1.0)

    mon = threading.Thread(target=_monitor_loop, daemon=True)
    mon.start()

    # Optional mid-run perf sampling
    perf_summary: dict[str, object] = {}
    perf_status = "skipped: --no-perf" if args.no_perf else (f"skipped: {perf_reason}" if not perf_ok else "pending")
    perf_delay = args.perf_delay_s if args.perf_delay_s is not None else cell.default_perf_delay_s
    perf_thread: threading.Thread | None = None

    def _perf_worker() -> None:
        nonlocal perf_summary, perf_status
        if stop_event.wait(perf_delay):
            perf_status = "skipped: run ended before perf_delay"
            return
        cg_dir_str = cg_state["cg_dir"]
        if not cg_dir_str or not Path(str(cg_dir_str)).exists():
            perf_status = "skipped: cgroup path unavailable"
            return
        cg_rel = str(Path(str(cg_dir_str)).relative_to("/sys/fs/cgroup"))
        perf_prefix = ["sudo", "-n"] if (os.geteuid() != 0 and "sudo" in perf_reason) else []
        with tempfile.TemporaryDirectory(prefix=f"perf_{tag}_") as tmp_dir:
            data_file = Path(tmp_dir) / "perf.data"
            stat_txt = ""
            report_txt = ""
            try:
                _run(
                    perf_prefix
                    + [
                        "perf",
                        "record",
                        "-F",
                        "99",
                        "-g",
                        "-e",
                        "cycles",
                        f"--cgroup={cg_rel}",
                        "-a",
                        "-o",
                        str(data_file),
                        "--",
                        "sleep",
                        str(args.perf_duration_s),
                    ],
                    check=True,
                    timeout=args.perf_duration_s + 30,
                )
                rep_proc = _run(
                    perf_prefix
                    + ["perf", "report", "-i", str(data_file), "--stdio", "--no-children", "--percent-limit", "1.0"],
                    check=True,
                    timeout=60,
                )
                report_txt = rep_proc.stdout
                stat_proc = _run(
                    perf_prefix
                    + [
                        "perf",
                        "stat",
                        "-e",
                        "cycles,instructions,cache-references,cache-misses,LLC-loads,LLC-load-misses,dTLB-load-misses",
                        f"--cgroup={cg_rel}",
                        "-a",
                        "--",
                        "sleep",
                        str(args.perf_duration_s),
                    ],
                    check=False,
                    timeout=args.perf_duration_s + 30,
                )
                stat_txt = (stat_proc.stdout or "") + "\n" + (stat_proc.stderr or "")
                perf_summary = _parse_perf_outputs(report_txt, stat_txt)
                perf_status = "ok"
            except Exception as exc:
                perf_status = f"failed: {exc}"

    if not args.no_perf and perf_ok:
        perf_thread = threading.Thread(target=_perf_worker, daemon=True)
        perf_thread.start()

    rc = proc.wait()
    stop_event.set()
    mon.join(timeout=5)
    if perf_thread is not None:
        perf_thread.join(timeout=5)

    iowait_pct = None
    if sar_proc is not None:
        sar_proc.terminate()
        try:
            sar_out, _ = sar_proc.communicate(timeout=5)
            iowait_pct = _parse_sar_iowait(sar_out)
        except Exception:
            sar_proc.kill()

    if ready_file.exists():
        ready_file.unlink()

    if rc != 0:
        raise RuntimeError(f"Cell {tag} exited with non-zero status {rc}")

    record = json.loads(out_json.read_text(encoding="utf-8"))
    record.update(
        {
            "run_id": cell.run_id,
            "block": cell.block,
            "rep": rep,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "pin_meta": pin_meta,
            "systemd_mode": systemd_mode,
            "cgroup_path": cg_state["cg_dir"],
            "cgroup_samples": cg_state["samples"],
            "cgroup_memory_peak_bytes": cg_state["peak_bytes"],
            "peak_memory_stat": cg_state["peak_memory_stat"],
            "peak_pss_bytes": cg_state["peak_pss_bytes"],
            "peak_pss_anon_bytes": cg_state["peak_pss_anon_bytes"],
            "iowait_pct": iowait_pct,
            "perf_status": perf_status,
            "perf_delay_s": perf_delay,
            "perf_summary": perf_summary,
        }
    )
    out_json.write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(
        f"[run] Done {tag}: work={record['work_wall_s']:.1f}s cps={record['throughput_cps']:.1f} "
        f"peak={_bytes_to_gib(record['cgroup_memory_peak_bytes'])} GiB perf={perf_status}",
        flush=True,
    )
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description="Standalone PRM libgit2 cache ablation runner.")
    parser.add_argument("--preflight", action="store_true", help="Inspect host readiness and exit.")
    parser.add_argument("--repo", required=True, help="Source Linux repo path.")
    parser.add_argument("--shm-repo", default=str(DEFAULT_SHM_REPO), help="RAM-staged repo path on /dev/shm.")
    parser.add_argument("--head", default=DEFAULT_HEAD_SHA, help="Expected 40-char HEAD commit SHA.")
    parser.add_argument("--blocks", nargs="+", default=["A", "B"], help="Matrix blocks to run (default: A B).")
    parser.add_argument("--runs", type=int, default=1, help="Repetitions per cell (default: 1).")
    parser.add_argument("--include-smt", action="store_true", help="Include 48t_off_phys and 48t_off_smt.")
    parser.add_argument("--only", nargs="*", default=None, help="Run only specific run IDs.")
    parser.add_argument("--chunksize", type=int, default=DEFAULT_CHUNKSIZE)
    parser.add_argument("--sample-pss", action="store_true", help="Enable 5s /proc/<pid>/smaps_rollup PSS polling.")
    parser.add_argument("--no-perf", action="store_true", help="Disable mid-run perf sampling.")
    parser.add_argument("--perf-delay-s", type=int, default=None, help="Override proportional perf delay (s).")
    parser.add_argument("--perf-duration-s", type=int, default=20, help="perf record/stat window length (s).")
    args = parser.parse_args()

    if args.preflight:
        return _preflight(args)

    systemd_mode = _detect_systemd_mode()
    if systemd_mode is None:
        raise RuntimeError("systemd-run (--scope or --user --scope) is required for cgroup v2 memory accounting.")

    perf_ok, perf_reason = _detect_perf()
    cells = select_cells(blocks=args.blocks, include_smt=args.include_smt, only_ids=args.only)
    topology = _parse_lscpu_topology() if any(c.pin_mode for c in cells) else None
    repo_path = _stage_repo(Path(args.repo), Path(args.shm_repo), args.head)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, object]] = []
    for cell in cells:
        for rep in range(1, args.runs + 1):
            rec = _run_cell(cell, rep, repo_path, args, systemd_mode, perf_ok, perf_reason, topology)
            records.append(rec)
            _write_summaries(RESULTS_DIR, records)

    print(f"\n[done] Wrote {len(records)} run(s) and summaries to {RESULTS_DIR}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
