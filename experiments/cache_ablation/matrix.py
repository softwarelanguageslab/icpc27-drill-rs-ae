"""Matrix definitions, parity targets, and fork-safe libgit2 cache helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

DEFAULT_HEAD_SHA = "07aa4b02beee4a457f4d96b3a26d1a51faa2538f"
DEFAULT_CHUNKSIZE = 1

# Exact parity targets strictly keyed by repository HEAD commit SHA.
PARITY_BY_HEAD: dict[str, tuple[int, int, int]] = {
    "07aa4b02beee4a457f4d96b3a26d1a51faa2538f": (
        1_509_947,
        1_339_862_398,
        739_808_517,
    ),
}


@dataclass(frozen=True)
class Cell:
    run_id: str
    block: str
    workers: int
    cache_mib: str  # "default", "off", or numeric MiB string e.g. "4", "64"
    est_wall_s: int
    pin_mode: str | None = None  # None, "phys", or "smt"

    @property
    def default_perf_delay_s(self) -> int:
        return min(180, max(10, int(self.est_wall_s * 0.25)))


BLOCK_A_CELLS: tuple[Cell, ...] = (
    Cell("48t_def", "A", 48, "default", 46 * 60),
    Cell("48t_off", "A", 48, "off", 28 * 60),
    Cell("64t_off", "A", 64, "off", 23 * 60),
    Cell("96t_off", "A", 96, "off", 21 * 60),
    Cell("96t_def", "A", 96, "default", 16 * 60),
)

BLOCK_B_CELLS: tuple[Cell, ...] = (
    Cell("48t_4m", "B", 48, "4", 32 * 60),
    Cell("48t_64m", "B", 48, "64", 38 * 60),
)

SMT_CELLS: tuple[Cell, ...] = (
    Cell("48t_off_phys", "SMT", 48, "off", 28 * 60, pin_mode="phys"),
    Cell("48t_off_smt", "SMT", 48, "off", 28 * 60, pin_mode="smt"),
)

ALL_CELLS: tuple[Cell, ...] = BLOCK_A_CELLS + BLOCK_B_CELLS + SMT_CELLS


def select_cells(
    blocks: Iterable[str] = ("A", "B"),
    include_smt: bool = False,
    only_ids: Iterable[str] | None = None,
) -> list[Cell]:
    """Select matrix cells by block names, optional SMT runs, and/or explicit IDs."""
    if only_ids:
        wanted = set(only_ids)
        cells = [c for c in ALL_CELLS if c.run_id in wanted]
        missing = wanted - {c.run_id for c in cells}
        if missing:
            raise ValueError(f"Unknown run ID(s): {sorted(missing)}")
        return cells

    block_set = {b.upper() for b in blocks}
    selected: list[Cell] = []
    if "A" in block_set:
        selected.extend(BLOCK_A_CELLS)
    if "B" in block_set:
        selected.extend(BLOCK_B_CELLS)
    if include_smt or "SMT" in block_set:
        selected.extend(SMT_CELLS)
    if not selected:
        raise ValueError(f"No cells selected for blocks={list(blocks)} include_smt={include_smt}")
    return selected


def configure_libgit2_cache(cache_mib: str) -> None:
    """Configure process-global libgit2 caching options once (before fork)."""
    import pygit2

    mode = cache_mib.strip().lower()
    if mode == "off":
        pygit2.option(pygit2.GIT_OPT_ENABLE_CACHING, 0)
        pygit2.option(pygit2.GIT_OPT_SET_CACHE_MAX_SIZE, 0)
    elif mode == "default":
        # Keep libgit2 default (caching enabled, 256 MiB max size).
        pass
    else:
        mib = int(mode)
        if mib <= 0:
            raise ValueError(f"cache_mib must be 'default', 'off', or a positive integer, got {cache_mib!r}")
        pygit2.option(pygit2.GIT_OPT_ENABLE_CACHING, 1)
        pygit2.option(pygit2.GIT_OPT_SET_CACHE_MAX_SIZE, mib * 1024 * 1024)


def get_libgit2_cached_memory() -> dict[str, int]:
    """Return process-global libgit2 cached memory (current, allowed) in bytes."""
    import pygit2

    current, allowed = pygit2.option(pygit2.GIT_OPT_GET_CACHED_MEMORY)
    return {"current_bytes": int(current), "allowed_bytes": int(allowed)}
