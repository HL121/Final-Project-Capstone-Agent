"""Offline regression checks; never calls Vertex AI."""
import asyncio
import copy
import json
import tempfile
import unittest
from pathlib import Path

from .common import PASS, FAIL, NA, UNCOVERED
from .runner import ROOT, run_trial, select, load_suite
from .scorers import score, numeric_scores, event_scores, planner_scores, query_scores, report_numeric_scores
from .scheduling import scheduling_scores
from .summary import summarize
from .tracing import Recorder

BENCHMARK=json.loads((ROOT/'data/benchmark/benchmark.json').read_text())
REGISTRY=json.loads((ROOT/'data/metric_registry.json').read_text())
CASE=next(c for c in BENCHMARK['cases'] if c['case_id']=='case_014__net_gmv')


def golden_trial():
    ref=CASE['numeric_reference']
    anomaly={k:ref[k] for k in ('current_value','baseline_value','absolute_change','change_pct','baseline_sd','score')}
    anomaly['state']=ref['anomaly_state']
    anomaly['query_id']='q_total'
    path=[]
    factor=ref['factor_decomposition']
    path.append({'kind':'decompose','metric':'net_gmv','decomposition_id':'primary',
        'step_id':'decomp_0','absolute_change':ref['absolute_change'],'residual':factor['residual'],'query_ids':['q_factor'],
        'items':[{'name':i['metric'],'contribution':i['contribution'],'current_value':i['values'][0],
                  'baseline_value':sum(i['values'][1:])/4,'transform':i['transform']} for i in factor['items']]})
    for index,p in enumerate(ref['slice_partitions'],1):
        path.append({**copy.deepcopy(p),'kind':'drilldown','step_id':f'step_{index}', 'query_ids':['q_slice']})
    causes=[]
    for target in CASE['expected_localization']['targets']:
        d,values=next(iter(target['scope'].items()))
        step=next(p for p in path if p.get('dimension')==d)
        item=next(i for i in step['items'] if i['slice']==values[0])
        rec=next(e for e in CASE['reference_context_private']['public_event_records'] if e['event_id']==target['public_event_id'])
        causes.append({**item,'name':str(item['slice']),'dimension':d,'metric':'net_gmv','filters':{},
                       'step_id':step['step_id'],'related_events':[rec]})
    return {'trial_id':'test','case_id':CASE['case_id'],'version_id':'v1','repeat':1,
        'execution_status':'completed','elapsed_seconds':2.,
        'output':{'intent':'attribution','status':'ok','attribution_task':CASE['expected_task'],
            'attribution':{'status':'ok','metric':'net_gmv','anomaly':anomaly,
                'baseline_period':{'windows':CASE['expected_task']['baseline_windows']},'path':path,'root_causes':causes},
            'report':{'sections':[]}},'trace':{'events':[],'coverage':{}}}


def traced_trial():
    trial=golden_trial();rec=Recorder();rec.coverage=dict.fromkeys(rec.coverage,True)
    with rec.span('request','planner'):
        with rec.span('agent','router',stage='router') as event:event['output']=CASE['expected_router']
        with rec.span('agent','attribution',stage='attribution'):
            with rec.span('tool','get_metric',{'metric':'net_gmv'}):pass
            with rec.span('action','check_anomaly'):
                for period in [{'start':CASE['expected_task']['start'],'end':CASE['expected_task']['end']},*CASE['expected_task']['baseline_windows']]:
                    with rec.span('tool','query_metric',{'metric':'net_gmv',**period}):pass
            for step in trial['output']['attribution']['path']:
                with rec.span('action',step['kind'],{'metric':'net_gmv'}) as event:
                    event['output']=step
                    if step['kind']=='drilldown':
                        for period in [{'start':CASE['expected_task']['start'],'end':CASE['expected_task']['end']},*CASE['expected_task']['baseline_windows']]:
                            with rec.span('tool','query_metric',{'metric':'net_gmv','dimension':step['dimension'],**period}):pass
            for cause in trial['output']['attribution']['root_causes']:
                from datetime import date,timedelta
                with rec.span('action','events') as event:
                    event['output']={'step_id':cause['step_id'],'value':cause['name']}
                    with rec.span('tool','search_events',{'start':str(date.fromisoformat(CASE['expected_task']['start'])-timedelta(days=7)),
                        'end':CASE['expected_task']['end']}):pass
        with rec.span('agent','report',stage='report'):
            with rec.span('sdk_run','critic',stage='critic'):pass
    trial['trace']={'coverage':rec.coverage,'events':rec.events}
    return trial


