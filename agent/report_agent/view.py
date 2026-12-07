"""What the report and critic models read: the input without bulky or duplicated evidence.

Only dict keys are removed, never list entries, so every `source_path` the model reads
here also exists in the full input that code validates against.
"""
import copy

# Evidence that code already used, or that is duplicated elsewhere in the result.
DROP_RESULT_KEYS = ("numerical_drivers", "decision_trace", "usage")
EVENT_KEEP = ("event_id", "event_type", "title", "description", "start_at", "end_at", "scope",
              "scope_match", "timing", "role", "interpretation", "indistinguishable_event_ids",
              "identity_status", "scope_validation")
VALIDATION_KEEP = ("status", "specificity", "metric", "filters", "comparison", "onset", "direction_matches_driver",
                   "interpretation", "reason", "requested_scope")
COMPARISON_KEEP = ("current_value", "baseline_value", "absolute_change", "change_pct")


def _slim_event(event):
    slim = {k: event[k] for k in EVENT_KEEP if k in event}
    validation = slim.get("scope_validation")
    if isinstance(validation, dict):
        validation = {k: validation[k] for k in VALIDATION_KEEP if k in validation}
        if isinstance(validation.get("comparison"), dict):
            validation["comparison"] = {k: validation["comparison"][k] for k in COMPARISON_KEEP
                                        if k in validation["comparison"]}
        slim["scope_validation"] = validation
    return slim


def report_view(inp: dict) -> dict:
    view = copy.deepcopy(inp)
    for result in view.get("results", []):
        if result.get("source") != "attribution":
            continue
        for key in DROP_RESULT_KEYS:
            result.pop(key, None)
        for search in result.get("event_searches", []):
            search.pop("daily_trend", None)
            search["events"] = [_slim_event(e) for e in search.get("events", [])]
        for cause in result.get("root_causes", []):
            cause["related_events"] = [_slim_event(e) for e in cause.get("related_events", [])]
    return view
