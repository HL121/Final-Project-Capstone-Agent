"""Crash safety and resumption tests; all Agent calls are replaced offline."""
import asyncio
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from .common import save
from .runner import execute, DEFAULT_BENCHMARK
from .storage import Journal, recover, run_lock, sanitize, load_trials, TrialSink, trial_id
from .tracing import Recorder
from .test_harness import CASE, golden_trial


class StorageTests(unittest.TestCase):
    def test_journal_recovers_finished_model_before_parent_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'trial.trace.jsonl';journal=Journal(path)
            item={'case_id':'case','version_id':'v1','repeat':1,'question':'Question'}
            journal.append('trial_start',item=item)
            rec=Recorder(journal)
            with rec.span('request','root'):
                with rec.span('model','get_response',{'input':'full prompt'}) as event:
                    event['output']={'text':'completed response'};event['usage']={'input_tokens':10,'output_tokens':5}
                # Recovery while parent is still running simulates loss between stages.
                meta,events=recover(path)
                self.assertEqual(meta['item'],item)
                self.assertEqual(events[0]['status'],'interrupted')
                self.assertEqual(events[1]['output']['text'],'completed response')
            with path.open('a') as stream:stream.write('{"partial_write":')
            self.assertEqual(len(recover(path)[1]),2)

    def test_secrets_are_not_persisted_but_usage_is_preserved(self):
        value=sanitize({'model_settings':{'extra_args':{'api_key':'never-save','vertex_project':'project'}},'input_tokens':123})
        self.assertEqual(value['model_settings']['extra_args']['api_key'],'[REDACTED]')
        self.assertEqual(value['input_tokens'],123)

    def test_real_output_schema_serializes_without_copying_runtime_locks(self):
        try:
            from agents.agent_output import AgentOutputSchema
            from agent.attribution_agent.models import Decision
        except ImportError:self.skipTest('Project SDK only available in .venv.')
        self.assertIsInstance(sanitize(AgentOutputSchema(Decision)),dict)

    def test_two_process_owners_cannot_share_run(self):
        with tempfile.TemporaryDirectory() as directory:
            with run_lock(directory):
                with self.assertRaises(ValueError):
                    with run_lock(directory):pass
            with run_lock(directory):pass


class SDKCaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_sdk_run_serializes_schema_messages_and_usage_offline(self):
        from agents import Agent,Runner,RunConfig
        from agents.models.interface import ModelResponse
        from agents.usage import Usage
        from agents.extensions.models.litellm_model import LitellmModel
        from openai.types.responses import ResponseOutputMessage,ResponseOutputText
        from pydantic import BaseModel
        class Reply(BaseModel):
            answer:str
        async def fake_response(self,system_instructions,input,model_settings,tools,output_schema,handoffs,tracing,**kwargs):
            return ModelResponse(output=[ResponseOutputMessage(id='offline_message',type='message',role='assistant',status='completed',
                content=[ResponseOutputText(type='output_text',text='{"answer":"offline"}',annotations=[])])],
                usage=Usage(requests=1,input_tokens=10,output_tokens=5,total_tokens=15),response_id='offline_response')
        with tempfile.TemporaryDirectory() as directory:
            rec=Recorder(Journal(Path(directory)/'capture.jsonl'))
            agent=Agent(name='router',instructions='Offline capture fixture.',model=LitellmModel(model='vertex_ai/gemini-3.5-flash'),output_type=Reply)
            with patch.object(LitellmModel,'get_response',fake_response):
                with rec.instrument():
                    result=await Runner.run(agent,'Public fixture question',run_config=RunConfig(tracing_disabled=True))
            self.assertEqual(result.final_output.answer,'offline')
            model=next(e for e in rec.events if e['kind']=='model')
            self.assertEqual(model['usage']['input_tokens'],10)
            self.assertIn('system_instructions',model['arguments'])
            self.assertIn('model_settings',model['arguments'])
            sdk=next(e for e in rec.events if e['kind']=='sdk_run')
            self.assertEqual(sdk['output']['final_output']['answer'],'offline')
            self.assertTrue(sdk['output']['new_items'])
            self.assertTrue(sdk['output']['raw_responses'])
            json.dumps(rec.events)


class ResumeTests(unittest.IsolatedAsyncioTestCase):
    async def test_resume_skips_saved_and_interrupted_trials_runs_only_unstarted(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'run'
            args=Namespace(benchmark=DEFAULT_BENCHMARK,output=path,case=[CASE['case_id']],versions=None,
                repeats=1,limit=None,timeout=600,live=True,replay=None,resume=None,extend=False)
            called=[]
            async def fake_run(item,case,registry,timeout,checkpoint=None,progress=None):
                called.append(item['version_id'])
                if item['version_id']=='v2':
                    checkpoint.journal.append('trial_start',item=item)
                    raise RuntimeError('simulated process loss')
                trial=golden_trial();trial.update(item);trial['trial_id']=trial_id(item)
                trial['wall_elapsed_seconds']=trial['elapsed_seconds']
                from .runner import score_safely
                trial['scores']=score_safely(case,trial,registry);checkpoint.write(trial)
                return trial
            with patch('evaluation.runner.run_trial',fake_run):
                with self.assertRaisesRegex(RuntimeError,'process loss'):await execute(args)
                self.assertEqual(called,['v1','v2'])
                resume=Namespace(**{**vars(args),'output':None,'case':None,'live':False,'resume':path})
                await execute(resume)
                self.assertEqual(called,['v1','v2','v3'])
            trials=load_trials(path)
            self.assertEqual(len(trials),3)
            self.assertEqual(trials[1]['execution_status'],'interrupted')
            before=(path/'trials.jsonl').read_bytes()
            with patch('evaluation.runner.run_trial',side_effect=AssertionError('must not rerun')):
                await execute(resume)
            self.assertEqual((path/'trials.jsonl').read_bytes(),before)
            self.assertFalse(list(path.glob('trial_*.json')))
            self.assertEqual(json.loads((path/'progress.json').read_text())['remaining'],0)


if __name__=='__main__':unittest.main()
