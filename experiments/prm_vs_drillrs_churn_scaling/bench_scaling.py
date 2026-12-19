"""Multi-core churn scaling harness comparing drill-rs (gix) vs. pyrepositoryminer (prm)."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

STUDY_DIR = Path(__file__).resolve().parent


def _run_cmd(cmd: list[str], cwd: Path | None = None) -> str:
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _resolve_head(repo_path: Path) -> tuple[str, str]:
    try:
        branch_ref = _run_cmd(["git", "-C", str(repo_path), "symbolic-ref", "-q", "HEAD"])
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"Repository HEAD at {repo_path} is detached; checkout a named branch.") from exc
    head_sha = _run_cmd(["git", "-C", str(repo_path), "rev-parse", "--verify", "HEAD^{commit}"])
    return branch_ref, head_sha


def _has_systemd_user_scope() -> bool:
    if shutil.which("systemd-run") is None:
        return False
    try:
        proc = subprocess.run(
            ["systemd-run", "--user", "--scope", "--quiet", "true"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _sample_pgid_smaps_rollup_kb(pgid: int) -> tuple[int, int] | None:
    total_pss = 0
    total_pss_anon = 0
    matched = 0
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        pid = entry.name
        try:
            stat_txt = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="ignore")
            rparen = stat_txt.rfind(")")
            if rparen == -1:
                continue
            fields = stat_txt[rparen + 2 :].split()
            if len(fields) < 3 or int(fields[2]) != pgid:
                continue
            smaps = Path(f"/proc/{pid}/smaps_rollup").read_text(encoding="utf-8", errors="ignore")
        except (FileNotFoundError, ProcessLookupError, PermissionError, ValueError):
            continue
        matched += 1
        for line in smaps.splitlines():
            if line.startswith("Pss:"):
                total_pss += int(line.split()[1])
            elif line.startswith("Pss_Anon:"):
                total_pss_anon += int(line.split()[1])
    if matched == 0:
        return None
    return total_pss, total_pss_anon


def _read_cgroup_memory_peak_kb(unit_name: str) -> int | None:
    try:
        out = _run_cmd(["systemctl", "--user", "show", "-p", "MemoryPeak", "--value", f"{unit_name}.scope"])
        if out and out.isdigit():
            return int(out) // 1024
    except Exception:
        pass
    return None


def _collect_env_metadata(repo_path: Path) -> dict[str, object]:
    cpu_model = platform.processor() or "unknown"
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    except Exception:
        pass

    ram_gib = 0
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                kb = int(line.split()[1])
                ram_gib = round(kb / (1024 * 1024))
                break
    except Exception:
        pass

    try:
        drill_ver = importlib.metadata.version("drill_rs")
    except Exception:
        drill_ver = "unknown"
    try:
        git_sha = _run_cmd(["git", "-C", str(STUDY_DIR.parent.parent), "rev-parse", "--short", "HEAD"])
        drill_ver_full = f"{drill_ver} ({git_sha})"
    except Exception:
        drill_ver_full = drill_ver

    try:
        prm_ver = importlib.metadata.version("pyrepositoryminer")
    except Exception:
        prm_ver = "unknown"

    return {
        "hostname": platform.node(),
        "os": platform.platform(),
        "cpu_model": cpu_model,
        "logical_cpus": os.cpu_count() or 1,
        "ram_gib": ram_gib,
        "python_version": platform.python_version(),
        "drill_rs_version": drill_ver_full,
        "prm_version": prm_ver,
    }


def _atomic_write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _run_worker(
    tool: str,
    repo_path: Path,
    head_sha: str,
    threads: int,
    timeout_s: int,
    use_systemd_scope: bool,
    memory_probe: str = "proc_smaps_rollup",
) -> dict[str, object]:
    module = "workers.run_drill_rs" if tool == "drill-rs" else "workers.run_prm"
    unit_name = f"churn-bench-{tool}-{threads}-{uuid.uuid4().hex[:8]}"
    base_cmd = [
        sys.executable,
        "-m",
        module,
        "--repo",
        str(repo_path),
        "--head",
        head_sha,
        "--threads",
        str(threads),
    ]
    mem_file: Path | None = None
    if use_systemd_scope:
        fd, tmp_mem = tempfile.mkstemp(prefix="churn_mem_")
        os.close(fd)
        mem_file = Path(tmp_mem)
        wrapper_py = (
            "import pathlib, subprocess, sys; "
            "rc = subprocess.call(sys.argv[2:]); "
            "cg = pathlib.Path('/proc/self/cgroup').read_text().strip().splitlines()[-1].split(':', 2)[-1]; "
            "mp = pathlib.Path('/sys/fs/cgroup' + cg + '/memory.peak'); "
            "(pathlib.Path(sys.argv[1]).write_text(mp.read_text().strip()) if mp.exists() else None); "
            "sys.exit(rc)"
        )
        cmd = [
            "systemd-run",
            "--user",
            "--scope",
            "--quiet",
            f"--unit={unit_name}",
            "--collect",
            "-p",
            "MemoryAccounting=yes",
            "--",
            sys.executable,
            "-c",
            wrapper_py,
            str(mem_file),
            *base_cmd,
        ]
    else:
        cmd = base_cmd

    env = os.environ.copy()
    if tool == "drill-rs":
        env["RAYON_NUM_THREADS"] = str(threads)

    t0 = time.perf_counter()
    proc = subprocess.Popen(
        cmd,
        cwd=str(STUDY_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )

    timed_out = False
    reap_done = threading.Event()
    peak_pss_kb = 0
    peak_pss_anon_kb = 0

    def _smaps_poller() -> None:
        nonlocal peak_pss_kb, peak_pss_anon_kb
        while not reap_done.is_set():
            sample = _sample_pgid_smaps_rollup_kb(proc.pid)
            if sample is not None:
                pss, pss_anon = sample
                if pss > peak_pss_kb:
                    peak_pss_kb = pss
                if pss_anon > peak_pss_anon_kb:
                    peak_pss_anon_kb = pss_anon
            reap_done.wait(0.15)

    poller_thread: threading.Thread | None = None
    if memory_probe == "proc_smaps_rollup":
        poller_thread = threading.Thread(target=_smaps_poller, daemon=True)
        poller_thread.start()

    def _kill_group() -> None:
        nonlocal timed_out
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        if not reap_done.wait(5.0):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    timer = threading.Timer(timeout_s, _kill_group)
    timer.start()
    try:
        _, status, rusage = os.wait4(proc.pid, 0)
    finally:
        reap_done.set()
        timer.cancel()
        if poller_thread is not None:
            poller_thread.join(timeout=1.0)

    total_wall_s = time.perf_counter() - t0
    stdout = proc.stdout.read() if proc.stdout else ""
    stderr = proc.stderr.read() if proc.stderr else ""
    if proc.stdout:
        proc.stdout.close()
    if proc.stderr:
        proc.stderr.close()

    peak_single_kb = int(rusage.ru_maxrss)
    peak_total_kb: int | None = None
    if mem_file is not None:
        try:
            txt = mem_file.read_text(encoding="utf-8").strip()
            if txt.isdigit():
                peak_total_kb = int(txt) // 1024
        except Exception:
            pass
        finally:
            try:
                mem_file.unlink()
            except OSError:
                pass

    if timed_out:
        return {
            "status": "timeout",
            "total_wall_s": round(total_wall_s, 4),
            "memory_probe": memory_probe,
            "peak_rss_single_proc_kb": peak_single_kb,
            "peak_rss_total_kb": peak_total_kb,
            "peak_pss_kb": peak_pss_kb if memory_probe == "proc_smaps_rollup" else None,
            "peak_pss_anon_kb": peak_pss_anon_kb if memory_probe == "proc_smaps_rollup" else None,
            "stderr_tail": stderr.strip().splitlines()[-5:] if stderr else [],
        }

    rc = os.waitstatus_to_exitcode(status)
    if rc != 0:
        raise RuntimeError(f"Worker {module} failed (rc={rc}):\n{stderr}\n{stdout}")

    if stderr.strip():
        print(stderr.strip(), file=sys.stderr, flush=True)

    payload = json.loads(stdout.strip().splitlines()[-1])
    commits = int(payload["commits"])
    work_wall_s = float(payload["work_wall_s"])
    return {
        "status": "ok",
        "commits": commits,
        "additions": int(payload["additions"]),
        "deletions": int(payload["deletions"]),
        "work_wall_s": round(work_wall_s, 4),
        "total_wall_s": round(total_wall_s, 4),
        "throughput_cps": round(commits / max(1e-9, work_wall_s), 2),
        "memory_probe": memory_probe,
        "peak_rss_single_proc_kb": peak_single_kb,
        "peak_rss_total_kb": peak_total_kb,
        "peak_pss_kb": peak_pss_kb if memory_probe == "proc_smaps_rollup" else None,
        "peak_pss_anon_kb": peak_pss_anon_kb if memory_probe == "proc_smaps_rollup" else None,
        "worker_meta": {k: v for k, v in payload.items() if k not in {"commits", "additions", "deletions", "work_wall_s"}},
    }


def _compute_parity(runs: list[dict[str, object]]) -> dict[str, object]:
    ok_runs = [r for r in runs if r.get("status") == "ok" and not r.get("is_warmup")]
    by_tool: dict[str, list[dict[str, object]]] = {}
    for r in ok_runs:
        by_tool.setdefault(str(r["tool"]), []).append(r)

    determinism_ok = True
    tool_tuples: dict[str, tuple[int, int, int]] = {}
    for tool, t_runs in by_tool.items():
        vals = {(int(r["commits"]), int(r["additions"]), int(r["deletions"])) for r in t_runs}
        if len(vals) > 1:
            determinism_ok = False
        if vals:
            tool_tuples[tool] = next(iter(vals))

    parity: dict[str, object] = {"internal_determinism_ok": determinism_ok}
    if "drill-rs" in tool_tuples and "prm" in tool_tuples:
        dc, da, dd = tool_tuples["drill-rs"]
        pc, pa, pd = tool_tuples["prm"]
        delta_c = dc - pc
        delta_a = da - pa
        delta_d = dd - pd
        parity.update(
            {
                "drill_rs_vs_prm_commits_delta": delta_c,
                "drill_rs_vs_prm_additions_delta": delta_a,
                "drill_rs_vs_prm_deletions_delta": delta_d,
                "drill_rs_vs_prm_net_delta": delta_a - delta_d,
            }
        )
        if delta_c != 0:
            raise AssertionError(f"Commit count mismatch between drill-rs ({dc}) and prm ({pc})!")
    if not determinism_ok:
        raise AssertionError(f"Intra-tool determinism check failed across thread counts: {by_tool}")
    return parity


def main() -> int:
    parser = argparse.ArgumentParser(description="Multi-core churn scaling benchmark: drill-rs vs. pyrepositoryminer.")
    parser.add_argument("--repo", required=True, type=Path, help="Path to local Git repository (bare or non-bare).")
    parser.add_argument("--threads", default="1,2,4,8,16,24,32,48,64,96", help="Comma-separated thread counts.")
    parser.add_argument("--runs", type=int, default=5, help="Measured runs per (tool, threads) pair.")
    parser.add_argument("--warmup", type=int, default=1, help="Warmup runs per (tool, threads) pair.")
    parser.add_argument("--tools", default="drill-rs,prm", help="Comma-separated subset of drill-rs,prm.")
    parser.add_argument("--stage-dir", type=Path, default=None, help="Optional RAM-disk staging directory.")
    parser.add_argument("--timeout", type=int, default=7200, help="Per-run timeout in seconds (default: 7200).")
    parser.add_argument("--resume", action="store_true", help="Resume from existing --out JSON, skipping completed runs.")
    parser.add_argument("--memory-probe", choices=["auto", "cgroup", "smaps"], default="auto", help="Memory accounting mode.")
    parser.add_argument("--out", required=True, type=Path, help="Output JSON path.")
    args = parser.parse_args()

    threads_list = [int(x.strip()) for x in args.threads.split(",") if x.strip()]
    tools_list = [x.strip() for x in args.tools.split(",") if x.strip()]
    for t in tools_list:
        if t not in ("drill-rs", "prm"):
            raise ValueError(f"Unsupported tool: {t!r}")

    src_repo = args.repo.resolve()
    branch_ref, head_sha = _resolve_head(src_repo)
    repo_name = src_repo.name.removesuffix(".git")
    if args.memory_probe == "cgroup":
        use_systemd_scope = True
        memory_probe_mode = "systemd_cgroup"
    elif args.memory_probe == "smaps":
        use_systemd_scope = False
        memory_probe_mode = "proc_smaps_rollup"
    else:
        use_systemd_scope = _has_systemd_user_scope()
        memory_probe_mode = "systemd_cgroup" if use_systemd_scope else "proc_smaps_rollup"

    benchmark_meta = {
        "repo_name": repo_name,
        "source_path": str(src_repo),
        "staged_in_ram": args.stage_dir is not None,
        "branch_ref": branch_ref,
        "head_sha": head_sha,
        "traversal": "full_dag",
        "merge_policy": "first_parent",
        "rename_tracking": False,
        "threads": threads_list,
        "warmup_runs": args.warmup,
        "measured_runs": args.runs,
        "timeout_s": args.timeout,
        "cgroup_memory_peak": use_systemd_scope,
        "memory_probe": memory_probe_mode,
    }

    runs_data: list[dict[str, object]] = []
    if args.resume and args.out.exists():
        existing = json.loads(args.out.read_text(encoding="utf-8"))
        prev_bench = existing.get("benchmark", {})
        for key in ("head_sha", "repo_name", "traversal", "merge_policy", "rename_tracking"):
            if prev_bench.get(key) != benchmark_meta[key]:
                raise RuntimeError(
                    f"--resume config mismatch for {key}: existing={prev_bench.get(key)!r} vs current={benchmark_meta[key]!r}"
                )
        runs_data = list(existing.get("runs", []))

    completed_measured: dict[tuple[str, int], set[int]] = {}
    for r in runs_data:
        if not r.get("is_warmup"):
            completed_measured.setdefault((str(r["tool"]), int(r["threads"])), set()).add(int(r["run_idx"]))

    staged_repo: Path | None = None

    def _cleanup_stage(*_args: object) -> None:
        if staged_repo is not None and staged_repo.exists():
            shutil.rmtree(staged_repo, ignore_errors=True)

    prev_int = signal.signal(signal.SIGINT, lambda s, f: (_cleanup_stage(), sys.exit(130)))
    prev_term = signal.signal(signal.SIGTERM, lambda s, f: (_cleanup_stage(), sys.exit(143)))

    try:
        if args.stage_dir is not None:
            args.stage_dir.mkdir(parents=True, exist_ok=True)
            staged_repo = args.stage_dir / f"{repo_name}.git"
            shutil.rmtree(staged_repo, ignore_errors=True)
            _run_cmd(["git", "clone", "--bare", str(src_repo), str(staged_repo)])
            active_repo = staged_repo
        else:
            active_repo = src_repo

        env_meta = _collect_env_metadata(active_repo)

        for tool in tools_list:
            for th in threads_list:
                done_indices = completed_measured.get((tool, th), set())
                if len(done_indices) >= args.runs:
                    print(f"[skip] {tool} threads={th} already completed ({len(done_indices)}/{args.runs})", flush=True)
                    continue

                if not done_indices:
                    for w_idx in range(args.warmup):
                        res = _run_worker(tool, active_repo, head_sha, th, args.timeout, use_systemd_scope, memory_probe_mode)
                        res.update({"tool": tool, "threads": th, "run_idx": w_idx, "is_warmup": True})
                        runs_data.append(res)
                        print(f"[warmup] {tool} th={th} #{w_idx}: {res['status']} ({res.get('work_wall_s', res['total_wall_s'])}s)", flush=True)

                for r_idx in range(args.runs):
                    if r_idx in done_indices:
                        continue
                    res = _run_worker(tool, active_repo, head_sha, th, args.timeout, use_systemd_scope, memory_probe_mode)
                    res.update({"tool": tool, "threads": th, "run_idx": r_idx, "is_warmup": False})
                    runs_data.append(res)
                    print(
                        f"[run] {tool} th={th} #{r_idx}: {res['status']} "
                        f"work={res.get('work_wall_s', res['total_wall_s'])}s "
                        f"cps={res.get('throughput_cps', 0)}",
                        flush=True,
                    )

                parity = _compute_parity(runs_data)
                out_doc = {
                    "schema_version": 1,
                    "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "environment": env_meta,
                    "benchmark": benchmark_meta,
                    "parity": parity,
                    "runs": runs_data,
                }
                _atomic_write_json(args.out, out_doc)
    finally:
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)
        _cleanup_stage()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
