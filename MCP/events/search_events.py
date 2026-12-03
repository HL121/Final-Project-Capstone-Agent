"""search_events: business events (releases, campaigns, holidays, tracking changes) in a time range."""

import json
import os
from datetime import date
from pathlib import Path

DEFAULT_EVENTS = Path(__file__).resolve().parents[2] / "data" / "events_sample.json"
# Set EVENTS_PATH to use another events file, e.g. the one of a scenario with injected anomalies.
EVENTS_PATH = Path(os.environ.get("EVENTS_PATH", DEFAULT_EVENTS))

with open(EVENTS_PATH) as f:
    EVENTS = json.load(f)


def search_events(start, end, dimension=None, value=None):
    """Events active during [start, end).

    An event counts if any of its days (start_date to end_date, both included) falls in the range.
    With a dimension (and optionally a value), only events affecting that slice or the whole site are kept.
    """
    try:
        start_date, end_date = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        return {"error": "start and end must be dates in YYYY-MM-DD format."}

    found = []
    for event in EVENTS:
        in_range = date.fromisoformat(event["start_date"]) < end_date and date.fromisoformat(event["end_date"]) >= start_date
        if not in_range:
            continue
        affected = event["affected"]
        if dimension and affected is not None:
            if affected["dimension"] != dimension:
                continue
            if value and affected["value"].lower() != value.lower():
                continue
        found.append(event)

    found.sort(key=lambda e: e["start_date"])
    return {"start": start, "end": end, "dimension": dimension, "value": value, "events": found}


if __name__ == "__main__":
    print(json.dumps(search_events("2026-10-12", "2026-10-19", "browser", "Safari"), indent=2))
