"""Run audited ChatBI cases or rescore saved trial records. Defaults to dry-run."""
import argparse
import asyncio
import hashlib
import json
import os
import time
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

from .common import plain, save
from .scorers import score
from .summary import summarize, markdown
from .tracing import Recorder
from .storage import (Journal, recover, run_lock, runtime, trial_id, TrialSink,
                      load_trials, load_snapshots, migrate_legacy, jsonl_rows, append_jsonl, trace_records)

ROOT=Path(__file__).resolve().parents[1]
DEFAULT_BENCHMARK=ROOT/'data/benchmark/benchmark.json'


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_suite(path, verify_snapshot=True):
    path=Path(path).resolve();benchmark=json.loads(path.read_text())
    report_path=path.parent/'audit_results.json'
    evidence=path.parent/benchmark['reference_generation']['evidence_file']
    if not evidence.exists():raise ValueError('Missing reference evidence file.')
    if report_path.exists():
        report=json.loads(report_path.read_text())
        if report.get('failure_count')!=0 or report.get('reviewed_benchmark_sha256')!=digest(path):
            raise ValueError('Benchmark bytes do not match a passing audit.')
        if report.get('reviewed_evidence_sha256')!=digest(evidence):
            raise ValueError('Reference evidence bytes do not match the audit.')
    elif benchmark.get('audit',{}).get('status')!='passed':
        raise ValueError('Benchmark has neither an audit receipt nor a passing audit declaration.')
    for relative,expected in benchmark['sources_sha256'].items():
        if digest(ROOT/relative)!=expected:raise ValueError('Changed benchmark source: '+relative)
    if verify_snapshot:
        for relative,expected in benchmark['reference_generation']['parquet_sha256'].items():
            if digest(ROOT/relative)!=expected:raise ValueError('Changed data snapshot: '+relative)
    return benchmark


def select(benchmark, cases=None, versions=None, repeats=1, limit=None):
    cases=set(cases or []);versions=set(versions or ['v1','v2','v3'])
    known={c['case_id'] for c in benchmark['cases']}
    if cases-known:raise ValueError('Unknown case IDs: '+str(sorted(cases-known)))
    if versions-{'v1','v2','v3'}:raise ValueError('Unknown question version.')
    if repeats<1:raise ValueError('Repeats must be positive.')
    chosen=[]
    for case in benchmark['cases']:
        if case.get('blocked_reasons') or cases and case['case_id'] not in cases:continue
        for v in case['question_versions']:
            if v['version_id'] not in versions:continue
            for repeat in range(1,repeats+1):
                chosen.append({'case_id':case['case_id'],'version_id':v['version_id'],
                    'repeat':repeat,'question':v['input']['question']})
    return chosen[:limit] if limit else chosen


def score_safely(case,trial,registry):
    try:
        return score(case,trial,registry)
    except Exception as exc:
        fallback=score(case,{**trial,'output':None,'trace':{}},registry)
        fallback['checks'].append({'name':'scorer_error','status':'UNCOVERED','reason':type(exc).__name__})
        return fallback


def live_handler(recorder):
    from agent.planner_agent.planner import run_planner, _checked_report
    from agent.planner_agent.planner_routing import route_question, split_question
    from agent.query_agent.query import run_query
    from agent.attribution_agent.attribution import run_attribution
    def wrap(name, fn):
        async def call(*args,**kwargs):return await recorder.agent_call(name,fn,*args,**kwargs)
        return call
    async def run(question):
        return await run_planner(question,query=wrap('query',run_query),attribution=wrap('attribution',run_attribution),
            report=wrap('report',_checked_report),route=wrap('router',route_question),split=wrap('splitter',split_question))
    return run


