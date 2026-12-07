"""Independent analytic fixtures and invariants for provisional reference artifacts."""
import json
import math
import unittest
from pathlib import Path
from evaluation.benchmark_creation.enrich_benchmark import factor_contributions, ratio_contributions, slice_reference


class ReferenceMathTests(unittest.TestCase):
    def test_ratio_constant_denominator(self):
        parts = ratio_contributions(30, 100, 20, 100)
        self.assertAlmostEqual(parts[0], .1)
        self.assertAlmostEqual(parts[1], 0)

    def test_product_one_factor_moves(self):
        factors = [{'transformed_values': [20, 10, 10, 10, 10]},
                   {'transformed_values': [5, 5, 5, 5, 5]}]
        result = factor_contributions('product', [100, 50, 50, 50, 50], factors)
        self.assertAlmostEqual(result[0], 50)
        self.assertAlmostEqual(result[1], 0)

    def test_rate_mix_and_missing_slice(self):
        # Initially half A at 20%, half B at 60%; finally all A at 30%.
        maps = [{'A': .3}, *[{'A': .2, 'B': .6} for _ in range(4)]]
        weights = [{'A': 100}, *[{'A': 50, 'B': 50} for _ in range(4)]]
        items = slice_reference(maps, weights)
        self.assertAlmostEqual(sum(i['contribution'] for i in items), -.1)
        b = next(i for i in items if i['slice'] == 'B')
        self.assertEqual(b['rate_effect'], 0)
        self.assertAlmostEqual(b['mix_effect'], -.3)

    def test_additive_appearing_slice(self):
        items = slice_reference([{'A': 15, 'B': 5}, *[{'A': 10} for _ in range(4)]])
        self.assertEqual(sum(i['contribution'] for i in items), 10)

    def test_invalid_ratio_denominator(self):
        with self.assertRaises(ValueError):
            ratio_contributions(1, 0, 1, 10)


class GeneratedReferenceTests(unittest.TestCase):
    def test_all_supported_cases_have_reconciling_references(self):
        path = Path(__file__).resolve().parents[1]/'data/benchmark/benchmark.json'
        benchmark = json.loads(path.read_text())
        self.assertIn('reference_generation', benchmark)
        self.assertTrue(benchmark['reference_generation']['parquet_sha256'])
        count = 0
        for case in benchmark['cases']:
            self.assertIn(case['expected_analysis']['review_status'], ('pending_review', 'numeric_and_simulator_labels_audited'))
            if case['blocked_reasons']:
                self.assertNotIn('numeric_reference', case)
                continue
            count += 1
            ref = case['numeric_reference']
            self.assertEqual(len(ref['baseline_values']), 4)
            self.assertAlmostEqual(ref['current_value']-ref['baseline_value'], ref['absolute_change'])
            delta = ref['absolute_change']
            self.assertTrue(case['scoring']['provisional_numeric_profile']['enabled'])
            self.assertEqual(case['expected_analysis']['illustrative_path'][1]['absolute_change'], delta)
            tol = 1e-8 + abs(delta)*1e-6
            for partition in ref['slice_partitions']:
                self.assertLessEqual(abs(partition['residual']), tol, (case['case_id'], partition['dimension']))
            factor = ref['factor_decomposition']
            if factor:
                self.assertLessEqual(abs(factor['residual']), tol, case['case_id'])
        self.assertEqual(count, 33)


if __name__ == '__main__':
    unittest.main()