class ScorerTests(unittest.TestCase):
    def test_exact_numeric_reference_and_compensating_wrong_factors(self):
        trial=golden_trial()
        self.assertTrue(all(c['status']==PASS for c in numeric_scores(CASE,trial)))
        factors=trial['output']['attribution']['path'][0]['items']
        factors[0]['contribution']+=100;factors[1]['contribution']-=100
        self.assertTrue(any(c['status']==FAIL for c in numeric_scores(CASE,trial)))

    def test_wrong_units_and_uncovered_path(self):
        trial=golden_trial();trial['output']['attribution']['anomaly']['absolute_change']*=100
        self.assertEqual(next(c for c in numeric_scores(CASE,trial) if c['name']=='numeric.absolute_change')['status'],FAIL)
        trial=golden_trial();trial['output']['attribution']['path'][-1]['depth']=2
        self.assertEqual(numeric_scores(CASE,trial)[-1]['status'],UNCOVERED)

    def test_events_use_selected_ids_and_keep_unknowns(self):
        trial=golden_trial();scores=event_scores(CASE,trial)
        self.assertEqual(scores[0]['value'],1)
        trial['output']['attribution']['root_causes'].pop()
        self.assertEqual(event_scores(CASE,trial)[0]['value'],.5)
        trial['output']['attribution']['root_causes'][0]['related_events'].append({'event_id':'unknown'})
        item=event_scores(CASE,trial)[1]
        self.assertEqual(item['value'],1);self.assertEqual(item['unknown'],1)
        trial['output']['attribution']['root_causes'][0]['related_events'].append(
            {'event_id':CASE['scoring']['synthetic_event_recovery']['known_negative_event_ids'][0]})
        self.assertEqual(event_scores(CASE,trial)[1]['status'],FAIL)

    def test_failed_trial_keeps_recall_denominator(self):
        trial=golden_trial();trial['execution_status']='timeout';trial['output']=None
        trial['scores']={'checks':event_scores(CASE,trial)}
        summary=summarize([trial])
        self.assertEqual(summary['events']['micro_synthetic_recall'],0)
        self.assertEqual(summary['events']['recall_denominator'],2)
        self.assertEqual(summary['latency_seconds']['timeouts'],1)
        self.assertIsNone(summary['calls_mean']['tool_calls'])

    def test_missing_route_trace_does_not_invent_explicit_preferences(self):
        scores=planner_scores(CASE,golden_trial())
        self.assertEqual(next(c for c in scores if c['name']=='planner.report_requested')['status'],UNCOVERED)

    def test_unordered_query_is_multiset_and_respects_nulls(self):
        case={'expected_query':{'columns':['a'],'rows':[[1],[1],[None]],'ordered':False}}
        trial={'output':{'query':{'columns':['a'],'rows':[[None],[1],[1]]}}}
        self.assertEqual(query_scores(case,trial)[0]['status'],PASS)
        trial['output']['query']['rows']=[[None],[1],[2]]
        self.assertEqual(query_scores(case,trial)[0]['status'],FAIL)

    def test_report_numbers_require_correct_source(self):
        trial=golden_trial();trial['output']['report']={'numbers':[{'value':CASE['numeric_reference']['current_value'],'query_id':'q_total'}]}
        self.assertEqual(report_numeric_scores(CASE,trial)[0]['status'],PASS)
        trial['output']['report']['numbers'][0]['query_id']='invented'
        self.assertEqual(report_numeric_scores(CASE,trial)[0]['status'],FAIL)

    def test_no_trace_never_passes_scheduling(self):
        self.assertEqual(scheduling_scores(CASE,golden_trial(),REGISTRY)[0]['status'],UNCOVERED)

    def test_permissions_dates_and_missing_baselines_are_detected(self):
        trial=golden_trial();trial['trace']['coverage']={'mcp_tools':True,'agent_stages':True,'semantic_actions':True}
        trial['trace']['events']=[{'call_id':'1','parent_call_id':None,'kind':'tool','agent':'report','name':'query_metric',
            'arguments':{'metric':'net_gmv','start':'2025-01-01','end':'2025-01-02'},'status':'ok','started':0,'finished':1}]
        checks={c['name']:c for c in scheduling_scores(CASE,trial,REGISTRY)}
        self.assertEqual(checks['schedule.tool_permissions']['status'],FAIL)
        self.assertEqual(checks['schedule.baseline_queries']['status'],FAIL)
        trial['trace']['events'][0]['agent']='attribution'
        checks={c['name']:c for c in scheduling_scores(CASE,trial,REGISTRY)}
        self.assertEqual(checks['schedule.parameters']['status'],FAIL)

    def test_valid_equivalent_schedule_and_dependency_failure(self):
        trial=traced_trial()
        checks=scheduling_scores(CASE,trial,REGISTRY)
        self.assertTrue(all(c['status']==PASS for c in checks),checks)
        search=next(e for e in trial['trace']['events'] if e['kind']=='action' and e['name']=='events')
        search['started']=0
        failed={c['name']:c for c in scheduling_scores(CASE,trial,REGISTRY)}
        self.assertEqual(failed['schedule.slice_before_event_evidence']['status'],FAIL)

    def test_unchecked_numerical_driver_needs_slice_but_no_event_search(self):
        trial=traced_trial()
        # Event searches stay traced, but a numerical-only driver does not depend on them.
        for event in trial['trace']['events']:
            if event['kind']=='action' and event['name']=='events':event['started']=0
        causes=trial['output']['attribution']['root_causes']
        for item in causes:item.update(event_check_status='not_checked',related_events=[])
        cause=causes[0]
        ok={c['name']:c for c in scheduling_scores(CASE,trial,REGISTRY)}['schedule.slice_before_event_evidence']
        self.assertEqual(ok['status'],PASS)
        self.assertEqual(ok['unchecked_numerical_step_ids'],[c['step_id'] for c in causes])
        cause['related_events']=[{'event_id':'invented'}]
        failed={c['name']:c for c in scheduling_scores(CASE,trial,REGISTRY)}
        self.assertEqual(failed['schedule.slice_before_event_evidence']['status'],FAIL)

    def test_inconsistent_filter_across_baselines(self):
        trial=traced_trial()
        tool=next(e for e in trial['trace']['events'] if e['kind']=='tool' and e['name']=='query_metric' and e['arguments'].get('dimension')=='browser')
        tool['arguments']['filters']={'category':['Jeans']}
        failed={c['name']:c for c in scheduling_scores(CASE,trial,REGISTRY)}
        self.assertEqual(failed['schedule.scope_consistency']['status'],FAIL)

    def test_live_timeout_with_full_instrumentation_is_scored(self):
        trial=traced_trial();trial['output']=None;trial['execution_status']='timeout'
        scores=score(CASE,trial,REGISTRY)
        self.assertEqual(next(c for c in scores['checks'] if c['name']=='events.synthetic_recall')['value'],0)
        self.assertEqual(scores['deterministic_status'],FAIL)

    def test_default_selection_is_99_variants_and_repeat_is_separate(self):
        self.assertEqual(len(select(BENCHMARK)),99)
        self.assertEqual(len(select(BENCHMARK,[CASE['case_id']],['v1'],repeats=3)),3)
        self.assertRaises(ValueError,select,BENCHMARK,['unknown'])

    def test_audited_suite_loads(self):
        self.assertEqual(load_suite(ROOT/'data/benchmark/benchmark.json')['case_count'],34)


