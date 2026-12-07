"""Typed evidence references for report numbers; no calculations by the model.

The model cites a number by its `source_path` in the input (for example
`results[0].anomaly.absolute_change`). Code then attaches the exact value, unit,
contribution scope and estimate flag, so the model never chooses a unit itself.
"""
import json
import os
import re
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=4)
def _registry_units(path):
    registry = json.loads(Path(path).read_text())
    return {m['name']: m.get('unit') for m in registry['metrics']}


def metric_unit(metric):
    path = os.environ.get('METRIC_REGISTRY_PATH',
                          str(Path(__file__).resolve().parents[2] / 'data/metric_registry.json'))
    unit = _registry_units(path).get(metric)
    return {'ratio': 'pct', 'USD': 'currency', 'currency': 'currency', 'count': 'count'}.get(unit, 'number')


def number_catalog(inp):
    catalog = []

    def walk(node, path, metric=None, target=None, ids=(), scope='scalar', estimated=False):
        if isinstance(node, dict):
            if node.get('source') == 'attribution':
                target = node['metric']
            metric = node.get('metric', metric)
            ids = node.get('query_ids') or ([node['query_id']] if node.get('query_id') else ids)
            status = node.get('target_conversion', {}).get('status', '')
            estimated = estimated or status.startswith('estimated')
            for key, value in node.items():
                here = f'{path}.{key}' if path else key
                if key == 'items' and node.get('kind') == 'decompose':
                    for index, item in enumerate(value):
                        # Current/baseline factor values use factor units, not parent units.
                        for field, number in item.items():
                            scalar_metric = item['name'] if field in ('current_value', 'baseline_value') else metric
                            walk(number, f'{here}[{index}].{field}', scalar_metric, target, ids, 'factor', False)
                else:
                    next_scope = ('local' if key == 'local_contribution' else 'global' if key == 'global_contribution'
                                  else 'target' if key == 'target_contribution' else
                                  'local' if node.get('contribution_scope') == 'within_parent_slice' else scope)
                    if isinstance(value, (float, int)) and not isinstance(value, bool):
                        add(value, here, key, metric, target, ids, next_scope, estimated)
                    else:
                        walk(value, here, metric, target, ids, next_scope, estimated)
        elif isinstance(node, list):
            for i, value in enumerate(node):
                walk(value, f'{path}[{i}]', metric, target, ids, scope, estimated)
        elif isinstance(node, (float, int)) and not isinstance(node, bool):
            add(node, path, path.rsplit('.', 1)[-1], metric, target, ids, scope, estimated)

    def add(value, path, key, metric, target, ids, scope, estimated):
        owner = target if key == 'target_contribution' else metric
        unit = metric_unit(owner) if owner else 'number'
        if key in ('change_pct', 'contribution_share', 'global_contribution_share', 'log_share'):
            unit = 'pct'
        elif key in ('absolute_change', 'contribution', 'local_contribution', 'global_contribution',
                     'target_contribution', 'rate_effect', 'mix_effect', 'residual'):
            if unit == 'pct':
                unit = 'pp'
        elif key not in ('current_value', 'baseline_value'):
            # Historical levels in baseline arrays remain rate levels.
            unit = unit if 'baseline_values[' in path else 'number'
        if target is None:
            return
        if key in ('reference_count', 'required_references', 'lead_days', 'lag_days', 'depth', 'total_slices'):
            unit = 'count'
        catalog.append({'source_path': path, 'value': value, 'query_ids': list(ids), 'unit': unit,
                        'scope': scope, 'estimated': bool(estimated and key == 'target_contribution')})

    walk(inp, '')
    return catalog


_TOKEN = re.compile(r'([^.\[\]]+)|\[(\d+)\]')


def resolve_path(inp, path):
    """Value at `results[0].path[2].items[1].contribution`, or None if the path is invalid."""
    node = inp
    for name, index in _TOKEN.findall(path or ''):
        try:
            node = node[int(index)] if index else node[name]
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    return node


def _nearest_query_id(inp, path):
    """query_id(s) of the closest enclosing object of a path (for query tables too)."""
    node, ids = inp, []
    for name, index in _TOKEN.findall(path or ''):
        if isinstance(node, dict):
            ids = node.get('query_ids') or ([node['query_id']] if node.get('query_id') else ids)
        try:
            node = node[int(index)] if index else node[name]
        except (KeyError, IndexError, TypeError, ValueError):
            return ids
    return ids


def attach_number(number, inp, catalog_index):
    """Fill value/unit/scope/estimate/query_id of a NumberRef from its source_path.

    Returns an error string, or None. Numbers without a source_path keep the model's
    value and are checked by the ordinary citation rules.
    """
    path = getattr(number, 'source_path', None)
    if not path:
        if number.value is None or number.unit is None:
            return 'needs a source_path (or a value and unit copied from a query table)'
        return None
    typed = catalog_index.get(path)
    value = typed['value'] if typed else resolve_path(inp, path)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return f"source_path '{path}' does not point to a number in the input"
    number.value = value
    if typed:
        number.unit, number.scope, number.estimated = typed['unit'], typed['scope'], typed['estimated']
        if typed['query_ids'] and number.query_id not in typed['query_ids']:
            number.query_id = typed['query_ids'][0]
    else:
        ids = _nearest_query_id(inp, path)
        if ids and number.query_id not in ids:
            number.query_id = ids[0]
        if number.unit is None:
            return f"source_path '{path}' is not a typed attribution number; give its unit"
    if not number.query_id:
        return f"source_path '{path}' has no query_id in the input"
    return None


def number_issues(number, catalog):
    """Precise optional paths disambiguate equal values used in different roles."""
    value = number.value
    candidates = [c for c in catalog if abs(c['value'] - value) <= 1e-9 + abs(value) * 1e-6
                  and number.query_id in c['query_ids']]
    source = getattr(number, 'source_path', None)
    if source:
        candidates = [c for c in candidates if c['source_path'] == source]
        if not candidates:
            return ['source_path does not match this value and query_id']
    # Query tables and legacy numeric fields may have no typed catalog entry.
    if not candidates:
        return []
    typed = [c for c in candidates if c['unit'] == number.unit]
    if not typed:
        return ['incorrect unit; expected ' + ', '.join(sorted({c['unit'] for c in candidates}))]
    scope = getattr(number, 'scope', None)
    if scope and not any(c['scope'] == scope for c in typed):
        return ['incorrect contribution scope']
    if any(c['estimated'] for c in typed) and getattr(number, 'estimated', None) is not True:
        return ['target contribution must be marked estimated']
    return []
