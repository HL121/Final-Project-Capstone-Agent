"""Download theLook Ecommerce tables from BigQuery to local parquet files."""

from pathlib import Path

import pyarrow.compute as pc
import pyarrow.parquet as pq
from google.cloud import bigquery

PROJECT = "ieor-4570-f26-510200"  # project billed for the queries
SOURCE = "bigquery-public-data.thelook_ecommerce"
CUTOFF = "2026-12-01"  # exclusive: keeps data up to 2026-11-30 (UTC)
OUT_DIR = Path(__file__).resolve().parent / "base"  # data/base

# table -> whether to filter by created_at
TABLES = {
    "distribution_centers": False,
    "products": False,
    "users": True,
    "orders": True,
    "order_items": True,
    "inventory_items": True,
    "events": True,
}

# Tables too large for one GitHub file (100 MB limit): written as <table>/<year>.parquet
SPLIT_BY_YEAR = {"events"}


def write(data, path):
    pq.write_table(data, path, compression="zstd")
    print(f"{str(path.relative_to(OUT_DIR)):28s} {data.num_rows:>10,} rows  {path.stat().st_size / 1e6:6.1f} MB")


def main():
    client = bigquery.Client(project=PROJECT)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    for table, filter_by_time in TABLES.items():
        sql = f"SELECT * FROM `{SOURCE}.{table}`"
        if filter_by_time:
            sql += f" WHERE created_at < TIMESTAMP('{CUTOFF}')"
        data = client.query(sql).to_arrow()

        if table in SPLIT_BY_YEAR:
            (OUT_DIR / table).mkdir(exist_ok=True)
            years = pc.year(data["created_at"])  # UTC year
            for year in sorted(pc.unique(years).to_pylist()):
                write(data.filter(pc.equal(years, year)), OUT_DIR / table / f"{year}.parquet")
        else:
            write(data, OUT_DIR / f"{table}.parquet")


if __name__ == "__main__":
    main()