async def run_trial(item, case, registry, timeout, handler=None, checkpoint=None, progress=None):
    journal=(checkpoint.journal if isinstance(checkpoint,TrialSink) else Journal(Path(checkpoint).with_suffix('.trace.jsonl'))) if checkpoint else None
    if journal:journal.append('trial_start',item=item,timeout_seconds=timeout,coverage='full_live' if handler is None else 'injected')
    recorder=Recorder(journal);started=time.monotonic()
    trial={**item,'trial_id':f"{item['case_id']}__{item['version_id']}__r{item['repeat']}",
        'execution_status':'completed','output':None}
    async def heartbeat():
        while True:
            await asyncio.sleep(15)
            if progress:progress(recorder,time.monotonic()-started)
    ticker=asyncio.create_task(heartbeat())
    try:
        if handler is None:
            call=live_handler(recorder)
            with recorder.instrument(),recorder.span('request','run_planner'):
                value=await asyncio.wait_for(call(item['question']),timeout)
        else:
            with recorder.span('request','injected_handler'):
                value=await asyncio.wait_for(handler(item['question'],recorder),timeout)
        trial['output']=plain(value)
        if not isinstance(trial['output'],dict):
            raise TypeError('Planner must return an object.')
    except asyncio.TimeoutError:
        trial['execution_status']='timeout'
    except Exception as exc:
        trial['execution_status']='exception';trial['error_type']=type(exc).__name__
    finally:
        ticker.cancel()
        with suppress(asyncio.CancelledError):await ticker
    trial['wall_elapsed_seconds']=time.monotonic()-started
    trial['elapsed_seconds']=min(trial['wall_elapsed_seconds'],timeout) if trial['execution_status']=='timeout' else trial['wall_elapsed_seconds']
    trial['timeout_seconds']=timeout
    trial['trace']={'coverage':recorder.coverage,'events':recorder.events,
        'counter_boundary':'SDK get_response calls and MCP call_tool attempts, including observed errors/cancellations. Internal provider HTTP retries are not independently visible.'}
    trial['schema_version']='2.0'
    trial['stage_outputs']=[{'agent':e['agent'],'call_id':e['call_id'],'output':e['output']} for e in recorder.events if e['kind']=='agent' and 'output' in e]
    trial['model_usage']=[{'call_id':e['call_id'],'agent':e['agent'],'model':e['arguments'].get('model'),
        'status':e['status'],'usage':e.get('usage')} for e in recorder.events if e['kind']=='model']
    trial['persistence_phase']='result_saved_before_scoring'
    if isinstance(checkpoint,TrialSink):checkpoint.write(trial)
    elif checkpoint:save(checkpoint,trial)
    trial['scores']=score_safely(case,trial,registry)
    trial['persistence_phase']='scored'
    if isinstance(checkpoint,TrialSink):checkpoint.write(trial)
    elif checkpoint:save(checkpoint,trial)
    return trial


def key(item):return (item['case_id'],item['version_id'],item['repeat'])


def refresh(path,trials,total,active=None):
    summary=summarize(trials)
    summary['trial_scores']={trial_id(t):t['scores'] for t in trials}
    save(path/'summary.json',summary)
    (path/'summary.md').write_text(markdown(summary))
    save(path/'progress.json',{'planned':total,'saved':len(trials),'remaining':total-len(trials),
        'active':active,'status_counts':summary['execution_status_counts'],'updated_at':datetime.now(timezone.utc).isoformat()})


def recovered_trial(item,journal,case,registry,timeout):
    metadata,events=recover(journal)
    if metadata.get('item')!=item:raise ValueError('Interrupted journal does not match the selected question.')
    stages=[{'agent':e['agent'],'call_id':e['call_id'],'output':e['output']} for e in events if e['kind']=='agent' and 'output' in e]
    trial={**item,'trial_id':f"{item['case_id']}__{item['version_id']}__r{item['repeat']}",
        'execution_status':'interrupted','output':None,'schema_version':'2.0','stage_outputs':stages,
        'elapsed_seconds':max((e.get('finished') or e.get('started',0) for e in events),default=0),
        'timeout_seconds':timeout,'trace':{'events':events,'coverage':{}},
        'persistence_phase':'recovered_without_agent_rerun',
        'recovery_note':'In-flight provider work may have occurred. Preserved evidence; no automatic repeat.'}
    trial['scores']=score_safely(case,trial,registry)
    return trial


