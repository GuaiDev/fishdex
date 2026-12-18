"""RSS checkpoints for bounded map-build work units."""

import logging
import os
import resource

from src.settings import memory_budget_mb

logger = logging.getLogger(__name__)


def rss_mb() -> float:
    """Return this process's current resident set size in MiB."""
    try:
        with open("/proc/self/statm", encoding="ascii") as statm:
            resident_pages = int(statm.read().split()[1])
        return resident_pages * os.sysconf("SC_PAGE_SIZE") / (1024 * 1024)
    except (OSError, ValueError, IndexError):
        # getrusage is a portable fallback, though it reports peak RSS.
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS reports bytes; Linux and the other common Unix targets report KiB.
        return peak / (1024 * 1024) if os.uname().sysname == "Darwin" else peak / 1024


def checkpoint(label: str, budget_mb: float | None = None) -> None:
    """Fail a build unit when process RSS exceeds its configured budget."""
    budget = memory_budget_mb() if budget_mb is None else budget_mb
    current = rss_mb()
    if current > budget:
        logger.warning(
            "Memory budget exceeded after %s: RSS %.1f MiB exceeds budget %.1f MiB",
            label,
            current,
            budget,
        )
        raise MemoryError(
            f"Memory budget exceeded after {label}: RSS {current:.1f} MiB "
            f"exceeds budget {budget:.1f} MiB"
        )
