"""Deterministic task/number/event checks; no model judge or gold input leakage."""
from .common import PASS, FAIL, NA, UNCOVERED, check, combined, near


def attribution(trial):
    return (trial.get('output') or {}).get('attribution') or {}


def planner_scores(case, trial):
    expected = case.get('expected_router')
    if not expected or not expected.get('evaluation_enabled', True):
        return [check('planner', NA, 'No eligible router reference.')]
    output = trial.get('output') or {}
    routes = [e.get('output', {}) for e in trial.get('trace', {}).get('events', [])
              if e['kind'] == 'agent' and e['name'] == 'router' and e['status'] == 'ok']
    actual = routes[-1] if len(routes) == 1 else None
    task = output.get('attribution_task') or {}
    results = []
    for field in ('intent', 'metric', 'start', 'end', 'baseline_start', 'baseline_end', 'report_requested', 'report_declined'):
        if actual is not None:
            found = actual.get(field)
        elif field == 'intent':
            found = output.get('intent')
        elif field in ('metric', 'start', 'end') and task:
            found = task.get(field)
        else:
            results.append(check('planner.'+field, UNCOVERED, 'Explicit router decision was not captured.'))
            continue
        results.append(check('planner.'+field, PASS if found == expected.get(field) else FAIL,
                             expected=expected.get(field), actual=found))
    return results


def numeric_scores(case, trial):
    ref = case.get('numeric_reference')
    if ref is None:
        return [check('numeric', NA, 'No numerical reference for this case.')]
    result = attribution(trial)
    observed = result.get('anomaly', {})
    tolerance = case.get('scoring', {}).get('contribution_reference', {}).get('tolerance')
    results = []
    fields = ('current_value', 'baseline_value', 'absolute_change', 'change_pct', 'baseline_sd', 'score')
    for key in fields:
        results.append(check('numeric.'+key,
            PASS if key in observed and near(observed[key], ref[key], tolerance) else FAIL,
            expected=ref[key], actual=observed.get(key)))
    results.append(check('numeric.anomaly_rule', PASS if observed.get('state') == ref['anomaly_state'] else FAIL,
                         'Heuristic rule agreement, not detection accuracy.',
                         expected=ref['anomaly_state'], actual=observed.get('state')))
    windows = result.get('baseline_period', {}).get('windows')
    results.append(check('numeric.baseline_windows', PASS if windows == case['expected_task']['baseline_windows'] else FAIL,
                         expected=case['expected_task']['baseline_windows'], actual=windows))
    if not result:
        results.append(check('contribution', FAIL, 'Eligible attribution result is missing.'))
        return results
    steps = result.get('path', [])
    if not steps:
        results.append(check('contribution', NA, 'No optional contribution step was produced; completeness is checked separately.'))
    for index, step in enumerate(steps):
        prefix = f'contribution.step{index+1}'
        if step.get('kind') == 'decompose':
            expected = ref.get('factor_decomposition')
            if step.get('metric') != case['expected_task']['metric'] or step.get('decomposition_id', 'primary') != 'primary' or expected is None:
                results.append(check(prefix, UNCOVERED, 'Alternative/factor decomposition has no matching reference.'))
                continue
            gold = {x['metric']: x for x in expected['items']}
            items = step.get('items', [])
            failures = []
            if len(items) != len(gold) or len({i.get('name') for i in items}) != len(items):
                failures.append('missing_or_duplicate_factors')
            for item in items:
                target = gold.get(item.get('name'))
                if target is None:
                    failures.append('unknown_factor'); continue
                for field, value in {'contribution': target['contribution'], 'current_value': target['values'][0],
                                     'baseline_value': sum(target['values'][1:])/4}.items():
                    if field not in item or not near(item[field], value, tolerance):
                        failures.append(item['name']+'.'+field)
                if item.get('transform') != target['transform']:
                    failures.append(item['name']+'.transform')
            for field, value in {'absolute_change': ref['absolute_change'], 'residual': expected['residual']}.items():
                if field not in step or not near(step[field], value, tolerance):
                    failures.append(field)
            results.append(check(prefix, FAIL if failures else PASS, mismatches=failures))
        elif step.get('kind') == 'drilldown':
            target = next((p for p in ref['slice_partitions'] if p['metric'] == step.get('metric') and
                           p['dimension'] == step.get('dimension') and p['filters'] == step.get('filters', {}) and
                           p['depth'] == step.get('depth', 1)), None)
            if target is None:
                results.append(check(prefix, UNCOVERED, 'Depth-2, different metric or unreferenced dimension.'))
                continue
            gold = {i['slice']: i for i in target['items']}
            items = step.get('items', [])
            failures = []
            keys = [i.get('slice', i.get('name')) for i in items]
            if len(set(keys)) != len(keys) or set(keys) != set(gold):
                failures.append('slice_partition_keys')
            for key, item in zip(keys, items):
                if key not in gold:
                    continue
                for field in ('current_value', 'baseline_value', 'contribution', 'local_contribution',
                              'global_contribution', 'target_contribution', 'rate_effect', 'mix_effect'):
                    if gold[key].get(field) is None and field not in item:
                        continue
                    if field not in item or not near(item[field], gold[key].get(field), tolerance):
                        failures.append(f'{key}.{field}')
            if step.get('contribution_scope') != target['contribution_scope']:
                failures.append('contribution_scope')
            if not near(step.get('residual'), target['residual'], tolerance):
                failures.append('residual')
            results.append(check(prefix, FAIL if failures else PASS, mismatches=failures))
        else:
            results.append(check(prefix, UNCOVERED, 'Unknown step type.'))
    return results


