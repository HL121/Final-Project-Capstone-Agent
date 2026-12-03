"""Shared DuckDB connection and query log for the metrics tools."""

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[2]
# Set METRICS_DATA_DIR to run on another copy of the data, e.g. a scenario with injected anomalies.
DATA_DIR = Path(os.environ.get("METRICS_DATA_DIR", ROOT / "data" / "base")).resolve()
LOG_FILE = ROOT / "logs" / "queries.jsonl"

TABLES = ["distribution_centers", "products", "users", "orders", "order_items", "inventory_items"]

_database = None
_lock = threading.Lock()

# query_id -> log record, so later steps (e.g. the Critic) can look a query up.
QUERY_LOG = {}


def get_connection():
    """Return a new cursor on the shared in-memory database (one per request).

    The database can only read files in data/base/, and its settings are locked,
    so a query cannot read other files, install extensions or change this.
    """
    global _database
    with _lock:
        if _database is None:
            _database = duckdb.connect()
            _database.execute("SET GLOBAL TimeZone = 'UTC'")
            _database.execute(f"SET allowed_directories = ['{DATA_DIR}/']")
            for table in TABLES:
                _database.execute(f"CREATE VIEW {table} AS SELECT * FROM read_parquet('{DATA_DIR / table}.parquet')")
            _database.execute(f"CREATE VIEW events AS SELECT * FROM read_parquet('{DATA_DIR / 'events'}/*.parquet')")
            _database.execute("SET enable_external_access = false")
            _database.execute("SET lock_configuration = true")
    return _database.cursor()


def log_query(tool, args, sql, rows, elapsed_ms, error=None):
    """Record one query and return its query_id."""
    query_id = "q_" + uuid.uuid4().hex[:8]
    record = {
        "query_id": query_id,
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tool": tool,
        "args": args,
        "sql": sql,
        "row_count": len(rows),
        "rows": rows,
        "elapsed_ms": round(elapsed_ms, 1),
        "error": error,
    }
    QUERY_LOG[query_id] = record
    LOG_FILE.parent.mkdir(exist_ok=True)
    with open(LOG_FILE, "a") as f:
        f.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")
    return query_id
