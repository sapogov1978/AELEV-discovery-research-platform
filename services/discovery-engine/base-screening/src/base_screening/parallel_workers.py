"""Bounded workers with independent clients and cooperative, fail-visible exit."""

from collections.abc import Callable
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from threading import Event


def validate_concurrency(value: int) -> int:
    if not 1 <= value <= 32:
        raise ValueError("triage concurrency must be between 1 and 32")
    return value


def run_parallel_workers(
    run: Callable[[int, Event], None], *, concurrency: int
) -> None:
    """Never prefetch work; a failed slot stops peers before propagating."""
    validate_concurrency(concurrency)
    stop = Event()
    with ThreadPoolExecutor(
        max_workers=concurrency, thread_name_prefix="triage-slot"
    ) as pool:
        futures = [pool.submit(run, slot, stop) for slot in range(concurrency)]
        try:
            done, _ = wait(futures, return_when=FIRST_EXCEPTION)
            for future in done:
                future.result()
        finally:
            stop.set()
