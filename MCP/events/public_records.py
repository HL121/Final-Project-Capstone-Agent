"""One public identifier policy shared by data generation, the Events MCP and evaluation.

Public event IDs carry no role (case/distractor/background) and source_ref no longer
points at the simulated original. The original ID -> public ID mapping is written only
to an evaluation-side file (event_id_map.json), never served to the agent.
"""

import hashlib
import re

PUBLIC_FIELDS = ("event_id", "event_type", "title", "description", "start_at", "end_at",
                 "recorded_at", "scope", "source", "source_ref")
PUBLIC_ID = re.compile(r"event_[0-9a-f]{16}")


def public_event_id(original):
    """Stable, role-free ID. Idempotent: a public ID maps to itself."""
    if PUBLIC_ID.fullmatch(original):
        return original
    return "event_" + hashlib.sha256(original.encode()).hexdigest()[:16]


def public_record(record):
    """Keep only public fields, replace the ID and redact source_ref; source type is kept."""
    result = {key: record[key] for key in PUBLIC_FIELDS if key in record}
    result["event_id"] = public_event_id(record["event_id"])
    result["source_ref"] = f"{record.get('source', 'record')}:{result['event_id']}"
    return result


def publish(records):
    """Public records plus the private {public_id: original_id} mapping."""
    public = [public_record(r) for r in records]
    mapping = {p["event_id"]: r["event_id"] for p, r in zip(public, records)}
    if len(mapping) != len(records):
        raise ValueError("public event ID collision")
    return public, mapping
