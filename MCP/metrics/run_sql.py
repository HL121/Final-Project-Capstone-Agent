"""run_sql: run one read-only SELECT written by an agent."""

import json
import threading
import time

import duckdb

from .db import get_connection, log_query

MAX_ROWS = 1000
TIMEOUT_SECONDS = 30


def to_json_value(value):
    """Keep numbers, text and nulls; turn dates and other types into text."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def run_sql(sql, limit=MAX_ROWS):
    """Run a single SELECT and return at most `limit` rows."""
    limit = min(limit, MAX_ROWS)

    try:
        statements = duckdb.extract_statements(sql)
    except Exception as e:
        return {"error": f"SQL could not be parsed: {e}"}
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
        return {"error": "Only a single SELECT statement is allowed."}

    cursor = get_connection()
    timer = threading.Timer(TIMEOUT_SECONDS, cursor.interrupt)
    began = time.perf_counter()
    timer.start()
    try:
        result = cursor.execute(sql)
        columns = [c[0] for c in result.description]
        raw_rows = result.fetchmany(limit + 1)
    except Exception as e:
        elapsed_ms = (time.perf_counter() - began) * 1000
        message = f"Query took longer than {TIMEOUT_SECONDS}s and was stopped." if "Interrupt" in str(e) else str(e)
        log_query("run_sql", {"sql": sql, "limit": limit}, sql, [], elapsed_ms, error=message)
        return {"error": message}
    finally:
        timer.cancel()
    elapsed_ms = (time.perf_counter() - began) * 1000

    truncated = len(raw_rows) > limit
    rows = [[to_json_value(v) for v in row] for row in raw_rows[:limit]]

    query_id = log_query("run_sql", {"sql": sql, "limit": limit}, sql, rows, elapsed_ms)
    return {"query_id": query_id, "columns": columns, "rows": rows, "row_count": len(rows), "truncated": truncated}


if __name__ == "__main__":
    print(json.dumps(run_sql("SELECT status, COUNT(*) AS n FROM orders GROUP BY 1 ORDER BY 2 DESC"), indent=2))
