"""query_metric: compute a registry metric for a time range, optionally split by a dimension and/or by day or week."""

import json
import time
from datetime import date

from .db import get_connection, log_query
from .get_metric import ANALYSIS_END, DIMENSIONS, METRICS

# The column each metric is dated by, depending on the table it is counted on.
TIME_COLUMNS = {
    "order_items": "o.created_at",
    "orders": "o.created_at",
    "sessions": "s.start_at",
    "users": "u.created_at",
}
# Buckets start at `start`, so a "week" is any 7 days in a row, not a calendar week.
GRAINS = {"day": "1 day", "week": "7 days"}


def check_args(metric, start, end, dimension, grain):
    """Return an error message, or None if the arguments are valid."""
    if metric not in METRICS:
        return f"Unknown metric '{metric}'. Available: {', '.join(METRICS)}"
    allowed = METRICS[metric]["dimensions"]
    if dimension is not None and dimension not in allowed:
        return f"Metric '{metric}' cannot be split by '{dimension}'. Allowed: {', '.join(allowed)}"
    if grain is not None and grain not in GRAINS:
        return f"Unknown grain '{grain}'. Use 'day', 'week' or leave it empty."
    try:
        start_date, end_date = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        return "start and end must be dates in YYYY-MM-DD format."
    if start_date >= end_date:
        return "start must be earlier than end (end is exclusive)."
    if end_date > date.fromisoformat(ANALYSIS_END):
        return f"end must not be later than {ANALYSIS_END} (data after that date is not used)."
    if grain == "week" and (end_date - start_date).days % 7 != 0:
        return "With grain 'week', end - start must be a whole number of weeks (7, 14, 21, ... days)."
    return None


def build_sql(metric, start, end, dimension=None, grain=None):
    """Fill the registry SQL template for this metric."""
    m = METRICS[metric]
    select = []
    joins = ""
    if grain:
        time_column = TIME_COLUMNS[m["base"]]
        select.append(f"CAST(time_bucket(INTERVAL '{GRAINS[grain]}', {time_column}, TIMESTAMPTZ '{start}') AS DATE) AS date")
    if dimension:
        d = DIMENSIONS[dimension][m["base"]]
        select.append(f"{d['column']} AS dimension_value")
        joins = d["join"]

    sql = m["sql"]
    sql = sql.replace("{start}", start).replace("{end}", end).replace("{analysis_end}", ANALYSIS_END)
    sql = sql.replace("{dimension}", "".join(col + ", " for col in select))
    sql = sql.replace("{joins}", joins)
    group_by = "GROUP BY " + ", ".join(str(i + 1) for i in range(len(select))) if select else ""
    sql = sql.replace("{group_by}", group_by)
    return " ".join(sql.split())


def query_metric(metric, start, end, dimension=None, grain=None):
    """Compute one metric over [start, end). Returns rows of {date?, dimension_value, value}."""
    metric = metric.strip().lower()
    error = check_args(metric, start, end, dimension, grain)
    if error:
        return {"error": error}

    sql = build_sql(metric, start, end, dimension, grain)
    args = {"metric": metric, "start": start, "end": end, "dimension": dimension, "grain": grain}

    began = time.perf_counter()
    try:
        cursor = get_connection()
        result = cursor.execute(sql)
        columns = [c[0] for c in result.description]
        raw_rows = result.fetchall()
    except Exception as e:
        log_query("query_metric", args, sql, [], (time.perf_counter() - began) * 1000, error=str(e))
        return {"error": f"Query failed: {e}"}
    elapsed_ms = (time.perf_counter() - began) * 1000

    rows = []
    for raw in raw_rows:
        row = dict(zip(columns, raw))
        out = {}
        if grain:
            out["date"] = row["date"].isoformat()
        out["dimension_value"] = row.get("dimension_value")
        out["value"] = row["value"]
        rows.append(out)

    # By date first (if any), then largest value first; empty values go last.
    rows.sort(key=lambda r: (r.get("date", ""), r["value"] is None, -(r["value"] or 0)))

    query_id = log_query("query_metric", args, sql, rows, elapsed_ms)
    return {"query_id": query_id, **args, "rows": rows, "sql": sql}


if __name__ == "__main__":
    print(json.dumps(query_metric("paid_gmv", "2026-11-16", "2026-11-23"), indent=2))
    print(json.dumps(query_metric("conversion_rate", "2026-11-16", "2026-11-23", dimension="browser"), indent=2))
