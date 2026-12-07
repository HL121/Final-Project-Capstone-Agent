"""Inspect saved run evidence before expanding an expensive live evaluation."""
import argparse
import json
from pathlib import Path
from .common import save
from .storage import load_snapshots, load_trials, trace_records


def inspect_run(path):
    path=Path(path);manifest=json.loads((path/'manifest.json').read_text());issues=[];notes=[]
    bundle=load_snapshots(path)
    for name in ('runtime','benchmark'):
        if name not in bundle:issues.append('Missing '+name+' snapshot')
    trials=load_trials(path)
    if not trials:issues.append('No terminal trial records.')
    inspected=[]
    for trial in trials:
        from .storage import trial_id
        identity=trial_id(trial)
        events=trial.get('trace',{}).get('events',[])
        models=[e for e in events if e['kind']=='model'];tools=[e for e in events if e['kind']=='tool']
        missing=[]
        if trial.get('schema_version')!='2.0':missing.append('schema_version')
        if trial.get('execution_status')!='completed':missing.append('successful_complete_execution')
        if not trial.get('output'):missing.append('final_output')
        if (trial.get('output') or {}).get('status')=='error':missing.append('agent_returned_error')
        if not trial.get('stage_outputs'):missing.append('stage_outputs')
        if not models:missing.append('real_model_requests')
        for e in models:
            args=e['arguments']
            if not any(k in args for k in ('input','args','kwargs')):missing.append('model_input:'+e['call_id'])
            if e['status']=='ok' and ('output' not in e or not e.get('usage')):missing.append('model_output_or_usage:'+e['call_id'])
            if not any(k in args for k in ('model_settings','args','kwargs')):missing.append('model_settings:'+e['call_id'])
        for e in tools:
            if e['status']=='ok' and 'output' not in e:missing.append('tool_output:'+e['call_id'])
        if not tools:missing.append('real_tools')
        if (trial.get('output') or {}).get('attribution') and not any(e['kind']=='agent' and e['agent']=='attribution' and 'output' in e for e in events):missing.append('attribution_stage_output')
        records=trace_records(path,identity)
        if not records:missing.append('durable_journal')
        else:
            ends={r['event']['call_id'] for r in records if r['record_type']=='span_end'}
            if any(e['call_id'] not in ends for e in events):missing.append('incomplete_journal')
        issues += [identity+': '+item for item in missing]
        inspected.append({'trial_id':identity,'model_calls':len(models),'tool_calls':len(tools),'missing':missing,
            'agent_status':(trial.get('output') or {}).get('status')})
    if manifest.get('audit_receipt','').startswith('missing'):notes.append('Previous exact benchmark audit receipt is unavailable; current source/snapshot hashes were checked.')
    return {'ready_for_post_run_analysis':not issues,'issues':issues,'notes':notes,'trials':inspected,
        'boundary':'Evidence capture readiness, not proof of answer correctness. Lost in-flight provider responses cannot be recovered.'}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('run',type=Path);args=parser.parse_args()
    report=inspect_run(args.run);save(args.run/'preflight.json',report)
    print(json.dumps(report,indent=2));return int(bool(report['issues']))


if __name__=='__main__':raise SystemExit(main())
