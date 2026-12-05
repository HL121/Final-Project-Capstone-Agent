"""Metric change attribution with numerical evidence and public business events."""

from .models import AttributionResult, AttributionTask, Period


async def run_attribution(task: AttributionTask | dict) -> AttributionResult:
    from .attribution import run_attribution as run
    return await run(task)


__all__ = ["AttributionTask", "AttributionResult", "Period", "run_attribution"]
