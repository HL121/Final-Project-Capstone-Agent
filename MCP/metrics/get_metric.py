"""get_metric: look up metric definitions in data/metric_registry.json."""

import json
import os
import re
from pathlib import Path

DEFAULT_REGISTRY = Path(__file__).resolve().parents[2] / "data" / "metric_registry.json"
REGISTRY_PATH = Path(os.environ.get("METRIC_REGISTRY_PATH", DEFAULT_REGISTRY))

with open(REGISTRY_PATH) as f:
    REGISTRY = json.load(f)

METRICS = {m["name"]: m for m in REGISTRY["metrics"]}
DIMENSIONS = REGISTRY["dimensions"]
ANALYSIS_END = REGISTRY["analysis_end"]

SQL_PLACEHOLDERS = (
    "Replace {start} and {end} with dates (end exclusive) and {analysis_end} with analysis_end. "
    "For a total, replace {dimension}, {joins} and {group_by} with nothing. "
    "To split by a dimension, replace {dimension} with '<column> AS dimension_value,', "
    "{joins} with its join and {group_by} with 'GROUP BY 1'."
)


def find_factors(name, decomposition):
    """Metric names that appear on the right-hand side of the decomposition (after '=' or '≈')."""
    if not decomposition:
        return []
    right_side = re.split(r"[=≈]", decomposition, maxsplit=1)[1]
    words = re.findall(r"[a-z_]+", right_side)
    factors = []
    for word in words:
        if word in METRICS and word != name and word not in factors:
            factors.append(word)
    return factors


def get_metric(metric=None):
    """Without a metric: list all metrics. With a metric: return its full definition."""
    if metric is None:
        return {
            "analysis_end": ANALYSIS_END,
            "metrics": [{"name": m["name"], "description": m["description"]} for m in METRICS.values()],
        }

    name = metric.strip().lower()
    if name not in METRICS:
        return {"error": f"Unknown metric '{metric}'. Available: {', '.join(METRICS)}"}

    m = METRICS[name]
    dimensions = []
    for dim in m["dimensions"]:
        d = DIMENSIONS[dim]
        dimensions.append({
            "name": dim,
            "description": d["description"],
            "column": d[m["base"]]["column"],
            "join": d[m["base"]]["join"],
        })

    return {
        "name": m["name"],
        "description": m["description"],
        "formula": m["formula"],
        "decomposition": m["decomposition"],
        "factors": find_factors(m["name"], m["decomposition"]),
        "sql": m["sql"],
        "sql_placeholders": SQL_PLACEHOLDERS,
        "dimensions": dimensions,
        "analysis_end": ANALYSIS_END,
    }


if __name__ == "__main__":
    print(json.dumps(get_metric(), indent=2, ensure_ascii=False))
    print(json.dumps(get_metric("paid_gmv"), indent=2, ensure_ascii=False))
