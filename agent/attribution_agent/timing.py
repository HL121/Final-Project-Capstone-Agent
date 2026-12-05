"""Code-computed timing evidence for public events against a slice's daily trend.

The model never decides on its own whether an event preceded a change. This module finds
the onset of a sustained shift in the localized slice and compares it with each event's
start date. A later event is not deleted: it cannot explain the initial change, but it
may still explain later aggravation or recovery, so it is labelled separately.
"""

import math
import statistics
from datetime import date, timedelta

MIN_DAILY_DENOMINATOR = 10     # weighted metrics: a smaller daily sample is treated as missing
MIN_VALID_DAYS = 3             # in the target window
MIN_SEGMENT_DAYS = (3, 2)      # valid days required before / after a candidate onset
SUSTAINED_SHARE = 0.6          # share of days from onset to end that must stay on the shifted side
Z = 3.0                        # minimum t statistic of the level shift

INITIAL = "initial_cause_candidate"
LATER = "later_influence_candidate"
UNVERIFIED = "timing_insufficient_evidence"


def _floor(reference, n, unit):
    """Minimum day-level noise: sampling error for rates, Poisson error for counts."""
    if unit == "ratio" and n and 0 <= reference <= 1:
        p = min(max(reference, .5 / (n + 1)), 1 - .5 / (n + 1))
        return math.sqrt(p * (1 - p) / n)
    if unit == "count":
        return math.sqrt(max(abs(reference), 1.0))
    return .05 * abs(reference)


def daily_series(points, trend_start, trend_end, weighted):
    """Complete day list. Additive metrics: a missing day is zero. Weighted: missing or too small."""
    by_day = {r["date"][:10]: r for r in points}
    series, day = [], trend_start
    while day < trend_end:
        row = by_day.get(day.isoformat())
        if weighted:
            n = (row or {}).get("denominator")
            value = row["value"] if row and n and n >= MIN_DAILY_DENOMINATOR and row["value"] is not None else None
        else:
            n = None
            value = float(row["value"]) if row and row["value"] is not None else 0.0
        series.append({"date": day, "value": value, "n": n})
        day += timedelta(days=1)
    return series


def find_onset(series, task_start, reference, direction, unit, weighted):
    """Onset of a sustained level shift in `direction`: a single change point.

    Each candidate day splits the valid days into a before and an after segment. The shift
    is scored with a two-sample t statistic (pooled within-segment spread, floored by
    sampling/Poisson noise). Single-day thresholds are avoided because weekday patterns make
    one day noisy, while a sustained shift accumulates evidence over several days.
    The best candidate must also pass guards: the onset day is past the midpoint between the
    two levels, the next day stays beyond the old level (no one-day spike), and at least
    SUSTAINED_SHARE of the after days are past the midpoint.
    """
    base = {"reference_daily_value": reference, "direction": "down" if direction < 0 else "up",
            "method": "single_change_point_t_statistic",
            "thresholds": {"min_t": Z, "sustained_share": SUSTAINED_SHARE,
                           "min_segment_days": list(MIN_SEGMENT_DAYS),
                           "min_daily_denominator": MIN_DAILY_DENOMINATOR if weighted else None}}
    if direction == 0:
        return {**base, "onset": None, "reason": "no_change_direction"}
    valid = [p for p in series if p["value"] is not None]
    if sum(p["date"] >= task_start for p in valid) < MIN_VALID_DAYS:
        return {**base, "onset": None, "reason": "too_few_days_with_sufficient_sample"}
    values = [float(p["value"]) for p in valid]
    sizes = [p["n"] for p in valid if p["n"]]
    typical_n = statistics.median(sizes) if sizes else None
    best = None
    for k in range(MIN_SEGMENT_DAYS[0], len(values) - MIN_SEGMENT_DAYS[1] + 1):
        before, after = values[:k], values[k:]
        mb, ma = statistics.mean(before), statistics.mean(after)
        shift = direction * (ma - mb)
        if shift <= 0:
            continue
        pooled = math.sqrt((sum((v - mb) ** 2 for v in before) + sum((v - ma) ** 2 for v in after))
                           / max(len(values) - 2, 1))
        sd = max(pooled, _floor(mb, typical_n, unit), 1e-12)
        t = shift / (sd * math.sqrt(1 / len(before) + 1 / len(after)))
        mid = (mb + ma) / 2
        shifted = [direction * (v - mid) > 0 for v in after]
        # Spike guard: the onset day passes the midpoint and the next day stays beyond the old level.
        if not shifted[0] or direction * (after[1] - mb) <= 0 or sum(shifted) / len(shifted) < SUSTAINED_SHARE:
            continue
        if best is None or t > best["t_statistic"]:
            best = {"t_statistic": t, "onset": valid[k]["date"].isoformat(),
                    "level_before": mb, "level_after": ma, "daily_noise_sd": sd}
    if best is None or best["t_statistic"] < Z:
        return {**base, "onset": None, "reason": "no_sustained_shift_detected",
                **({"best_t_statistic": best["t_statistic"]} if best else {})}
    return {**base, **best}


def _mean(points):
    pts = [p for p in points if p["value"] is not None]
    if not pts:
        return None
    if all(p["n"] for p in pts):
        return sum(p["value"] * p["n"] for p in pts) / sum(p["n"] for p in pts)
    return statistics.mean(p["value"] for p in pts)


def classify_event(event, onset, series, direction):
    """Timing role of one event for the slice's change."""
    event_day = date.fromisoformat(event["start_at"][:10])
    result = {"event_date": event_day.isoformat(), "onset": onset.get("onset")}
    if onset.get("onset") is None:
        return {**result, "role": UNVERIFIED, "assessment": "onset_unknown",
                "reason": f"Change onset could not be located ({onset.get('reason')})."}
    onset_day = date.fromisoformat(onset["onset"])
    if event_day > onset_day:
        before = _mean([p for p in series if onset_day <= p["date"] < event_day])
        after = _mean([p for p in series if p["date"] >= event_day])
        shift = None if before is None or after is None else after - before
        # Descriptive only: day-level noise can produce either pattern.
        later = ("no_observation_after_event" if shift is None else
                 "level_moved_further_from_baseline_after_event" if direction * shift > 0 else
                 "level_moved_back_toward_baseline_after_event")
        return {**result, "role": LATER, "assessment": "after_onset",
                "lag_days": (event_day - onset_day).days,
                "level_after_onset_before_event": before, "level_after_event": after,
                "later_pattern": later,
                "reason": f"The slice's sustained shift began on {onset_day}, before this event "
                          f"started on {event_day}; it cannot explain the initial change."}
    return {**result, "role": INITIAL, "assessment": "event_at_or_before_onset",
            "lead_days": (onset_day - event_day).days,
            "reason": f"Event started {(onset_day - event_day).days} day(s) before or on the onset ({onset_day})."}
