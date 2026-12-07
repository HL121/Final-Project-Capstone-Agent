"""Compact storage safety and compatibility, with no model calls."""
import json
import tempfile
import unittest
from pathlib import Path
from .common import save
from .storage import (append_jsonl,jsonl_rows,load_trials,Journal,TrialSink,trace_records,
                      migrate_legacy,trial_id)


class CompactStorageTests(unittest.TestCase):
    def test_many_trials_use_one_result_file_and_one_trace_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)
            for i in range(99):
                item={'case_id':str(i),'version_id':'v1','repeat':1}
                sink=TrialSink(path,item)
                sink.journal.append('trial_start',item=item)
                sink.journal.append('span_end',event={'call_id':'call_000001','status':'ok'})
                trial={**item,'trial_id':trial_id(item),'output':{'answer':i}}
                sink.write(trial);sink.write({**trial,'scores':{'new':True}})
            self.assertEqual(len(load_trials(path)),99)
            self.assertEqual({p.name for p in path.iterdir()},{'trials.jsonl','traces.jsonl'})
            self.assertEqual(len(trace_records(path,'4__v1__r1')),2)

    def test_torn_tail_is_removed_before_append(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'rows.jsonl'
            append_jsonl(path,{'a':1})
            with path.open('ab') as stream:stream.write(b'{"unfinished": "\xe4')
            self.assertEqual(list(jsonl_rows(path)),[{'a':1}])
            append_jsonl(path,{'a':2})
            self.assertEqual(list(jsonl_rows(path)),[{'a':1},{'a':2}])

    def test_complete_last_line_without_newline_is_retained(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'rows.jsonl';path.write_text('{"a":1}')
            append_jsonl(path,{'a':2})
            self.assertEqual(list(jsonl_rows(path)),[{'a':1},{'a':2}])

    def test_middle_corruption_is_not_silently_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'rows.jsonl';path.write_text('{bad}\n{"a":2}\n')
            with self.assertRaises(ValueError):list(jsonl_rows(path))

    def test_legacy_migration_is_lossless_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);item={'case_id':'case','version_id':'v1','repeat':1}
            original={**item,'trial_id':trial_id(item),'output':{'evidence':'unchanged'}}
            save(path/'trial_0001.json',original)
            journal=Journal(path/'trial_0001.trace.jsonl')
            journal.append('trial_start',item=item)
            journal.append('span_end',event={'call_id':'call_1','status':'ok'})
            migrate_legacy(path)
            before=(path/'trials.jsonl').read_bytes(),(path/'traces.jsonl').read_bytes()
            migrate_legacy(path)
            self.assertEqual(before,((path/'trials.jsonl').read_bytes(),(path/'traces.jsonl').read_bytes()))
            self.assertEqual(load_trials(path),[original])
            self.assertTrue((path/'trial_0001.json').exists())
            self.assertEqual(len(trace_records(path,trial_id(item))),2)


if __name__=='__main__':unittest.main()


class LegacyReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_replay_tags_legacy_journal_with_trial_identity(self):
        from argparse import Namespace
        from .runner import execute,DEFAULT_BENCHMARK,digest
        from .test_harness import CASE,golden_trial
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'legacy';source.mkdir()
            trial=golden_trial();trial['trial_id']=trial_id({k:trial[k] for k in ('case_id','version_id','repeat')})
            save(source/'manifest.json',{'benchmark_sha256':digest(DEFAULT_BENCHMARK)})
            save(source/'trial_0001.json',trial)
            item={k:trial[k] for k in ('case_id','version_id','repeat','question') if k in trial}
            journal=Journal(source/'trial_0001.trace.jsonl')
            journal.append('trial_start',item=item)
            journal.append('span_end',event={'call_id':'call_1','status':'ok'})
            args=Namespace(benchmark=DEFAULT_BENCHMARK,output=root/'compact',case=[CASE['case_id']],
                versions=['v1'],repeats=1,limit=None,timeout=600,live=False,replay=source)
            await execute(args)
            self.assertEqual(len(trace_records(root/'compact',trial['trial_id'])),2)
            self.assertEqual(len(load_trials(root/'compact')),1)
            self.assertFalse(list((root/'compact').glob('trial_*.json')))
