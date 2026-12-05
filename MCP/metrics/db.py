"""Shared DuckDB connection and query log for the metrics tools."""

import json
import os
import threading
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[2]
BASE_DIR = ROOT / "data" / "base"
# Set METRICS_DATA_DIR to a folder with changed tables (e.g. data with injected anomalies).
# Tables found there are used; the others come from data/base.
DATA_DIR = Path(os.environ["METRICS_DATA_DIR"]).resolve() if os.environ.get("METRICS_DATA_DIR") else None
ANALYSIS_ONLY = os.environ.get("METRICS_ANALYSIS_ONLY") == "1"
LOG_FILE = ROOT / "logs" / "queries.jsonl"

TABLES = ["distribution_centers", "products", "users", "orders", "order_items", "inventory_items", "events"]

_database = None
_lock = threading.Lock()

# query_id -> log record, so later steps (e.g. the Critic) can look a query up.
QUERY_LOG = {}


def table_files(table):
    """Parquet files of a table: from DATA_DIR if it has the table, else from data/base.
    events is a folder of yearly files; the other tables are single files."""
    for folder in [DATA_DIR, BASE_DIR]:
        if folder is None:
            continue
        if (folder / f"{table}.parquet").is_file():
            return [str(folder / f"{table}.parquet")]
        if (folder / table).is_dir():
            return sorted(str(f) for f in (folder / table).glob("*.parquet"))
    raise FileNotFoundError(f"No parquet files for table '{table}'")


def get_connection():
    """Return a new cursor on the shared in-memory database (one per request).

    The database can only read the parquet files of the tables (not other files in the
    same folders, such as ground truth), and its settings are locked, so a query cannot
    read other files, install extensions or change this.
    """
    global _database
    with _lock:
        if _database is None:
            files = {table: table_files(table) for table in TABLES}
            _database = duckdb.connect()
            _database.execute("SET GLOBAL TimeZone = 'UTC'")
            _database.execute(f"SET allowed_paths = {[f for paths in files.values() for f in paths]}")
            row_filters = {}
            if ANALYSIS_ONLY:
                from .get_metric import ANALYSIS_END

                cutoff = date.fromisoformat(ANALYSIS_END)
                before_cutoff = f"WHERE created_at < TIMESTAMPTZ '{cutoff} 00:00:00+00'"
                row_filters = dict.fromkeys(("users", "orders", "inventory_items"), before_cutoff)
                # The order timestamp defines an item's analysis window. The orders view was already scoped.
                row_filters["order_items"] = "WHERE order_id IN (SELECT order_id FROM orders)"
                # The registry dates a session by its first event and uses the whole session to detect a purchase.
                row_filters["events"] = (
                    "WHERE session_id IN (SELECT session_id "
                    f"FROM read_parquet({files['events']}) {before_cutoff})"
                )
            for table, paths in files.items():
                row_filter = row_filters.get(table, "")
                _database.execute(f"CREATE VIEW {table} AS SELECT * FROM read_parquet({paths}) {row_filter}")
            # Materialize once from the same scoped views, before locking access.
            from .session_links import SESSION_LINK_SQL
            _database.execute(f"CREATE TABLE order_item_sessions AS {SESSION_LINK_SQL}")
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
