"""search_events: public business events (releases, campaigns, operations, tracking changes) in a time range."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from MCP.metrics.get_metric import ANALYSIS_END
from .public_records import public_record

DEFAULT_EVENTS = Path(__file__).resolve().parents[2] / "data" / "business-records" / "generated" / "records.json"
# Set EVENTS_PATH to use another public records file.
EVENTS_PATH = Path(os.environ.get("EVENTS_PATH", DEFAULT_EVENTS))

with open(EVENTS_PATH) as f:
    EVENTS = json.load(f)["public_business_events"]

# Only events already recorded at the end of the data are visible.
OBSERVED_AT = datetime.fromisoformat(ANALYSIS_END).replace(tzinfo=timezone.utc)


def to_time(text):
    """'2026-10-12' or '2026-10-12T00:00:00Z' -> UTC datetime."""
    t = datetime.fromisoformat(text)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def in_range(event, start, end):
    """An event with an end_at counts if it overlaps [start, end);
    an event without one (a release or one-off change) counts if it started in [start, end)."""
    event_start = to_time(event["start_at"])
    if event["end_at"] is None:
        return start <= event_start < end
    return event_start < end and to_time(event["end_at"]) > start


def in_scope(event, dimension, value):
    """Events with an empty scope affect the whole site and always match."""
    scope = event["scope"]
    if not dimension or not scope:
        return True
    if dimension not in scope:
        return False
    return value is None or value.lower() in [v.lower() for v in scope[dimension]]


def search_events(start, end, dimension=None, value=None):
    """Public business events in [start, end), optionally limited to one slice."""
    try:
        start_time, end_time = to_time(start), to_time(end)
    except ValueError:
        return {"error": "start and end must be dates in YYYY-MM-DD format."}

    found = [
        public_record(e) for e in EVENTS
        if to_time(e["recorded_at"]) < OBSERVED_AT
        and in_range(e, start_time, end_time)
        and in_scope(e, dimension, value)
    ]
    found.sort(key=lambda e: e["start_at"])
    return {"start": start, "end": end, "dimension": dimension, "value": value, "events": found}


if __name__ == "__main__":
    print(json.dumps(search_events("2026-10-12", "2026-10-19"), indent=2))