async def execute(args):
    replay_original=None
    if args.replay and ((Path(args.replay)/'snapshots.json').exists() or (Path(args.replay)/'benchmark_snapshot.json').exists()):
        source=Path(args.replay);replay_original=json.loads((source/'manifest.json').read_text())
        for name,expected_hash in replay_original.get('snapshot_sha256',{}).items():
            if digest(source/name)!=expected_hash:raise ValueError('Replay snapshot changed: '+name)
        bundle=load_snapshots(source);benchmark=bundle['benchmark']
        registry=bundle.get('registry') or json.loads(bundle['runtime']['source_files']['data/metric_registry.json'])
    else:
        benchmark=load_suite(args.benchmark)
        registry=json.loads((ROOT/'data/metric_registry.json').read_text())
        bundle={}
    resume=getattr(args,'resume',None);live=bool(args.live or resume)
    if live:
        from dotenv import load_dotenv
        load_dotenv(ROOT/'.env')
        os.environ['METRICS_DATA_DIR']=str(ROOT/'data/business-records/generated')
        os.environ['METRIC_REGISTRY_PATH']=str(ROOT/'data/metric_registry.json')
        os.environ['EVENTS_PATH']=str(ROOT/'data/business-records/generated/records.json')
        from agent.vertex import configure_vertex_cli
        configure_vertex_cli()
    path=Path(resume or args.output or ROOT/'evaluation/runs'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ'))
    if not resume:path.mkdir(parents=True,exist_ok=False)
    elif not (path/'manifest.json').exists():raise ValueError('Resume directory has no manifest.')
    with run_lock(path):
        selected=select(benchmark,args.case,args.versions,args.repeats,args.limit)
        if resume:
            manifest=json.loads((path/'manifest.json').read_text())
            if manifest['mode']!='live':raise ValueError('Only a live run can be resumed.')
            if manifest['benchmark_sha256']!=digest(args.benchmark):raise ValueError('Benchmark changed since this run.')
            for name,expected_hash in manifest.get('snapshot_sha256',{}).items():
                if digest(path/name)!=expected_hash:raise ValueError('Saved snapshot changed: '+name)
            now=runtime(ROOT)
            if now['execution_fingerprint']!=manifest['runtime']['execution_fingerprint']:
                raise ValueError('Agent/tool source, model configuration or dependencies changed; Replay remains available.')
            if args.timeout!=manifest['timeout_seconds']:raise ValueError('Resume timeout differs from the original run.')
            if getattr(args,'extend',False):
                known={key(i) for i in manifest['selection']}
                manifest['selection'] += [i for i in selected if key(i) not in known]
            elif args.case or args.versions or args.limit or args.repeats!=1:
                raise ValueError('Use --extend to change the selection; ordinary resume uses the saved plan.')
            selected=manifest['selection'];manifest['selected_trials']=len(selected)
            bundle=load_snapshots(path)
            manifest.setdefault('resume_snapshots',[]).append(now)
            manifest.setdefault('resume_history',[]).append({'at':now['captured_at'],
                'snapshot_index':len(manifest['resume_snapshots'])-1})
            migrate_legacy(path)
        else:
            captured=runtime(ROOT)
            original_evidence=bundle.get('reference_evidence')
            if original_evidence is None:
                evidence_path=Path(args.benchmark).parent/'reference_evidence.json'
                original_evidence=json.loads(evidence_path.read_text()) if evidence_path.exists() else None
            bundle={'original_execution_runtime':bundle.get('original_execution_runtime') or bundle.get('runtime') if replay_original else None,
                    'runtime':captured,'benchmark':benchmark,'registry':registry,
                    'reference_evidence':original_evidence,'resume_history':[]}
            manifest={'schema_version':'3.0','storage_format':'jsonl-v1',
                'benchmark_sha256':replay_original['benchmark_sha256'] if replay_original else digest(args.benchmark),
                'benchmark_path':str(Path(args.benchmark).resolve()),
                'audit_receipt':'verified' if (Path(args.benchmark).parent/'audit_results.json').exists() else 'missing; source/snapshot hashes checked, exact previous audit binding unavailable',
                'mode':'replay' if args.replay else 'live' if live else 'dry_run',
                'selected_trials':len(selected),'skipped_blocked_cases':[c['case_id'] for c in benchmark['cases'] if c.get('blocked_reasons')],
                'created_at':datetime.now(timezone.utc).isoformat(),'timeout_seconds':args.timeout,
                'environment_policy':'Pinned audited dataset; no memory. No credentials are saved.',
                'runtime':{k:v for k,v in captured.items() if k!='source_files'},'selection':selected}
            if args.replay:manifest['replay_source']=str(Path(args.replay).resolve())
        manifest['storage_format']='jsonl-v1'
        if not resume or not (path/'snapshots.json').exists():save(path/'snapshots.json',bundle)
        manifest['snapshot_sha256']={'snapshots.json':digest(path/'snapshots.json')}
        save(path/'manifest.json',manifest)
        if not live and not args.replay:
            print(f'Dry-run: {len(selected)} trials planned. {path}/manifest.json');return path
        cases={c['case_id']:c for c in benchmark['cases']};trials=[]
        if args.replay:
            source=Path(args.replay);original=json.loads((source/'manifest.json').read_text())
            if original['benchmark_sha256']!=manifest['benchmark_sha256']:raise ValueError('Replay benchmark differs from the original run.')
            wanted={key(i) for i in selected}
            for trial in load_trials(source):
                if key(trial) not in wanted:continue
                identity=trial_id(trial)
                trial['scores']=score_safely(cases[trial['case_id']],trial,registry)
                trial['replay_source']=str(source.resolve())+'#'+identity
                raw={k:v for k,v in trial.items() if k!='scores'}
                append_jsonl(path/'trials.jsonl',raw)
                for record in trace_records(source,identity):append_jsonl(path/'traces.jsonl',{**record,'trial_id':identity})
                trials.append(trial)
        else:
            existing={key(t):t for t in load_trials(path)}
            records=list(jsonl_rows(path/'traces.jsonl'))
            journal_groups={}
            for record in records:journal_groups.setdefault(record['trial_id'],[]).append(record)
            for index,item in enumerate(selected,1):
                identity=trial_id(item)
                if key(item) in existing:
                    trial=existing[key(item)]
                    if trial.get('question')!=item['question']:raise ValueError('Saved question differs from the plan.')
                    trial['scores']=score_safely(cases[item['case_id']],trial,registry)
                    trials.append(trial);print(f"SKIP [{index}/{len(selected)}] {item['case_id']} {item['version_id']} {trial['execution_status']}",flush=True)
                    continue
                if identity in journal_groups:
                    trial=recovered_trial(item,journal_groups[identity],cases[item['case_id']],registry,args.timeout)
                    TrialSink(path,item).write({k:v for k,v in trial.items() if k!='scores'})
                    trials.append(trial)
                    print(f"RECOVER [{index}/{len(selected)}] interrupted evidence saved; not rerun",flush=True)
                    continue
                print(f"START [{index}/{len(selected)}] {item['case_id']} {item['version_id']} repeat={item['repeat']}",flush=True)
                save(path/'progress.json',{'planned':len(selected),'saved':len(trials),'active':item})
                def heartbeat(rec,elapsed):
                    active=next((e for e in reversed(rec.events) if e['status']=='running'),None)
                    stage=f"{active['agent']}/{active['name']}" if active else 'waiting'
                    done=[t['wall_elapsed_seconds'] for t in trials if t.get('wall_elapsed_seconds')]
                    eta=(sum(done)/len(done))*(len(selected)-index+1)-elapsed if done else None
                    print(f"PROGRESS [{index}/{len(selected)}] {elapsed:.0f}s stage={stage} calls={len(rec.events)} remaining_eta={max(0,eta):.0f}s" if eta is not None else f"PROGRESS [{index}/{len(selected)}] {elapsed:.0f}s stage={stage} calls={len(rec.events)}",flush=True)
                    save(path/'progress.json',{'planned':len(selected),'saved':len(trials),'active':item,'elapsed_seconds':elapsed,'stage':stage,'eta_seconds':max(0,eta) if eta is not None else None})
                metadata={'runtime_fingerprint':manifest['runtime']['execution_fingerprint'],
                    'runtime_snapshot':'manifest.json#resume_snapshots' if resume else 'snapshots.json',
                    'resume_snapshot_index':len(manifest.get('resume_snapshots',[]))-1 if resume else None}
                sink=TrialSink(path,item,metadata)
                trial=await run_trial(item,cases[item['case_id']],registry,args.timeout,checkpoint=sink,progress=heartbeat)
                sink.write(trial)  # Also supports injected/test runners that do not checkpoint.
                trial.update(metadata);trials.append(trial)
                refresh(path,trials,len(selected))
                print(f"DONE [{index}/{len(selected)}] {trial['execution_status']} output={(trial.get('output') or {}).get('status')} {trial['wall_elapsed_seconds']:.1f}s saved=trials.jsonl#{identity}",flush=True)
                if not getattr(args,'keep_going',False) and (trial['execution_status'] in ('exception','timeout') or (trial.get('output') or {}).get('status')=='error'):
                    print('STOP: execution failed; evidence saved. Remaining trials were not started. Resume after fixing the cause.',flush=True)
                    break
        refresh(path,trials,len(selected))
        print(f'Saved {len(trials)} evaluated trials to {path}',flush=True)
        return path


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--live',action='store_true');mode.add_argument('--replay',type=Path);mode.add_argument('--resume',type=Path)
    parser.add_argument('--keep-going',action='store_true',help='Continue the batch after execution errors/timeouts.')
    parser.add_argument('--extend',action='store_true',help='Append selected trials to a resumed live run.')
    parser.add_argument('--benchmark',type=Path,default=DEFAULT_BENCHMARK)
    parser.add_argument('--case',action='append');parser.add_argument('--versions',nargs='+')
    parser.add_argument('--repeats',type=int,default=1);parser.add_argument('--limit',type=int)
    parser.add_argument('--timeout',type=float,default=600);parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if args.extend and not args.resume:parser.error('--extend requires --resume.')
    if args.resume and args.output:parser.error('--resume uses its existing directory, not --output.')
    if args.timeout<=0 or args.limit is not None and args.limit<1:parser.error('Timeout and limit must be positive.')
    asyncio.run(execute(args))


if __name__=='__main__':main()