def localization_scores(case, trial):
    config = case.get('scoring', {})
    if not config.get('localization_enabled'):
        return [check('localization.hit_at_k', NA, 'Strict authored-target ranking is disabled by benchmark review.')]
    expected = case['expected_localization']['targets']
    scopes = []
    for cause in attribution(trial).get('root_causes', []):
        scope = {**cause.get('filters', {}), cause.get('dimension'): [cause.get('slice', cause.get('name'))]}
        if scope not in scopes:
            scopes.append(scope)
    return [check(f'localization.hit_at_{k}', PASS if any(t['scope'] == s for t in expected for s in scopes[:k]) else FAIL,
                  value=int(any(t['scope'] == s for t in expected for s in scopes[:k])))
            for k in config.get('slice_hit_at', [1, 3])]


def event_scores(case, trial):
    profile = case.get('scoring', {}).get('synthetic_event_recovery')
    if not profile:
        return [check('events', NA, 'No simulator recovery profile.')]
    predictions = {}
    for cause in attribution(trial).get('root_causes', []):
        for event in cause.get('related_events', []):
            predictions.setdefault(event['event_id'], []).append((cause, event))
    selected = set(predictions)
    positives, negatives = set(profile['positive_event_ids']), set(profile['known_negative_event_ids'])
    tp, fp = len(selected & positives), len(selected & negatives)
    unknown = selected-positives-negatives
    labels = {'true_positive': tp, 'false_positive': fp, 'expected_positive': len(positives),
              'predicted': len(selected), 'unknown': len(unknown), 'unknown_ids': sorted(unknown),
              'prediction_label_coverage': (tp+fp)/len(selected) if selected else None}
    results = [check('events.synthetic_recall', PASS if tp == len(positives) else FAIL,
                     'Simulator-ID recovery, not observational causal accuracy.', value=tp/len(positives), **labels)
               if positives else check('events.synthetic_recall', NA, 'Empty positive set.', **labels)]
    results.append(check('events.labelled_precision', PASS if fp == 0 else FAIL, value=tp/(tp+fp), **labels)
                   if tp+fp else check('events.labelled_precision', NA, 'No labelled predictions.', **labels))
    public = {e['event_id']: e for e in case.get('reference_context_private', {}).get('public_event_records', [])}
    contradictions, unverified = [], []
    for eid in selected & positives:
        expected_scope = public.get(eid, {}).get('scope', {})
        compatible = False
        for cause, event in predictions[eid]:
            scope = {**cause.get('filters', {}), cause.get('dimension'): [cause.get('slice', cause.get('name'))]}
            conflict = any(not set(values) & set(scope[d]) for d, values in expected_scope.items() if d in scope)
            compatible |= not conflict and all(d in scope for d in expected_scope)
            if conflict or event.get('scope_match') == 'conflicting_slice' or event.get('role') == 'excluded_scope_conflict':
                contradictions.append(eid)
        if not compatible:
            unverified.append(eid)
    results.append(check('events.association_scope', FAIL if contradictions else UNCOVERED if unverified else PASS if selected & positives else NA,
                         contradictory_ids=contradictions, unverified_ids=unverified))
    return results


