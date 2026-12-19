"""Custom pyrepositoryminer NativeTreeMetric with per-PID cache/commit telemetry.

Note: libgit2 cache options are configured ONCE in the parent process before fork()
by `run_prm_ablation.py` (never inside `analyze()`). This module only observes and
logs `GIT_OPT_GET_CACHED_MEMORY` before the first commit and at worker exit.
"""

from __future__ import annotations

import atexit
import json
import os
import time
from pathlib import Path
from typing import Iterable

import pygit2
from pyrepositoryminer.metrics.nativetree.main import NativeTreeMetric
from pyrepositoryminer.metrics.structs import Metric, NativeTreeMetricInput

_STATS_DIR = os.environ.get("PRM_WORKER_STATS_DIR", "")
_CACHE_MIB = os.environ.get("PRM_LIBGIT2_CACHE_MIB", "default")
_STATE: dict[str, object] = {
    "pid": os.getpid(),
    "initialized": False,
    "commits": 0,
    "first_ts": None,
    "last_ts": None,
    "cache_before": None,
}
_FLUSH_EVERY = 2000


def _read_cached_memory() -> dict[str, int]:
    current, allowed = pygit2.option(pygit2.GIT_OPT_GET_CACHED_MEMORY)
    return {"current_bytes": int(current), "allowed_bytes": int(allowed)}


def _flush_stats(force: bool = False) -> None:
    if not _STATS_DIR or not _STATE["initialized"]:
        return
    if not force and int(_STATE["commits"]) % _FLUSH_EVERY != 0:
        return
    pid = os.getpid()
    first_ts = _STATE["first_ts"]
    last_ts = _STATE["last_ts"]
    elapsed_s = (float(last_ts) - float(first_ts)) if (first_ts is not None and last_ts is not None) else 0.0
    payload = {
        "pid": pid,
        "cache_mib": _CACHE_MIB,
        "commits": int(_STATE["commits"]),
        "elapsed_s": round(elapsed_s, 6),
        "cache_before": _STATE["cache_before"],
        "cache_after": _read_cached_memory(),
    }
    target = Path(_STATS_DIR) / f"{pid}.json"
    tmp = target.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass


@atexit.register
def _on_exit() -> None:
    _flush_stats(force=True)


class FirstParentChurn(NativeTreeMetric):
    """Computes gross (+additions, -deletions) against first parent (or empty tree for roots)."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        if not _STATE["initialized"]:
            _STATE["initialized"] = True
            _STATE["pid"] = os.getpid()
            _STATE["cache_before"] = _read_cached_memory()
            _STATE["first_ts"] = time.perf_counter()
            _flush_stats(force=True)

    async def analyze(self, tup: NativeTreeMetricInput) -> Iterable[Metric]:
        now = time.perf_counter()
        if not _STATE["initialized"]:
            _STATE["initialized"] = True
            _STATE["pid"] = os.getpid()
            _STATE["cache_before"] = _read_cached_memory()
            _STATE["first_ts"] = now

        tree = tup.tree.obj
        parents = tup.commit.parents
        diff = (
            parents[0].tree.obj.diff_to_tree(tree)
            if parents
            else tree.diff_to_tree(swap=True)
        )
        st = diff.stats

        _STATE["commits"] = int(_STATE["commits"]) + 1
        _STATE["last_ts"] = now
        _flush_stats(force=False)
        return [Metric(self.name, (int(st.insertions), int(st.deletions)), False)]
