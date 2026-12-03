"""detect_anomaly: is this week's change of a metric unusual compared with its normal weekly changes?

change = this week / average of the 4 weeks before - 1
The same change is computed for each of the 12 weeks before, which gives its normal mean and sd.
score = (change - normal mean) / normal sd; the week is an anomaly when |score| >= 3.
"""

import json
import statistics
from datetime import date, timedelta

from .query_metric import query_metric

BASELINE_WEEKS = 4
HISTORY_WEEKS = 12
THRESHOLD = 3


def detect_anomaly(metric, start, end):
    """Check the week [start, end), which must be exactly 7 days."""
    try:
        start_date, end_date = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        return {"error": "start and end must be dates in YYYY-MM-DD format."}
    if (end_date - start_date).days != 7:
        return {"error": "start and end must be exactly 7 days apart (one week)."}

    # This week plus the weeks needed for its baseline and for the normal changes.
    weeks = 1 + BASELINE_WEEKS + HISTORY_WEEKS
    first = (start_date - timedelta(weeks=weeks - 1)).isoformat()
    result = query_metric(metric, first, end, grain="week")
    if "error" in result:
        return result
    values = [row["value"] for row in result["rows"]]
    if len(values) != weeks:
        return {"error": f"Not enough history: needs {weeks - 1} weeks of data before {start}."}

    # Change of each week against the average of the 4 weeks before it.
    changes = []
    for i in range(BASELINE_WEEKS, len(values)):
        baseline = statistics.mean(values[i - BASELINE_WEEKS:i])
        changes.append(values[i] / baseline - 1)

    change = changes[-1]
    normal = changes[:-1]
    normal_mean = statistics.mean(normal)
    normal_sd = statistics.stdev(normal)
    score = (change - normal_mean) / normal_sd

    return {
        "query_id": result["query_id"],
        "metric": result["metric"],
        "start": start,
        "end": end,
        "current_value": values[-1],
        "baseline_value": statistics.mean(values[-1 - BASELINE_WEEKS:-1]),
        "change_pct": round(change, 4),
        "normal_change_pct": round(normal_mean, 4),
        "normal_sd": round(normal_sd, 4),
        "score": round(score, 2),
        "is_anomaly": abs(score) >= THRESHOLD,
    }


if __name__ == "__main__":
    print(json.dumps(detect_anomaly("paid_gmv", "2026-11-16", "2026-11-23"), indent=2))
