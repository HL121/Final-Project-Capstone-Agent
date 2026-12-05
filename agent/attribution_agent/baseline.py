"""Deterministic baseline selection. Never inspect injected scenario answers."""

from datetime import timedelta

from .models import AttributionTask, Period


def select_baselines(task: AttributionTask) -> tuple[str, list[Period]]:
    if task.baseline:
        p = task.baseline
        if p.days != task.days or p.end > task.start:
            raise ValueError("Explicit baseline must be equally long and end before the target starts.")
        return "explicit_equal_length", [p]
    # Multiples of seven preserve weekdays. For >7 days, jump far enough back that
    # windows overlap neither the target nor one another (8 days -> 14-day stride).
    stride = 7 if task.days <= 7 else ((task.days + 6) // 7) * 7
    windows = [Period(start=task.start - timedelta(days=stride * k),
                      end=task.end - timedelta(days=stride * k)) for k in range(1, 5)]
    return "four_weekday_aligned_nonoverlapping_windows", windows
