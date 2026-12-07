"""Validate label boundaries and baseline integrity without invoking any model."""
import json
import unittest
from datetime import date
from evaluation.benchmark_creation.build_benchmark import build, SOURCE


class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.benchmark = build()

    def test_coverage_and_blocked_metric(self):
        cases = self.benchmark['cases']
        self.assertEqual(len({c['scenario_id'] for c in cases}), 26)
        self.assertEqual(len(cases), 34)
        blocked = [c for c in cases if c['blocked_reasons']]
        self.assertEqual([c['expected_task']['metric'] for c in blocked], ['mean_shipping_hours'])

    def test_hidden_events_and_empty_targets(self):
        records = {r['event_id'] for r in json.loads((SOURCE/'records.json').read_text())['public_business_events']}
        hidden = []
        for c in self.benchmark['cases']:
            labels = c['expected_localization']
            self.assertTrue(set(labels['event_ids']) <= records)
            if any(t['public_event_id'] is None for t in labels['targets']):
                hidden.append(c)
                self.assertTrue(labels['allow_no_external_cause'])
                self.assertFalse(c['scoring']['event_recall'])
            self.assertIsNone(labels['statistical_anomaly_label'])
            self.assertFalse(c['scoring']['localization_enabled'])
            self.assertIsNone(c['scoring']['end_to_end_pass'])
        self.assertEqual(len(hidden), 2)

    def test_three_natural_variants_keep_answers_private(self):
        for case in self.benchmark['cases']:
            versions = case['question_versions']
            self.assertEqual([v['version_id'] for v in versions], ['v1', 'v2', 'v3'])
            questions = [v['input']['question'] for v in versions]
            self.assertEqual(len(set(questions)), 3)
            self.assertEqual(case['input'], versions[0]['input'])
            for question in questions:
                for forbidden in ('event_', 'case_', 'baseline', 'threshold', 'four historical', 'Chrome', 'Safari', 'Firefox'):
                    self.assertNotIn(forbidden, question)
            self.assertEqual(case['expected_task']['baseline_policy'], 'default_not_user_specified')

    def test_english_language_and_router_defaults(self):
        for case in self.benchmark['cases']:
            for variant in case['question_versions']:
                question = variant['input']['question']
                self.assertFalse(any('\u4e00' <= char <= '\u9fff' for char in question))
            route = case['expected_router']
            self.assertFalse(route['report_requested'])
            self.assertIsNone(route['baseline_start'])
            self.assertIsNone(route['baseline_end'])
            self.assertTrue(case['expected_task']['report_required'])
            self.assertEqual(route['evaluation_enabled'], not bool(case['blocked_reasons']))
            self.assertFalse(case['scoring']['event_precision'])
            self.assertFalse(case['scoring']['event_recall'])

    def test_baselines_and_input_separation(self):
        for c in self.benchmark['cases']:
            self.assertEqual(set(c['input']), {'question'})
            self.assertNotIn('event_', c['input']['question'])
            task = c['expected_task']
            start, end = (date.fromisoformat(task[k]) for k in ('start', 'end'))
            periods = [(date.fromisoformat(p['start']), date.fromisoformat(p['end']))
                       for p in task['baseline_windows']]
            self.assertEqual(len(periods), 4)
            for a, b in periods:
                self.assertEqual(b-a, end-start)
                self.assertEqual(a.weekday(), start.weekday())
                self.assertLessEqual(b, start)
            ordered = sorted(periods)
            self.assertTrue(all(x[1] <= y[0] for x, y in zip(ordered, ordered[1:])))


if __name__ == '__main__':
    unittest.main()
