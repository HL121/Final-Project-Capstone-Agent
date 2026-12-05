"""Registry semantics, bounded session matching and controlled two-dimension SQL."""

import json
from pathlib import Path
from unittest import TestCase

import duckdb

from MCP.metrics.session_links import SESSION_LINK_SQL

ROOT = Path(__file__).resolve().parents[1]


class SessionLinkTests(TestCase):
    def test_bounds_direction_collisions_and_ties(self):
        c = duckdb.connect()
        c.execute("CREATE TABLE events(session_id VARCHAR,user_id INTEGER,browser VARCHAR,traffic_source VARCHAR,created_at TIMESTAMP,event_type VARCHAR)")
        c.execute("CREATE TABLE order_items(id INTEGER,user_id INTEGER,created_at TIMESTAMP)")
        c.execute("INSERT INTO order_items VALUES (1,1,'2026-01-01 00:03:00'),(2,2,'2026-01-01 00:03:00'),(3,3,'2026-01-01 00:03:00')")
        # s_a wins a deterministic tie over s_b, despite its browser sort order.
        c.execute("""INSERT INTO events VALUES
          ('s_b',1,'Chrome','Email','2026-01-01 00:02:00','purchase'),
          ('s_a',1,'Safari','Search','2026-01-01 00:02:00','purchase'),
          ('too_old',2,'Chrome','Email','2025-01-01 00:00:00','purchase'),
          ('too_late',2,'Chrome','Email','2026-01-01 00:04:00','purchase'),
          ('boundary',3,'Chrome','Email','2026-01-01 00:00:00','purchase')""")
        rows = c.execute(SESSION_LINK_SQL).fetchall()
        self.assertEqual({(r[0], r[1]) for r in rows}, {(1, 's_a'), (3, 'boundary')})
        self.assertTrue(all(0 <= r[4] <= 180 for r in rows))
        c.close()


class RegistryQueryTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from MCP.metrics import db
        from MCP.metrics.query_metric import query_metric
        cls.db = db
        cls.previous = (db._database, db.DATA_DIR, db.ANALYSIS_ONLY)
        db._database = None
        db.DATA_DIR = ROOT / 'data/business-records/generated'
        db.ANALYSIS_ONLY = True
        cls.query = staticmethod(query_metric)
        cls.registry = json.loads((ROOT / 'data/metric_registry.json').read_text())

    @classmethod
    def tearDownClass(cls):
        if cls.db._database:
            cls.db._database.close()
        cls.db._database, cls.db.DATA_DIR, cls.db.ANALYSIS_ONLY = cls.previous

    def query(self, *args, **kwargs):  # assigned as a staticmethod above
        raise NotImplementedError

    def payload(self, metric, dimension=None, filters=None, start='2026-10-12', end='2026-10-19'):
        result = self.query(metric, start, end, dimension=dimension, filters=filters)
        self.assertNotIn('error', result, result)
        return result

    def scalar(self, metric, **kwargs):
        return self.payload(metric, **kwargs)['rows'][0]['value']

    def test_all_registered_metrics_execute_and_have_complete_metadata(self):
        for m in self.registry['metrics']:
            with self.subTest(metric=m['name']):
                self.payload(m['name'])
                for key in ['entity_grain','time_column','unit','aggregation','empty_value_policy',
                            'zero_denominator_policy','observation_policy','numerator_metric','denominator_metric']:
                    self.assertIn(key,m)
        by = {m['name']:m for m in self.registry['metrics']}
        self.assertEqual(by['buyers']['aggregation']['over_time'],'recompute_distinct')
        self.assertEqual(by['conversion_rate']['denominator_metric'],'sessions')

    def test_strict_identities_across_day_week_and_long_windows(self):
        for start,end in [('2026-10-12','2026-10-13'),('2026-10-12','2026-10-19'),('2026-08-01','2026-10-01')]:
            v={m:self.scalar(m,start=start,end=end) for m in ['paid_gmv','orders','aov','gross_gmv','gross_items',
               'value_per_item','cancelled_gmv','net_gmv','returned_gmv','gross_margin','paid_cost']}
            self.assertAlmostEqual(v['paid_gmv'],v['orders']*v['aov'],places=6)
            self.assertAlmostEqual(v['gross_gmv'],v['gross_items']*v['value_per_item'],places=6)
            self.assertAlmostEqual(v['paid_gmv'],v['gross_gmv']-v['cancelled_gmv'],places=6)
            self.assertAlmostEqual(v['net_gmv'],v['paid_gmv']-v['returned_gmv'],places=6)
            self.assertAlmostEqual(v['gross_margin'],v['paid_gmv']-v['paid_cost'],places=6)

    def test_real_links_are_bounded_unique_and_unknowns_preserve_totals(self):
        c=self.db.get_connection()
        counts=c.execute("SELECT COUNT(*),COUNT(DISTINCT order_item_id),COUNT(DISTINCT session_id),MIN(match_gap_seconds),MAX(match_gap_seconds) FROM order_item_sessions").fetchone()
        self.assertEqual(counts[0],counts[1]);self.assertEqual(counts[0],counts[2])
        self.assertGreaterEqual(counts[3],0);self.assertLessEqual(counts[4],180)
        rows=self.payload('paid_gmv','browser')['rows']
        self.assertAlmostEqual(sum(r['value'] for r in rows),self.scalar('paid_gmv'),places=6)

    def test_cross_filters_preserve_scope_and_deduplicate_joins(self):
        p=self.payload('paid_gmv','browser',{'session_channel':['Email']})
        self.assertEqual(p['sql'].count('JOIN order_item_sessions'),1)
        expected=self.scalar('paid_gmv',filters={'session_channel':['Email']})
        self.assertAlmostEqual(sum(r['value'] for r in p['rows']),expected,places=6)
        p=self.payload('gross_gmv','brand',{'category':['Jeans']})
        self.assertEqual(p['sql'].count('JOIN products p '),1)
        self.assertAlmostEqual(sum(r['value'] for r in p['rows']),self.scalar('gross_gmv',filters={'category':['Jeans']}),places=6)

    def test_parameterized_values_nulls_and_depth_limit(self):
        malicious="Safari' OR 1=1 --"
        p=self.payload('sessions','session_channel',{'browser':[malicious]})
        self.assertEqual(p['rows'],[])
        self.assertNotIn(malicious,p['sql']);self.assertIn(malicious,p['sql_params'])
        p=self.payload('paid_gmv',filters={'browser':[None]})
        self.assertIn('IS NULL',p['sql'])
        self.assertIn('error',self.query('sessions','2026-10-12','2026-10-19','visitor_type',
                                        filters={'browser':['Safari'],'session_channel':['Email']}))
        self.assertIn('error',self.query('sessions','2026-10-12','2026-10-19',filters={'browser':[]}))

    def test_empty_amount_is_zero_but_empty_ratio_is_undefined(self):
        self.assertEqual(self.scalar('paid_gmv',start='1900-01-01',end='1900-01-02'),0)
        self.assertIsNone(self.scalar('aov',start='1900-01-01',end='1900-01-02'))