class RecorderTests(unittest.IsolatedAsyncioTestCase):
    async def test_nested_parentage_and_cancellation(self):
        rec=Recorder()
        async def cancel():
            with rec.span('model','request'):
                await asyncio.sleep(1)
        with rec.span('request','root'):
            with self.assertRaises(asyncio.TimeoutError):await asyncio.wait_for(cancel(),.01)
        self.assertEqual(rec.events[1]['parent_call_id'],rec.events[0]['call_id'])
        self.assertEqual(rec.events[1]['status'],'cancelled')
        self.assertIn('finished',rec.events[1])

    async def test_offline_replay_writes_summary_and_preserves_trial(self):
        from argparse import Namespace
        from .runner import execute, digest, DEFAULT_BENCHMARK
        from .common import save
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source';source.mkdir()
            save(source/'manifest.json',{'benchmark_sha256':digest(DEFAULT_BENCHMARK)})
            trial=traced_trial();trial['scores']=score(CASE,trial,REGISTRY)
            save(source/'trial_0001.json',trial)
            args=Namespace(benchmark=DEFAULT_BENCHMARK,output=root/'rescored',case=[CASE['case_id']],
                versions=['v1'],repeats=1,limit=None,timeout=600,live=False,replay=source)
            await execute(args)
            summary=json.loads((root/'rescored/summary.json').read_text())
            self.assertEqual(summary['trials'],1)
            self.assertEqual(summary['metrics']['schedule.overall']['pass_rate'],1)
            self.assertIsNone(summary['end_to_end_pass_rate'])
            from .storage import load_trials
            self.assertEqual(load_trials(root/'rescored')[0]['elapsed_seconds'],trial['elapsed_seconds'])

    async def test_runner_timeout_preserves_trace_and_zero_recall(self):
        async def handler(question,rec):
            with rec.span('tool','search_events',stage='attribution'):
                await asyncio.sleep(1)
        item={'case_id':CASE['case_id'],'version_id':'v1','repeat':1,'question':'A public question'}
        trial=await run_trial(item,CASE,REGISTRY,.01,handler)
        self.assertEqual(trial['execution_status'],'timeout')
        self.assertEqual(trial['trace']['events'][-1]['status'],'cancelled')
        self.assertEqual(next(c for c in trial['scores']['checks'] if c['name']=='events.synthetic_recall')['value'],0)


