"""Validate observable scheduling constraints, not a single prescribed tool path."""
import json
from datetime import date, timedelta
from .common import PASS, FAIL, NA, UNCOVERED, check

ALLOWED = {'query': {'get_metric','run_sql'},
           'attribution': {'get_metric','query_metric','search_events'},
           'report': set(), 'critic': set(), 'router': set(), 'splitter': set(), 'memory': set()}


def scheduling_scores(case, trial, registry):
    trace = trial.get('trace', {})
    coverage = trace.get('coverage', {})
    if not coverage.get('mcp_tools') or not coverage.get('agent_stages'):
        return [check('schedule.trace_coverage', UNCOVERED, 'Tool/stage instrumentation is missing; output alone cannot prove scheduling.')]
    events = trace.get('events', [])
    tools = [e for e in events if e['kind'] == 'tool']
    actions = [e for e in events if e['kind'] == 'action']
    by_id = {e['call_id']: e for e in events}
    expected = case.get('expected_task', {})
    metric = expected.get('metric')
    results = []
    invalid_trace=[]
    if len(by_id)!=len(events):invalid_trace.append('duplicate_call_ids')
    for event in events:
        parent=by_id.get(event.get('parent_call_id'))
        if event.get('parent_call_id') and (parent is None or parent['started']>event['started'] or parent['finished']<event['finished']):
            invalid_trace.append(event['call_id'])
    results.append(check('schedule.trace_integrity',FAIL if invalid_trace else PASS,invalid_call_ids=invalid_trace))
    violations = [e['call_id'] for e in tools if e['name'] not in ALLOWED.get(e['agent'],set())]
    results.append(check('schedule.tool_permissions', FAIL if violations else PASS, invalid_call_ids=violations))
    stage_names = {e['name'] for e in events if e['kind']=='agent'}
    expected_stage = expected.get('intent')
    if expected_stage in ('attribution','query'):
        wrong = 'query' if expected_stage=='attribution' else 'attribution'
        results.append(check('schedule.agent_route', PASS if expected_stage in stage_names and wrong not in stage_names else FAIL,
                             expected=expected_stage, actual=sorted(stage_names)))
    if expected.get('report_required'):
        results.append(check('schedule.report_stage', PASS if 'report' in stage_names and (trial.get('output') or {}).get('report') else FAIL))
        results.append(check('schedule.critic_stage', PASS if any(e.get('agent')=='critic' and e['kind']=='sdk_run' for e in events) else FAIL,
                             'The current checked-report contract requires a Critic stage.'))
    # Reachability comes from actual registered decompositions, not arbitrary requested metric names.
    metrics = {m['name']:m for m in registry.get('metrics',[])}
    reachable = {metric} if metric else set()
    pending=list(reachable)
    while pending:
        definition=metrics.get(pending.pop(),{})
        specs=[definition.get('decomposition_spec',{}),*definition.get('decomposition_alternatives',[])]
        for spec in specs:
            for f in spec.get('factors',[]):
                if f['metric'] not in reachable:
                    reachable.add(f['metric']);pending.append(f['metric'])
        if definition.get('weight_metric') and definition['weight_metric'] not in reachable:
            reachable.add(definition['weight_metric']);pending.append(definition['weight_metric'])
    bad_parameters, missing_definitions = [], []
    previous_definitions=set()
    investigation_start=date.fromisoformat(expected['start']) if expected.get('start') else None
    investigation_end=date.fromisoformat(expected['end']) if expected.get('end') else None
    windows={(expected.get('start'),expected.get('end')),
             *((p['start'],p['end']) for p in expected.get('baseline_windows',[]))}
    for event in tools:
        args=event.get('arguments',{})
        name=event['name']
        if event['agent']!='attribution':
            continue
        if name=='get_metric' and event['status']=='ok':
            if args.get('metric'): previous_definitions.add(args['metric'])
            continue
        if name=='query_metric':
            requested=args.get('metric');definition=metrics.get(requested,{})
            filters=args.get('filters') or {};dim=args.get('dimension')
            if not isinstance(filters,dict):
                bad_parameters.append(event['call_id']);continue
            try:
                pair=(args['start'],args['end'])
                a,b=date.fromisoformat(pair[0]),date.fromisoformat(pair[1])
                valid_window = pair in windows or (args.get('grain')=='day' and investigation_start is not None and
                    a==investigation_start-timedelta(days=7) and b==investigation_end)
            except (KeyError,ValueError,TypeError):
                valid_window=False
            dimensions=set(filters)|({dim} if dim else set())
            legal=requested in reachable and bool(definition) and dimensions <= set(definition.get('dimensions',[])) and len(dimensions)<=2
            legal &= valid_window and args.get('grain') in (None,'day','week')
            legal &= all(isinstance(v,list) and v and all(x is None or isinstance(x,str) for x in v) for v in filters.values())
            if not legal:
                bad_parameters.append(event['call_id'])
            if requested not in previous_definitions:
                # Denominator queries may be issued directly from an already read rate definition.
                implicit=any(metrics.get(m,{}).get('weight_metric')==requested for m in previous_definitions)
                if not implicit: missing_definitions.append(event['call_id'])
        if name=='search_events' and investigation_start is not None:
            allowed={'start':str(investigation_start-timedelta(days=7)),'end':str(investigation_end)}
            if any(args.get(k)!=v for k,v in allowed.items()):bad_parameters.append(event['call_id'])
    results.append(check('schedule.parameters', FAIL if bad_parameters else PASS, invalid_call_ids=bad_parameters))
    results.append(check('schedule.metric_definition_first', FAIL if missing_definitions else PASS, invalid_call_ids=missing_definitions))
    if expected_stage=='attribution':
        if not coverage.get('semantic_actions'):
            results.append(check('schedule.required_actions', UNCOVERED, 'Investigation semantic actions not captured.'))
        else:
            checks=[a for a in actions if a['name']=='check_anomaly' and a['status']=='ok']
            results.append(check('schedule.baseline_check', PASS if checks else FAIL))
            total_pairs={(t['arguments'].get('start'),t['arguments'].get('end')) for t in tools
                if t['name']=='query_metric' and t['status']=='ok' and t['arguments'].get('metric')==metric
                and not t['arguments'].get('dimension') and not t['arguments'].get('grain') and not t['arguments'].get('filters')}
            results.append(check('schedule.baseline_queries', PASS if windows <= total_pairs else FAIL,
                                 missing_windows=sorted(windows-total_pairs)))
            result=(trial.get('output') or {}).get('attribution') or {}
            untraced=[]
            for step in result.get('path',[]):
                matching=next((a for a in actions if a['name']==step.get('kind') and a['status']=='ok'
                    and (a.get('output') or {}).get('step_id')==step.get('step_id')),None)
                if not step.get('step_id') or matching is None or not checks or checks[0]['finished']>matching['started']:
                    untraced.append(step.get('step_id'))
            results.append(check('schedule.reported_steps_traced',FAIL if untraced else PASS,untraced_step_ids=untraced))
            if result.get('root_causes'):
                drills=[a for a in actions if a['name']=='drilldown' and a['status']=='ok']
                searches=[a for a in actions if a['name']=='events' and a['status']=='ok']
                dependency_errors,numerical_only=[],[]
                for cause in result['root_causes']:
                    step_id=cause.get('step_id')
                    drill=next((d for d in drills if (d.get('output') or {}).get('step_id')==step_id),None)
                    if cause.get('event_check_status')=='not_checked':
                        # Numerical-only driver: needs a traced slice and must cite no event.
                        if not drill or cause.get('related_events'):
                            dependency_errors.append(step_id)
                        else:
                            numerical_only.append(step_id)
                        continue
                    search=next((s for s in searches if (s.get('output') or {}).get('step_id')==step_id and
                        str(s.get('output',{}).get('value'))==str(cause.get('name',cause.get('slice')))),None)
                    if not drill or not search or drill['finished']>search['started']:
                        dependency_errors.append(step_id)
                results.append(check('schedule.slice_before_event_evidence',FAIL if dependency_errors else PASS, step_ids=dependency_errors,
                                     unchecked_numerical_step_ids=numerical_only))
            elif result.get('status')=='ok':
                results.append(check('schedule.slice_before_event_evidence',FAIL,'Successful attribution has no selected causes.'))
            else:
                results.append(check('schedule.slice_before_event_evidence',NA,'No selected cause; no event association to validate.'))
    # Verify every nonempty filter is applied to all metric/reference windows of that scoped partition.
    partition_queries={}
    for tool in tools:
        a=tool.get('arguments',{})
        if tool['name']=='query_metric' and tool['status']=='ok' and not a.get('grain'):
            key=json.dumps({k:a.get(k) for k in ('metric','dimension','filters')},sort_keys=True)
            partition_queries.setdefault(key,set()).add((a.get('start'),a.get('end')))
    inconsistent=[key for key,pairs in partition_queries.items() if not windows <= pairs]
    results.append(check('schedule.scope_consistency',FAIL if inconsistent else PASS, incomplete_partitions=inconsistent))
    # Retries/redundancy are efficiency diagnostics, not an automatic correctness failure.
    seen=set();duplicates=0
    for t in tools:
        key=(t['agent'],t['name'],json.dumps(t.get('arguments',{}),sort_keys=True))
        duplicates+=key in seen;seen.add(key)
    results.append(check('schedule.efficiency',PASS, duplicate_tool_calls=duplicates,
                         failed_tool_attempts=sum(t['status']!='ok' for t in tools), tool_calls=len(tools)))
    return results
