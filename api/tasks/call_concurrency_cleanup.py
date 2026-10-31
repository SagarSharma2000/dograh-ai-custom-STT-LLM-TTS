"""Periodic recovery for concurrent-call slots left by interrupted workers."""

from loguru import logger

from api.services.call_concurrency.rate_limiter import rate_limiter


async def sweep_stale_concurrent_call_slots(_ctx: dict | None = None) -> int:
    """Prune calls older than the configured maximum call duration."""
    removed = await rate_limiter.cleanup_stale_concurrent_slots()
    if removed:
        logger.info(f"Concurrent-call slot sweep removed {removed} stale slot(s)")
    return removed
