"""Aggregate explicit denominators, execution metrics and paraphrase consistency."""
import math
from collections import Counter, defaultdict
from .common import PASS, FAIL, NA, UNCOVERED


def percentile(values, q):
    if not values:
        return None
    values=sorted(values);index=(len(values)-1)*q
    a,b=math.floor(index),math.ceil(index)
    return values[a]+(values[b]-values[a])*(index-a)


def summarize(trials):
    metrics=defaultdict(list)
    for trial in trials:
        for item in trial['scores']['checks']:
            metrics[item['name']].append(item)
    overview={}
    for name,items in metrics.items():
        counts=Counter(i['status'] for i in items)
        eligible=counts[PASS]+counts[FAIL]
        values=[i['value'] for i in items if i['status'] in (PASS,FAIL) and i.get('value') is not None]
        overview[name]={'status_counts':{s:counts[s] for s in (PASS,FAIL,NA,UNCOVERED)},
                        'eligible':eligible,'pass_rate':counts[PASS]/eligible if eligible else None,
                        'macro_value':sum(values)/len(values) if values else None}
    recalls=metrics.get('events.synthetic_recall',[])
    positive=sum(i.get('expected_positive',0) for i in recalls)
    tp=sum(i.get('true_positive',0) for i in recalls)
    precisions=metrics.get('events.labelled_precision',[])
    labelled_tp=sum(i.get('true_positive',0) for i in precisions)
    labelled_fp=sum(i.get('false_positive',0) for i in precisions)
    latencies=[t['elapsed_seconds'] for t in trials]
    calls=[]
    for t in trials:
        events=t.get('trace',{}).get('events',[])
        coverage=t.get('trace',{}).get('coverage',{})
        calls.append({'trial_id':t['trial_id'],
            'model_calls':sum(e['kind']=='model' for e in events) if coverage.get('model_requests') else None,
            'tool_calls':sum(e['kind']=='tool' for e in events) if coverage.get('mcp_tools') else None})
    grouped=defaultdict(list)
    for t in trials:grouped[t['case_id']].append(t)
    consistency=[]
    for cid,items in grouped.items():
        signatures=[]
        for t in items:
            output=t.get('output') or {};task=output.get('attribution_task') or {}
            signatures.append((output.get('intent'),task.get('metric'),task.get('start'),task.get('end')))
        consistency.append({'case_id':cid,'trials':len(items),
            'distinct_versions':len({t['version_id'] for t in items}),
            'task_signatures_consistent':len(set(signatures))==1 if len(items)>1 and all(s[0] for s in signatures) else None,
            'all_planner_checks_pass':all(c['status']==PASS for t in items for c in t['scores']['checks'] if c['name'].startswith('planner.')) if any(c['name'].startswith('planner.') for t in items for c in t['scores']['checks']) else None})
    token_usage=[]
    for trial in trials:
        usage=[e.get('usage') for e in trial.get('trace',{}).get('events',[]) if e['kind']=='model']
        known=[u for u in usage if isinstance(u,dict)]
        token_usage.append({'trial_id':trial['trial_id'],'model_attempts':len(usage),
            'usage_observed_attempts':len(known),'usage_missing_attempts':len(usage)-len(known),
            **{key:sum(u.get(key) or 0 for u in known) if known else None for key in ('input_tokens','output_tokens','total_tokens')}})
    return {'token_usage_per_trial':token_usage,'trials':len(trials),'base_cases':len(grouped),
        'execution_status_counts':dict(Counter(t['execution_status'] for t in trials)),
        'output_status_counts':dict(Counter((t.get('output') or {}).get('status','missing') for t in trials)),
        'latency_seconds':{'p50':percentile(latencies,.5),'p95':percentile(latencies,.95),
            'denominator':len(latencies),'includes_failures_and_timeouts':True,
            'timeouts':sum(t['execution_status']=='timeout' for t in trials)},
        'metrics':overview,
        'events':{'micro_synthetic_recall':tp/positive if positive else None,
            'recall_denominator':positive,
            'micro_labelled_precision':labelled_tp/(labelled_tp+labelled_fp) if labelled_tp+labelled_fp else None,
            'unknown_predictions':sum(i.get('unknown',0) for i in precisions),
            'labelled_prediction_count':labelled_tp+labelled_fp,
            'total_predictions':sum(i.get('predicted',0) for i in precisions)},
        'calls_per_trial':calls,
        'calls_mean':{k:sum(t[k] for t in calls if t[k] is not None)/sum(t[k] is not None for t in calls)
                      if any(t[k] is not None for t in calls) else None for k in ('model_calls','tool_calls')},
        'paraphrase_consistency':consistency,
        'end_to_end_pass_rate':None,
        'end_to_end_note':'No approved complete pass contract; deterministic results are not full-task success.',
        'repeat_metrics':{'pass_at_1':None,'pass_at_k':None,'pass_power_k':None,
            'reason':'Full-task binary pass is undefined. Paraphrases are not independent repeat trials.'}}


def markdown(summary):
    lines=['# Evaluation results','',f"Trials: {summary['trials']}; base cases: {summary['base_cases']}.",'',
        'Full-task pass rate is not reported until semantic judgments and task pass contracts are defined.','',
        '| Check | PASS | FAIL | N/A | UNCOVERED | Eligible | Pass rate |',
        '|---|---:|---:|---:|---:|---:|---:|']
    for name,item in summary['metrics'].items():
        c=item['status_counts'];rate=f"{item['pass_rate']:.1%}" if item['pass_rate'] is not None else 'N/A'
        lines.append(f"| {name} | {c[PASS]} | {c[FAIL]} | {c[NA]} | {c[UNCOVERED]} | {item['eligible']} | {rate} |")
    latency=summary['latency_seconds']
    lines+=['','## Execution','',f"Latency P50/P95 (seconds): {latency['p50']} / {latency['p95']}. Timeouts: {latency['timeouts']}.",
            f"Mean observed SDK model requests / MCP tool attempts: {summary['calls_mean']['model_calls']} / {summary['calls_mean']['tool_calls']}.",
            '', 'Event recall measures simulator-label recovery. Labelled precision excludes unknown predictions; inspect coverage and unknown counts in summary.json.']
    return '\n'.join(lines)+'\n'
