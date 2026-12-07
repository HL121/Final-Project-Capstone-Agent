"""Check audited release integrity and prevent regression to injection-as-history labels."""
import json
import unittest
from evaluation.benchmark_creation.build_benchmark import OUT
from evaluation.benchmark_creation.enrich_benchmark import digest
from evaluation.benchmark_creation.audit_benchmark import close


class AuditedBenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.benchmark=json.loads((OUT/'benchmark.json').read_text())
        cls.cases={c['case_id']:c for c in cls.benchmark['cases']}

    def test_report_binds_actual_artifacts(self):
        # The receipt is optional in the released benchmark (the runner reports it as missing);
        # regenerating it would rewrite benchmark.json, so only check it when present.
        if not (OUT/'audit_results.json').exists():
            self.skipTest('audit_results.json receipt not shipped with data/benchmark')
        report=json.loads((OUT/'audit_results.json').read_text())
        self.assertEqual(report['failure_count'],0)
        self.assertGreater(report['checks'],7000)
        self.assertEqual(report['reviewed_benchmark_sha256'],digest(OUT/'benchmark.json'))
        self.assertEqual(report['reviewed_evidence_sha256'],digest(OUT/'reference_evidence.json'))

    def test_four_multi_event_shared_metric_cases(self):
        multi=[c for c in self.cases.values() if 'multi_cause_same_metric' in c['tags']]
        self.assertEqual(len(multi),4)
        for case in multi:
            self.assertEqual(case['expected_task']['metric'],'net_gmv')
            self.assertEqual(len(case['question_versions']),3)
            recovery=case['scoring']['synthetic_event_recovery']
            self.assertTrue(recovery['enabled'])
            self.assertEqual(recovery['recall_denominator'],2)
            self.assertTrue(set(recovery['positive_event_ids']).isdisjoint(recovery['known_negative_event_ids']))
            self.assertTrue(all(abs(e['ordered_injection_delta'])>0 for e in case['expected_localization']['injected_metric_effects']))

    def test_collateral_metric_effect_is_not_omitted(self):
        case=self.cases['case_005__return_rate']
        self.assertEqual(len(case['expected_localization']['event_ids']),2)
        self.assertFalse(case['expected_localization']['authored_targets_are_required_main_drivers'])

    def test_offsets_are_not_labelled_main_decline(self):
        case=self.cases['case_004__gross_gmv']
        ref=case['numeric_reference']
        self.assertLess(ref['absolute_change'],0)
        self.assertGreater(ref['authored_scope_contributions'][0]['contribution'],0)
        self.assertTrue(any('offsets' in w['issue'] for w in case['expected_analysis']['review_warnings']))
        self.assertFalse(case['scoring']['localization_enabled'])

    def test_unknown_events_are_not_silently_false_positives(self):
        for case in self.cases.values():
            if not case['blocked_reasons']:
                profile=case['scoring']['synthetic_event_recovery']
                self.assertEqual(profile['other_event_ids'],'unknown_unscored_not_automatically_false_positive')
                self.assertFalse(case['review']['observational_causal_labels_approved'])

    def test_numerical_comparator_rejects_wrong_units_and_nulls(self):
        self.assertFalse(close(.1,10))
        self.assertFalse(close(None,0))
        self.assertFalse(close(float('nan'),1))
        self.assertTrue(close(1+1e-9,1))

class AuditMutationTests(unittest.TestCase):
    def test_factor_error_is_detected_even_when_conservation_is_preserved(self):
        from copy import deepcopy
        from evaluation.benchmark_creation.audit_benchmark import audit
        benchmark=json.loads((OUT/'benchmark.json').read_text())
        evidence=json.loads((OUT/'reference_evidence.json').read_text())['queries']
        class SavedRows:
            def __init__(self):
                self.rows={json.dumps(q['args'],sort_keys=True):q['rows'] for q in evidence.values()}
            def query(self,args):
                return self.rows[json.dumps(args,sort_keys=True)]
        altered=deepcopy(benchmark)
        case=next(c for c in altered['cases'] if c['case_id']=='case_020__conversion_rate')
        factors=case['numeric_reference']['factor_decomposition']['items']
        factors[0]['contribution']+=.01
        factors[1]['contribution']-=.01
        result=audit(altered,evidence,SavedRows())
        self.assertGreater(result['failure_count'],0)
        self.assertTrue(any('case_020__conversion_rate:factor:' in f for f in result['failures']))
        self.assertFalse(any('case_020__conversion_rate:factor_conservation' in f for f in result['failures']))


if __name__=='__main__':
    unittest.main()
