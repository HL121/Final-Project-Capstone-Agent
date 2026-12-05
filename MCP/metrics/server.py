"""Metrics MCP server: exposes get_metric, query_metric, run_sql and detect_anomaly as MCP tools.

Run locally over stdio (e.g. for Claude Desktop):  python -m MCP.metrics.server
Mount in the web app over HTTP:                    from MCP.metrics.server import server; server.streamable_http_app()
"""

from mcp.server.mcpserver import MCPServer

from . import detect_anomaly as _detect_anomaly
from . import get_metric as _get_metric
from . import query_metric as _query_metric
from . import run_sql as _run_sql

server = MCPServer(
    name="metrics",
    instructions=(
        "Business metrics for an e-commerce store. Use get_metric to see which metrics exist and how they are "
        "defined, query_metric to compute them, detect_anomaly to check whether a week is unusual, and run_sql "
        "only for questions the defined metrics cannot answer. Dates are YYYY-MM-DD in UTC; end dates are "
        "exclusive; data ends on the analysis_end date returned by get_metric."
    ),
)


@server.tool()
def get_metric(metric: str | None = None) -> dict:
    """Look up metric definitions.

    Without a metric: list every metric with a one-line description.
    With a metric: return its description, formula, decomposition, factors (the metrics it splits into),
    the dimensions it can be split by (with the column and join to use in SQL) and its SQL template.
    """
    return _get_metric.get_metric(metric)


@server.tool()
def query_metric(metric: str, start: str, end: str, dimension: str | None = None, grain: str | None = None,
                 filters: dict[str, list[str | None]] | None = None) -> dict:
    """Compute a metric over [start, end).

    dimension: split the result by one of the metric's allowed dimensions (see get_metric).
    filters: dimension -> list of allowed values (null matches unknown). Values are parameterized.
    At most two distinct dimensions across filters and grouping. Shared joins are deduplicated.
    grain: 'day' or 'week' to get one row per day or per 7 days counted from start
    (with 'week', end - start must be a multiple of 7 days).
    Returns rows of {date, dimension_value, value} and a query_id that identifies this result.
    """
    return _query_metric.query_metric(metric, start, end, dimension, grain, filters)


@server.tool()
def detect_anomaly(metric: str, start: str, end: str) -> dict:
    """Check whether the week [start, end) is unusual for a metric. end - start must be 7 days.

    The week is compared with the average of the 4 weeks before it. That change is then compared with the
    same change over the 12 weeks before: score = (change - normal change) / normal sd, and the week is an
    anomaly when |score| >= 3.
    """
    return _detect_anomaly.detect_anomaly(metric, start, end)


@server.tool()
def run_sql(sql: str, limit: int = 1000) -> dict:
    """Run one read-only SELECT statement (DuckDB SQL) and return at most `limit` rows (max 1000).

    Tables: orders, order_items, products, users, events, inventory_items, distribution_centers;
    derived order_item_sessions provides bounded one-to-one purchase-session/item associations.
    Use this only when query_metric cannot answer the question; reuse the metric SQL from get_metric
    so numbers match the defined metrics. Returns columns, rows, truncated and a query_id.
    """
    return _run_sql.run_sql(sql, limit)


if __name__ == "__main__":
    server.run()
