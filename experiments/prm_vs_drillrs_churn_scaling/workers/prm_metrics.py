"""Custom pyrepositoryminer NativeTreeMetric for full-DAG first-parent churn."""

from __future__ import annotations

import os
from typing import Iterable

import pygit2
from pyrepositoryminer.metrics.nativetree.main import NativeTreeMetric
from pyrepositoryminer.metrics.structs import Metric, NativeTreeMetricInput

_CACHE_MODE = os.environ.get("PRM_LIBGIT2_CACHE", "default")
if _CACHE_MODE == "off":
    pygit2.option(pygit2.GIT_OPT_ENABLE_CACHING, False)
elif _CACHE_MODE == "1g":
    pygit2.option(pygit2.GIT_OPT_SET_CACHE_MAX_SIZE, 1024 * 1024 * 1024)


class FirstParentChurn(NativeTreeMetric):
    """Computes gross (+additions, -deletions) against first parent (or empty tree for roots).

    Uses libgit2/pygit2's C-level `diff.stats` (verified identical to iterating
    non-binary `patch.line_stats` without allocating Python Patch objects).
    """

    async def analyze(self, tup: NativeTreeMetricInput) -> Iterable[Metric]:
        tree = tup.tree.obj
        parents = tup.commit.parents
        diff = (
            parents[0].tree.obj.diff_to_tree(tree)
            if parents
            else tree.diff_to_tree(swap=True)
        )
        st = diff.stats
        return [Metric(self.name, (int(st.insertions), int(st.deletions)), False)]
