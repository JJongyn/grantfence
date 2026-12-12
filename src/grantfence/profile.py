"""Opt-in, value-free stage timing output used by local bounded profiling runs."""

from __future__ import annotations

import json
import os
import time


def start_timer() -> int:
    return time.perf_counter_ns()


def record_elapsed(stage: str, started_ns: int) -> None:
    """Append stage and duration only; never record IDs, paths, args, tokens or results."""
    target = os.environ.get("GRANTFENCE_PROFILE_PATH")
    if not target:
        return
    elapsed_ms = (time.perf_counter_ns() - started_ns) / 1_000_000
    line = json.dumps({"stage": stage, "elapsed_ms": elapsed_ms}, separators=(",", ":")) + "\n"
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(target, flags, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    except OSError:
        # Profiling is observational and must never alter the authorization path.
        return