def query_scores(case, trial):
    ref = case.get('expected_query')
    if not ref:
        return [check('query.result', NA, 'This case has no query-table reference.')]
    result = (trial.get('output') or {}).get('query') or {}
    if result.get('truncated'):
        return [check('query.result', FAIL, 'Truncated result cannot satisfy a full-table reference.')]
    if result.get('columns') != ref['columns']:
        return [check('query.result', FAIL, 'Column contract differs.')]
    rows, gold = result.get('rows', []), ref['rows']
    def matches(a, b):
        return len(a) == len(b) and all(near(x,y,ref.get('tolerance')) if isinstance(y,(int,float)) and not isinstance(y,bool) else x == y for x,y in zip(a,b))
    if ref.get('ordered', False):
        passed = len(rows) == len(gold) and all(matches(a,b) for a,b in zip(rows,gold))
    else:
        remaining = list(rows)
        for row in gold:
            index = next((i for i,x in enumerate(remaining) if matches(x,row)), None)
            if index is None:
                return [check('query.result', FAIL, 'Missing or incorrect result row.')]
            remaining.pop(index)
        passed = not remaining
    return [check('query.result', PASS if passed else FAIL)]


def report_numeric_scores(case, trial):
    report=(trial.get('output') or {}).get('report')
    if not case.get('expected_task',{}).get('report_required') and report is None:
        return [check('report.structured_numbers', NA)]
    if report is None:
        return [check('report.structured_numbers', FAIL, 'Required report is missing.')]
    evidence={}
    def walk(node, ids=()):
        if isinstance(node,dict):
            own=node.get('query_ids') or ([node['query_id']] if node.get('query_id') else None)
            scope=own or ids
            for value in node.values():walk(value,scope)
        elif isinstance(node,list):
            for value in node:walk(value,ids)
        elif isinstance(node,(int,float)) and not isinstance(node,bool):
            for q in ids:evidence.setdefault(q,[]).append(node)
    walk(attribution(trial))
    query=(trial.get('output') or {}).get('query')
    if query:walk(query)
    for event in trial.get('trace',{}).get('events',[]):
        if event['kind']=='tool' and event['status']=='ok':
            data=event.get('output',{})
            if isinstance(data,dict) and data.get('query_id'):
                walk(data,[data['query_id']])
    numbers=[]
    def collect(node):
        if isinstance(node,dict):
            if 'query_id' in node and 'value' in node and isinstance(node['value'],(int,float)):
                numbers.append(node)
            for value in node.values():collect(value)
        elif isinstance(node,list):
            for value in node:collect(value)
    collect(report)
    wrong=[{'query_id':n['query_id'],'value':n['value']} for n in numbers
           if not any(near(n['value'],v) for v in evidence.get(n['query_id'],[]))]
    return [check('report.structured_numbers',FAIL if wrong else PASS if numbers else UNCOVERED,
                  'Checks structured numeric provenance only; prose/units/scope still need semantic review.',
                  checked_numbers=len(numbers), unsupported_numbers=len(wrong),
                  structured_number_error_rate=len(wrong)/len(numbers) if numbers else None,
                  mismatches=wrong)]


def score(case, trial, registry):
    from .scheduling import scheduling_scores
    results = [check('execution', PASS if trial['execution_status'] == 'completed' and
                     (trial.get('output') or {}).get('status') not in ('error', None) else FAIL,
                     actual=trial['execution_status'])]
    results += planner_scores(case,trial) + numeric_scores(case,trial) + localization_scores(case,trial)
    results += event_scores(case,trial) + query_scores(case,trial) + report_numeric_scores(case,trial) + scheduling_scores(case,trial,registry)
    schedule=[c for c in results if c['name'].startswith('schedule.') and c['name']!='schedule.efficiency']
    results.append(check('schedule.overall',combined(schedule),'Constraint compliance, not an exact-path match.'))
    planner=[c for c in results if c['name'].startswith('planner.')]
    results.append(check('planner.overall',combined(planner)))
    results.append(check('report.semantic', UNCOVERED, 'Requires independent semantic judgment, not the online Critic verdict.')
                   if case.get('expected_task',{}).get('report_required') else check('report.semantic',NA))
    results.append(check('end_to_end', UNCOVERED, 'Benchmark has no approved full-task pass predicate.'))
    return {'checks': results, 'deterministic_status': combined([c for c in results if c['name'] not in ('end_to_end','report.semantic')]),
            'end_to_end_status': UNCOVERED}