class InstrumentationTests(unittest.IsolatedAsyncioTestCase):
    async def test_sdk_boundaries_and_patch_restoration_without_network(self):
        import importlib.util
        if importlib.util.find_spec('agents') is None:self.skipTest('Project SDK is available in .venv only.')
        import os
        os.environ.setdefault('LITELLM_LOCAL_MODEL_COST_MAP','True')
        from unittest.mock import patch
        from types import SimpleNamespace
        from agents import Runner
        from agents.mcp import MCPServerStdio
        from agents.extensions.models.litellm_model import LitellmModel
        from agent.attribution_agent.tools import Investigation
        async def fake_model(*args,**kwargs):return SimpleNamespace(usage=None)
        async def fake_tool(instance,name,arguments,*args,**kwargs):
            return SimpleNamespace(structured_content={'error':'invalid'} if arguments.get('fail') else {'rows':[]},isError=False)
        async def fake_run(starting_agent,*args,**kwargs):
            model=LitellmModel(model='vertex_ai/gemini-3.5-flash')
            await model.get_response()
            server=MCPServerStdio(name='offline',params={'command':'unused'})
            await server.call_tool('get_metric',{})
            await server.call_tool('run_sql',{'fail':True})
            return SimpleNamespace(final_output={})
        original=Runner.run
        with patch.object(Runner,'run',staticmethod(fake_run)),patch.object(LitellmModel,'get_response',fake_model),patch.object(MCPServerStdio,'call_tool',fake_tool):
            rec=Recorder()
            with rec.instrument():
                with rec.span('request','root'):
                    await Runner.run(SimpleNamespace(name='query'),'Question only')
            self.assertEqual(Runner.run,fake_run)
        self.assertEqual(Runner.run,original)
        self.assertEqual(sum(e['kind']=='model' for e in rec.events),1)
        self.assertEqual(sum(e['kind']=='tool' for e in rec.events),2)
        self.assertEqual([e['status'] for e in rec.events if e['kind']=='tool'],['ok','error'])
        self.assertTrue(all(e['agent']=='query' for e in rec.events if e['kind']=='tool'))


if __name__=='__main__':unittest.main()
