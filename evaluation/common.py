"""Small JSON contracts shared by the runner and scorers."""
import dataclasses
import enum
import json
import math
import os
from datetime import date, datetime
from pathlib import Path

PASS, FAIL, NA, UNCOVERED = 'PASS', 'FAIL', 'N/A', 'UNCOVERED'


def plain(value):
    if isinstance(value,type):
        return {'python_type':value.__module__+'.'+value.__qualname__,
                'json_schema':value.model_json_schema() if hasattr(value,'model_json_schema') else None}
    if hasattr(value, 'model_dump'):
        return plain(value.model_dump(mode='json'))
    if dataclasses.is_dataclass(value):
        return {field.name:plain(getattr(value,field.name)) for field in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list, set)):
        return [plain(v) for v in value]
    if isinstance(value, (datetime, date, Path, enum.Enum)):
        return str(value.value if isinstance(value, enum.Enum) else value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return repr(value)


def check(name, status, reason='', **details):
    return {'name': name, 'status': status, 'reason': reason, **plain(details)}


def near(actual, expected, tolerance=None):
    if actual is None or expected is None:
        return actual is expected
    if isinstance(actual, bool) or not isinstance(actual, (float, int)):
        return False
    tolerance = tolerance or {'atol': 1e-8, 'rtol': 1e-6}
    return math.isfinite(actual) and abs(actual-expected) <= tolerance['atol']+tolerance['rtol']*abs(expected)


def combined(checks):
    states = [c['status'] for c in checks]
    if FAIL in states:
        return FAIL
    if UNCOVERED in states:
        return UNCOVERED
    return PASS if PASS in states else NA


def save(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix+'.tmp')
    with temporary.open('w') as stream:
        stream.write(json.dumps(plain(value), indent=2, ensure_ascii=False, allow_nan=False)+'\n')
        stream.flush();os.fsync(stream.fileno())
    temporary.replace(path)
