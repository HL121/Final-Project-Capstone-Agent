"""Offline checks for attribution math, calendar rules and the evidence contract."""

import math
import json
import os
from pathlib import Path
from types import SimpleNamespace
from datetime import date, timedelta
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from agent.attribution_agent.baseline import select_baselines
from agent.attribution_agent.calculations import compare, log_decompose, decompose_changes, rate_effects
from agent.attribution_agent.models import AttributionTask, CauseSelection, Decision
from agent.attribution_agent.attribution import investigate, run_attribution
from agent.attribution_agent.tools import Investigation
from agent.attribution_agent.timing import INITIAL, LATER, UNVERIFIED, classify_event, daily_series, find_onset


class BaselineTests(TestCase):
    def test_all_short_windows_preserve_weekdays_length_and_disjointness(self):
        for days in [*range(1, 29), 30, 60, 90, 365]:
            task = AttributionTask(metric="sessions", start="2026-10-12",
                                   end=(AttributionTask(metric="sessions", start="2026-10-12", end="2026-10-13").start
                                        + timedelta(days=days)).isoformat())
            _, windows = select_baselines(task)
            self.assertEqual(len(windows), 4)
            for p in windows:
                self.assertEqual(p.days, days)
                self.assertEqual(p.start.weekday(), task.start.weekday())
                self.assertLessEqual(p.end, task.start)
            ordered = sorted(windows, key=lambda p: p.start)
            self.assertTrue(all(a.end <= b.start for a, b in zip(ordered, ordered[1:])))

    def test_long_defaults_and_explicit_baseline_validation(self):
        _, long_windows = select_baselines(AttributionTask(metric="sessions", start="2026-09-01", end="2026-10-01"))
        self.assertEqual(long_windows[0].days, 30)
        self.assertEqual((AttributionTask(metric="sessions", start="2026-09-01", end="2026-10-01").start-long_windows[0].start).days, 35)
        with self.assertRaises(ValueError):
            select_baselines(AttributionTask(metric="sessions", start="2026-10-12", end="2026-10-19",
                                             baseline={"start": "2026-10-11", "end": "2026-10-18"}))
        method, windows = select_baselines(AttributionTask(
            metric="sessions", start="2026-09-01", end="2026-10-01",
            baseline={"start": "2026-08-01", "end": "2026-08-31"}))
        self.assertEqual(method, "explicit_equal_length")
        self.assertEqual(len(windows), 1)


class CalculationTests(TestCase):
    def test_explicit_three_state_anomaly_contract(self):
        self.assertEqual(compare(110,[98,100,102,100])['state'],'ANOMALOUS')
        self.assertEqual(compare(101,[98,100,102,100])['state'],'NORMAL')
        for references in [[],[100],[98,100,102],[100,100,100,100],[98,None,102,100],
                           [98,float('nan'),102,100]]:
            result=compare(110,references)
            self.assertEqual(result['state'],'INCONCLUSIVE')
            self.assertIsNone(result['is_anomaly'])
            self.assertIsNone(result['score'])
            self.assertFalse(result['baseline_reliable'])
            self.assertTrue(result['reliability_reasons'])
            json.dumps(result,allow_nan=False)
        result=compare(110,[98,100,102,100],baseline_reliable=False)
        self.assertEqual(result['state'],'INCONCLUSIVE')
        self.assertEqual(result['absolute_change'],10)
        self.assertIn('unreliable_baseline',result['reliability_reasons'])
    def test_signed_product_zero_negative_and_sign_crossing(self):
        for current, baseline in [([5, 12], [0, 10]), ([0, 12], [5, 10]),
                                  ([-2, 3], [2, 5]), ([-2, -3, 4], [0, 2, -5])]:
            y1, y0 = math.prod(current), math.prod(baseline)
            result = decompose_changes("product", y1, [y0], current, [baseline])
            self.assertAlmostEqual(sum(i["contribution"] for i in result["items"]), y1-y0)
            self.assertAlmostEqual(result["residual"], 0)
            self.assertEqual(result["method"], "straight_line_product_integral")

    def test_sum_and_ratio_with_zero_or_negative_numerators(self):
        result = decompose_changes("sum", -5, [10], [5, -10], [[20, -10]])
        self.assertAlmostEqual(result["residual"], 0)
        self.assertEqual([i["contribution"] for i in result["items"]], [-15, 0])
        for n1, d1, n0, d0 in [(0, 10, 20, 5), (-10, 5, 20, 10), (-10, -5, 20, -10), (10, 5, -10, 5)]:
            result = decompose_changes("ratio", n1/d1, [n0/d0], [n1, d1], [[n0, d0]])
            self.assertAlmostEqual(result["residual"], 0)
            self.assertEqual(result["method"], "straight_line_ratio_integral")
        with self.assertRaises(ValueError):
            decompose_changes("ratio", 1, [1], [1, 0], [[1, 1]])
        with self.assertRaises(ValueError):
            decompose_changes("ratio", -1, [1], [1, -1], [[1, 1]])

    def test_positive_product_retains_log_method(self):
        result = decompose_changes("product", 120, [100], [12, 10], [[10, 10]])
        self.assertEqual(result["method"], "pairwise_logarithmic_mean")
    def test_log_contributions_reconcile_to_mean_of_target_windows(self):
        # Means of factors don't reproduce the mean of their products.
        result = log_decompose(120, [100, 80], [12, 10], [[10, 10], [20, 4]])
        self.assertAlmostEqual(sum(i["contribution"] for i in result["items"]), 30)
        self.assertAlmostEqual(result["residual"], 0)

    def test_approximate_formula_preserves_residual(self):
        result = log_decompose(130, [100], [12, 10], [[10, 10]])
        self.assertGreater(abs(result["residual"]), 1)

    def test_offsetting_factors_at_unchanged_parent(self):
        result = log_decompose(100, [100], [20, 5], [[10, 10]])
        self.assertAlmostEqual(sum(i["contribution"] for i in result["items"]), 0)
        self.assertAlmostEqual(result["items"][0]["contribution"], 100 * math.log(2))
        self.assertIsNone(result["items"][0]["log_share"])
        with self.assertRaises(ValueError):
            log_decompose(100, [100], [0, 5], [[10, 10]])

    def test_rate_and_mix_reconcile_including_new_and_disappearing_groups(self):
        effects = [rate_effects(.1, .2, .6, .4), rate_effects(.5, .4, .4, .6)]
        self.assertAlmostEqual(sum(sum(pair) for pair in effects), (.4*.2+.6*.4)-(.6*.1+.4*.5))
        self.assertEqual(rate_effects(None, .2, 0, .3), (0, .06))
        self.assertEqual(rate_effects(.2, None, .3, 0), (0, -.06))

    def test_zero_history_and_single_reference_do_not_claim_normality(self):
        self.assertIsNone(compare(10, [0, 0, 0, 0])["score"])
        self.assertIsNone(compare(10, [5])["is_anomaly"])
        self.assertIsNone(compare(10, [0, 0, 0, 0])["change_pct"])

    def test_existing_anomaly_score_and_threshold_behavior_are_preserved(self):
        result=compare(110,[98,100,102,100])
        self.assertEqual(result['baseline_value'],100)
        self.assertAlmostEqual(result['score'],6.123724356957945)
        self.assertTrue(result['is_anomaly'])
        self.assertEqual(result['method'],'historical_window_level_zscore')
        self.assertFalse(compare(101,[98,100,102,100])['is_anomaly'])


class InvestigationTests(IsolatedAsyncioTestCase):
    async def test_patrol_inconclusive_is_not_reported_as_normal(self):
        async def decide(_):
            self.fail('Patrol must not invoke model when anomaly assessment is inconclusive.')
        task=self.task.model_copy(update={'trigger':'patrol'})
        result=await investigate(task,self.metric,self.events,decide)
        self.assertEqual(result.anomaly['state'],'INCONCLUSIVE')
        self.assertEqual(result.status,'inconclusive')

    def setUp(self):
        self.task = AttributionTask(metric="sessions", start="2026-10-12", end="2026-10-15")
        self.calls = []

    async def metric(self, name, args):
        self.assertTrue(set(args) <= ({"metric"} if name == "get_metric" else
                                     {"metric", "start", "end", "dimension", "grain", "filters"}))
        self.calls.append((name, args))
        if name == "get_metric":
            return {"name": args["metric"], "analysis_end": "2026-11-26",
                    "aggregation_type": "additive", "decomposition_spec": None,
                    "dimensions": [{"name": "browser"}, {"name": "session_channel"}]}
        current = args["start"] == "2026-10-12"
        if args.get("grain") == "day":
            # Safari runs at its baseline daily level (40) and drops to 20 from 2026-10-12.
            day, end, rows = date.fromisoformat(args["start"]), date.fromisoformat(args["end"]), []
            while day < end:
                rows.append({"date": day.isoformat(), "dimension_value": "Safari",
                             "value": 20 if day >= date(2026, 10, 12) else 40})
                day += timedelta(days=1)
        elif args.get("dimension"):
            rows = [{"dimension_value": "Safari", "value": 60 if current else 120},
                    {"dimension_value": None, "value": 40 if current else 40}]
        else:
            rows = [{"dimension_value": None, "value": 100 if current else 160}]
        return {"query_id": "q_" + str(len(self.calls)), "rows": rows}

    async def events(self, name, args):
        return {"events": [{"event_id": "evt_a", "scope": {"browser": ["Safari"]},
                            "title": "Checkout release", "start_at": "2026-10-12T00:00:00Z"},
                           {"event_id": "evt_b", "scope": {"browser": ["Chrome"]},
                            "title": "Other release", "start_at": "2026-10-12T00:00:00Z"},
                           {"event_id": "evt_c", "scope": {"browser": ["Safari"]},
                            "title": "Later release", "start_at": "2026-10-13T00:00:00Z"}]}

    async def test_later_event_is_excluded_only_as_initial_cause(self):
        inv = Investigation(self.task, self.metric, self.events)
        await inv.check_anomaly()
        await inv.drilldown("sessions", "browser")
        record = await inv.events("sessions", "browser", "Safari")
        self.assertEqual(record["onset"]["onset"], "2026-10-12")
        roles = {e["event_id"]: e["role"] for e in record["events"]}
        self.assertEqual(roles, {"evt_a": INITIAL, "evt_b": "excluded_scope_conflict", "evt_c": LATER})
        ruled = {r["event_id"]: r for r in inv.result.ruled_out}
        self.assertEqual(ruled["evt_b"]["ruled_out_as"], "cause")
        self.assertEqual(ruled["evt_c"]["ruled_out_as"], "initial_cause")
        self.assertIn("later_influence", ruled["evt_c"]["still_possible_as"])
        self.assertNotIn("evt_a", ruled)
        cause = inv.finish([CauseSelection(step_id="step_1", item_name="Safari",
                                           event_ids=["evt_a", "evt_c"], reason="t")]).root_causes[0]
        self.assertEqual(cause["initial_cause_candidates"], ["evt_a"])
        self.assertEqual(cause["later_influence_candidates"], ["evt_c"])
        self.assertEqual(cause["confidence"], "candidate")
        only_later = inv.finish([CauseSelection(step_id="step_1", item_name="Safari",
                                                event_ids=["evt_c"], reason="t")]).root_causes[0]
        self.assertEqual(only_later["confidence"], "later_influence_only")

    async def test_full_loop_keeps_queries_and_report_shape(self):
        decisions = iter([
            Decision(action="drilldown", metric="sessions", dimension="browser"),
            Decision(action="events", metric="sessions", dimension="browser", value="Safari"),
            Decision(action="finish", causes=[CauseSelection(step_id="step_1", item_name="Safari",
                                                             event_ids=["evt_a"], reason="Candidate release association.")])])

        async def decide(snapshot):
            return next(decisions)

        result = await investigate(self.task, self.metric, self.events, decide)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.root_causes[0]["contribution"], -60)
        self.assertEqual(result.root_causes[0]["confidence"], "candidate")
        self.assertEqual(result.path[0]["residual"], 0)
        self.assertEqual(len(result.query_ids), len(set(result.query_ids)))
        self.assertEqual(result.baseline_period["windows"][0], {"start": "2026-10-05", "end": "2026-10-08"})
        # Actual Report input validation, with no model generation.
        from agent.report_agent.report_agent import check_input
        check_input({"request_id": "test", "trigger": "user", "results": [result.model_dump(mode="json")]})

    async def test_missing_and_scope_conflicting_events_cannot_be_cited(self):
        inv = Investigation(self.task, self.metric, self.events)
        await inv.check_anomaly()
        await inv.drilldown("sessions", "browser")
        cause = CauseSelection(step_id="step_1", item_name="Safari", reason="test")
        # A measured driver may be kept before its events are checked, but is labelled as unchecked.
        unchecked = inv.finish([cause])
        self.assertEqual(unchecked.root_causes[0]["event_check_status"], "not_checked")
        self.assertEqual(unchecked.business_evidence_status, "not_checked")
        self.assertTrue(any("not had their public events checked" in l for l in unchecked.limitations))
        await inv.events("sessions", "browser", "Safari")
        for eid in ["invented", "evt_b"]:
            with self.assertRaises(ValueError):
                inv.finish([cause.model_copy(update={"event_ids": [eid]})])
        self.assertEqual(inv.finish([cause]).root_causes[0]["confidence"], "numerical_driver_only")

    async def test_empty_finish_preserves_site_wide_numerical_drivers(self):
        inv = Investigation(self.task, self.metric, self.events)
        await inv.check_anomaly()
        first = await inv.drilldown("sessions", "browser")
        await inv.drilldown("sessions", "session_channel", parent_step_id=first["step_id"], parent_value="Safari")
        result = inv.finish([])
        self.assertEqual(result.status, "ok")
        self.assertTrue(result.numerical_drivers)
        # The fallback uses the depth-1 step, not the latest (local) cross-drilldown.
        self.assertTrue(all(c["step_id"] == first["step_id"] for c in result.numerical_drivers))
        self.assertTrue(all(c["business_cause_confirmed"] is False for c in result.numerical_drivers))

    async def test_loop_keeps_drivers_when_budget_runs_out(self):
        decisions = iter([Decision(action="drilldown", metric="sessions", dimension="browser")])

        async def decide(snapshot):
            return next(decisions, Decision(action="drilldown", metric="sessions", dimension="browser"))

        task = self.task.model_copy(update={"max_steps": 3})
        result = await investigate(task, self.metric, self.events, decide)
        self.assertTrue(result.numerical_drivers)
        self.assertEqual(result.numerical_drivers[0]["name"], "Safari")

    async def test_drilldown_parent_rules(self):
        seen = []
        decisions = iter([
            Decision(action="cross_drilldown", metric="sessions", dimension="browser"),
            Decision(action="drilldown", metric="sessions", dimension="browser"),
            Decision(action="cross_drilldown", metric="sessions", dimension="session_channel",
                     parent_step_id="step_1", parent_value="Safari"),
            Decision(action="finish")])

        async def decide(snapshot):
            seen.append(snapshot)
            return next(decisions)

        result = await investigate(self.task, self.metric, self.events, decide)
        self.assertIn("cross_drilldown requires a parent", " ".join(seen[1]["feedback"]))
        self.assertEqual(seen[2]["valid_cross_parents"][0]["step_id"], "step_1")
        self.assertEqual(seen[2]["valid_cross_parents"][0]["next_dimensions"], ["session_channel"])
        self.assertEqual([s.get("depth", 1) for s in result.path if s["kind"] == "drilldown"], [1, 2])

    async def test_identical_public_events_are_grouped_as_ambiguous(self):
        async def events(name, args):
            same = {"scope": {"browser": ["Safari"]}, "title": "Checkout release",
                    "start_at": "2026-10-12T00:00:00Z"}
            return {"events": [{"event_id": "evt_x", **same}, {"event_id": "evt_y", **same}]}
        inv = Investigation(self.task, self.metric, events)
        await inv.check_anomaly()
        await inv.drilldown("sessions", "browser")
        record = await inv.events("sessions", "browser", "Safari")
        self.assertTrue(all(e["indistinguishable_event_ids"] == ["evt_x", "evt_y"] for e in record["events"]))
        result = inv.finish([CauseSelection(step_id="step_1", item_name="Safari",
                                            event_ids=["evt_x"], reason="t")])
        self.assertEqual(result.root_causes[0]["confidence"], "candidate_ambiguous_identity")
        self.assertEqual(result.business_evidence_status, "ambiguous")

    async def test_other_dimension_event_requires_scope_verification(self):
        async def events(name, args):
            return {"events": [{"event_id": "evt_ch", "scope": {"session_channel": ["YouTube"]},
                                "title": "Channel change", "start_at": "2026-10-12T00:00:00Z"}]}
        inv = Investigation(self.task, self.metric, events)
        await inv.check_anomaly()
        await inv.drilldown("sessions", "browser")
        record = await inv.events("sessions", "browser", "Safari")
        self.assertEqual(record["events"][0]["scope_match"], "other_dimension_unverified")
        cause = CauseSelection(step_id="step_1", item_name="Safari", event_ids=["evt_ch"], reason="t")
        self.assertEqual(inv.finish([cause]).root_causes[0]["confidence"], "candidate_scope_unverified")
        before = len(self.calls)
        check = await inv.verify_event("step_1", "evt_ch")
        filters = [a.get("filters") for n, a in self.calls[before:] if n == "query_metric"]
        scope = {"browser": ["Safari"], "session_channel": ["YouTube"]}
        self.assertIn(scope, filters)
        # Any other query is the specificity drill inside the selected slice.
        self.assertTrue(all(f in (scope, {"browser": ["Safari"]}) for f in filters), filters)
        self.assertIn(check["status"], ("supported", "inconclusive", "not_disproportionate"))
        self.assertIn("not proof", check["interpretation"])
        with self.assertRaises(ValueError):
            await inv.verify_event("step_1", "invented")

    async def test_dimension_screen_ranks_without_adding_evidence(self):
        inv = Investigation(self.task, self.metric, self.events)
        await inv.check_anomaly()
        ids_before = list(inv.result.query_ids)
        rows = await inv.screen_dimensions()
        self.assertEqual({r["dimension"] for r in rows}, {"browser", "session_channel"})
        self.assertEqual(rows[0]["slice"], "Safari")
        self.assertIn("excess", rows[0])
        self.assertEqual(inv.result.path, [])
        self.assertEqual(inv.result.query_ids, ids_before)
        self.assertNotIn("_items", inv.snapshot()["dimension_screen"]["sessions"][0])
        step = await inv.drilldown("sessions", "browser")  # reuses cached queries
        self.assertTrue(set(step["query_ids"]) <= set(inv.result.query_ids))

    async def test_screen_prefers_disproportionate_over_large_slices(self):
        async def metric(name, args):
            if name == "get_metric":
                return {"analysis_end": "2026-11-26", "aggregation_type": "additive",
                        "dimensions": [{"name": "browser"}, {"name": "category"}]}
            current = args["start"] == self.task.start.isoformat()
            data = {"browser": {"Chrome": (80, 64), "Safari": (20, 16)},       # change follows size
                    "category": {"Jeans": (10, 2), "Other": (90, 78)}}  # Jeans: 10% of size, 40% of drop
            if args.get("dimension"):
                rows = [{"dimension_value": k, "value": v[1] if current else v[0]}
                        for k, v in data[args["dimension"]].items()]
            else:
                rows = [{"dimension_value": None, "value": 80 if current else 100}]
            return {"query_id": str(args), "rows": rows}
        inv = Investigation(self.task, metric, self.events)
        await inv.check_anomaly()
        rows = await inv.screen_dimensions()
        self.assertEqual((rows[0]["dimension"], rows[0]["slice"]), ("category", "Jeans"))
        self.assertGreater(rows[0]["excess"], rows[1]["excess"])

    async def test_repeated_verify_event_is_blocked_with_its_result(self):
        async def events(name, args):
            return {"events": [{"event_id": "evt_ch", "scope": {"session_channel": ["YouTube"]},
                                "title": "Channel change", "start_at": "2026-10-12T00:00:00Z"}]}
        seen = []
        decisions = iter([
            Decision(action="drilldown", metric="sessions", dimension="browser"),
            Decision(action="events", metric="sessions", dimension="browser", value="Safari", step_id="step_1"),
            Decision(action="verify_event", step_id="step_1", event_id="evt_ch", metric="sessions"),
            Decision(action="verify_event", step_id="step_1", event_id="evt_ch", metric="other wording"),
            Decision(action="finish")])

        async def decide(snapshot):
            seen.append(snapshot)
            return next(decisions)
        await investigate(self.task, self.metric, events, decide)
        self.assertIn("verify_event result", seen[-1]["feedback"][-1])
        self.assertEqual(seen[-1]["verified_events"][0]["event_id"], "evt_ch")
        self.assertNotIn("daily_trend", seen[-1]["event_searches"][0]["events"][0]["scope_validation"])

    def specificity_metric(self, safari_drop):
        """Jeans by browser: Safari is 25% of Jeans; Jeans falls 40 -> 20 overall."""
        async def metric(name, args):
            if name == "get_metric":
                return {"analysis_end": "2026-11-26", "aggregation_type": "additive",
                        "dimensions": [{"name": "category"}, {"name": "browser"}]}
            current = args["start"] == self.task.start.isoformat()
            safari = (10, 10 - safari_drop)
            chrome = (30, 30 - (20 - safari_drop))
            if args.get("grain") == "day":
                day, end, rows = date.fromisoformat(args["start"]), date.fromisoformat(args["end"]), []
                while day < end:
                    rows.append({"date": day.isoformat(), "dimension_value": None,
                                 "value": 1 if day >= date(2026, 10, 12) else 5})
                    day += timedelta(days=1)
                return {"query_id": "trend" + str(args), "rows": rows}
            if args.get("dimension") == "browser":
                rows = [{"dimension_value": "Safari", "value": safari[1] if current else safari[0]},
                        {"dimension_value": "Chrome", "value": chrome[1] if current else chrome[0]}]
            elif args.get("dimension") == "category":
                rows = [{"dimension_value": "Jeans", "value": 20 if current else 40},
                        {"dimension_value": "Other", "value": 60}]
            elif args.get("filters", {}).get("browser"):
                rows = [{"dimension_value": None, "value": safari[1] if current else safari[0]}]
            elif args.get("filters"):
                rows = [{"dimension_value": None, "value": 20 if current else 40}]
            else:
                rows = [{"dimension_value": None, "value": 80 if current else 100}]
            return {"query_id": str(args), "rows": rows}
        return metric

    async def specificity_check(self, safari_drop):
        async def events(name, args):
            return {"events": [{"event_id": "evt_safari", "scope": {"browser": ["Safari"]},
                                "title": "Checkout release", "start_at": "2026-10-12T00:00:00Z"}]}
        inv = Investigation(self.task, self.specificity_metric(safari_drop), events)
        await inv.check_anomaly()
        await inv.drilldown("sessions", "category")
        await inv.events("sessions", "category", "Jeans")
        return inv, await inv.verify_event("step_1", "evt_safari")

    async def test_event_moving_with_its_slice_is_not_disproportionate(self):
        # Safari is 25% of Jeans and takes 25% of its drop: no extra explanation.
        inv, check = await self.specificity_check(safari_drop=5)
        self.assertEqual(check["status"], "not_disproportionate")
        self.assertAlmostEqual(check["specificity"]["excess"], 0)
        with self.assertRaisesRegex(ValueError, "not specific"):
            inv.finish([CauseSelection(step_id="step_1", item_name="Jeans",
                                       event_ids=["evt_safari"], reason="t")])

    async def test_event_concentrating_the_change_is_supported(self):
        # Safari is 25% of Jeans but takes 75% of its drop.
        _, check = await self.specificity_check(safari_drop=15)
        self.assertEqual(check["status"], "supported")
        self.assertAlmostEqual(check["specificity"]["excess"], 0.5)

    async def test_verify_event_flags_better_event_scope_slice(self):
        async def events(name, args):
            return {"events": [{"event_id": "evt_ch", "scope": {"session_channel": ["YouTube"]},
                                "title": "Channel change", "start_at": "2026-10-12T00:00:00Z"}]}
        inv = Investigation(self.task, self.metric, events)
        await inv.check_anomaly()
        await inv.screen_dimensions()
        inv.screens["sessions"] = [{"dimension": "session_channel", "_items": {"YouTube": 1.5}}]
        await inv.drilldown("sessions", "browser")
        await inv.events("sessions", "browser", "Safari")
        check = await inv.verify_event("step_1", "evt_ch")
        self.assertEqual(check["status"], "better_localized_by_event_scope")
        self.assertEqual(check["relocalize"]["dimension"], "session_channel")

    async def test_cache_and_reachability(self):
        inv = Investigation(self.task, self.metric, self.events)
        await inv.check_anomaly()
        before = len(self.calls)
        await inv.observations("sessions")
        self.assertEqual(before, len(self.calls))
        with self.assertRaises(ValueError):
            await inv.definition("unrelated")

    async def test_missing_source_history_is_not_used_as_zero_baseline(self):
        async def metrics(name,args):
            payload=await self.metric(name,args)
            if name=='query_metric':payload['observed_start']='2026-10-01'
            return payload
        inv=Investigation(self.task,metrics,self.events)
        result = await inv.check_anomaly()
        self.assertEqual(result['state'],'INCONCLUSIVE')
        self.assertIsNone(result['is_anomaly'])

    async def test_cross_drilldown_propagates_filters_and_rejects_third_level(self):
        inv = Investigation(self.task, self.metric, self.events)
        await inv.check_anomaly()
        first = await inv.drilldown('sessions','browser')
        before=len(self.calls)
        second = await inv.drilldown('sessions','session_channel',parent_step_id=first['step_id'],parent_value='Safari')
        self.assertEqual(second['depth'],2)
        self.assertEqual(second['filters'],{'browser':['Safari']})
        self.assertEqual(second['contribution_scope'],'within_parent_slice')
        requests=[a for n,a in self.calls[before:] if n=='query_metric']
        self.assertTrue(requests)
        self.assertTrue(all(a.get('filters')=={'browser':['Safari']} for a in requests))
        with self.assertRaisesRegex(ValueError,'two drilldown levels'):
            await inv.drilldown('sessions','browser',parent_step_id=second['step_id'],parent_value='Safari')
        with self.assertRaisesRegex(ValueError,'different dimension'):
            await inv.drilldown('sessions','browser',parent_step_id=first['step_id'],parent_value='Safari')
        with self.assertRaisesRegex(ValueError,'parent slice'):
            await inv.drilldown('sessions','session_channel',parent_step_id=first['step_id'],parent_value='invented')
        before=len(self.calls)
        record=await inv.events('sessions','session_channel','Safari',second['step_id'])
        self.assertEqual(record['step_id'],second['step_id'])
        self.assertTrue(all(a.get('filters')=={'browser':['Safari']} for n,a in self.calls[before:] if n=='query_metric'))
        # A Chrome event conflicts with the parent Safari filter even though the
        # second dimension is channel. Events are tied to the exact step.
        with self.assertRaisesRegex(ValueError,'conflicting scope'):
            inv.finish([CauseSelection(step_id=second['step_id'],item_name='Safari',event_ids=['evt_b'],reason='test')])

    async def test_undefined_rate_factor_uses_registered_additive_identity(self):
        task=self.task.model_copy(update={'metric':'paid_gmv'})
        async def metric(name,args):
            if name=='get_metric':
                return {'analysis_end':'2026-11-26','decomposition':'paid_gmv = orders × aov',
                        'decomposition_spec':{'operator':'product','exact':True,'factors':[
                            {'metric':'orders','transform':'identity'},{'metric':'aov','transform':'identity'}]},
                        'decomposition_alternatives':[{'id':'additive','operator':'sum','exact':True,
                            'formula':'paid_gmv = gross_gmv − cancelled_gmv','factors':[
                            {'metric':'gross_gmv','transform':'identity'},{'metric':'cancelled_gmv','transform':'negate'}]}]}
            current=args['start']==task.start.isoformat()
            vals={'paid_gmv':(0,80),'orders':(0,8),'aov':(None,10),'gross_gmv':(100,100),'cancelled_gmv':(100,20)}
            value=vals[args['metric']][0 if current else 1]
            return {'query_id':str(args),'rows':[{'dimension_value':None,'value':value}]}
        inv=Investigation(task,metric,self.events)
        await inv.check_anomaly()
        step=await inv.decompose('paid_gmv')
        self.assertEqual(step['decomposition_id'],'additive')
        self.assertEqual(step['method'],'additive_factor_delta')
        self.assertEqual(step['fallback_from'],'primary')
        self.assertAlmostEqual(sum(i['contribution'] for i in step['items']),-80)

    async def test_weighted_drilldown_reconciles_and_preserves_weights(self):
        async def metric(name, args):
            if name == "get_metric":
                return {"analysis_end": "2026-11-26", "aggregation_type": "weighted_mean",
                        "weight_metric": "sessions", "dimensions": [{"name": "browser"}]}
            current = args["start"] == self.task.start.isoformat()
            if args["metric"] == "sessions":
                values = [40, 60] if current else [60, 40]
            else:
                values = [.2, .4] if current else [.1, .5]
            rows = ([{"dimension_value": k, "value": v} for k, v in zip(["A", "B"], values)]
                    if args.get("dimension") else
                    [{"dimension_value": None, "value": .32 if current else .26}])
            return {"query_id": str(args), "rows": rows}
        task = self.task.model_copy(update={"metric": "conversion_rate"})
        inv = Investigation(task, metric, self.events)
        await inv.check_anomaly()
        step = await inv.drilldown("conversion_rate", "browser")
        self.assertAlmostEqual(step["residual"], 0)
        self.assertTrue(all("current_weight" in i for i in step["items"]))


class TimingTests(TestCase):
    def series(self, values, n=50):
        start = date(2025, 1, 13)
        points = [{"date": (start + timedelta(days=i)).isoformat(), "value": v, "denominator": n}
                  for i, v in enumerate(values)]
        return daily_series(points, start, start + timedelta(days=len(values)), weighted=True)

    def test_onset_and_later_event_with_partial_recovery(self):
        s = self.series([1, 1, 1, 1, 1, .98, 1, .37, .6, .69, .63, .7, .68, .52])
        onset = find_onset(s, date(2025, 1, 20), .997, -1, "ratio", True)
        self.assertEqual(onset["onset"], "2025-01-20")
        same_day = classify_event({"start_at": "2025-01-20T00:00:00Z"}, onset, s, -1)
        later = classify_event({"start_at": "2025-01-23T00:00:00Z"}, onset, s, -1)
        self.assertEqual(same_day["role"], INITIAL)
        self.assertEqual(later["role"], LATER)
        self.assertEqual(later["later_pattern"], "level_moved_back_toward_baseline_after_event")

    def test_small_daily_samples_are_insufficient_not_excluded(self):
        s = self.series([1, 1, 1, 1, 1, 1, 1, .3, .4, .2, .3, .3, .3, .3], n=5)
        onset = find_onset(s, date(2025, 1, 20), .99, -1, "ratio", True)
        self.assertIsNone(onset["onset"])
        event = classify_event({"start_at": "2025-01-23T00:00:00Z"}, onset, s, -1)
        self.assertEqual(event["role"], UNVERIFIED)

    def test_weekday_noisy_counts_use_level_shift_not_single_day_threshold(self):
        start = date(2025, 4, 14)
        sessions = [131, 128, 104, 102, 104, 131, 139, 76, 91, 68, 84, 84, 87, 74]
        converted = [35, 43, 51, 47, 38, 31, 50, 13, 34, 31, 27, 26, 23, 23]
        for values in (sessions, converted):
            points = [{"date": (start + timedelta(days=i)).isoformat(), "value": v} for i, v in enumerate(values)]
            s = daily_series(points, start, start + timedelta(days=14), weighted=False)
            onset = find_onset(s, date(2025, 4, 21), sum(values[:7]) / 7, -1, "count", False)
            self.assertEqual(onset["onset"], "2025-04-21")

    def test_one_day_spike_is_not_an_onset(self):
        s = self.series([1, 1, 1, 1, 1, 1, 1, .3, 1, 1, 1, 1, 1, 1])
        self.assertIsNone(find_onset(s, date(2025, 1, 20), 1, -1, "ratio", True)["onset"])


class ContributionScopeTests(IsolatedAsyncioTestCase):
    """Cells (browser, visitor) -> (sessions, converted) for current and baseline windows."""
    CELLS = {True: {("Chrome", "in"): (100, 40), ("Chrome", "out"): (200, 20),
                    ("Safari", "in"): (50, 25), ("Safari", "out"): (150, 15)},
             False: {("Chrome", "in"): (120, 90), ("Chrome", "out"): (220, 22),
                     ("Safari", "in"): (60, 30), ("Safari", "out"): (140, 14)}}
    DIMS = ["browser", "visitor_type"]

    def setUp(self):
        self.task = AttributionTask(metric="conversion_rate", start="2026-10-12", end="2026-10-19")

    async def metric(self, name, args):
        if name == "get_metric":
            weighted = args["metric"] == "conversion_rate"
            return {"analysis_end": "2026-11-26", "unit": "ratio" if weighted else "count",
                    "aggregation_type": "weighted_mean" if weighted else "additive",
                    "weight_metric": "sessions" if weighted else None,
                    "dimensions": [{"name": d} for d in self.DIMS]}
        cells = self.CELLS[args["start"] == self.task.start.isoformat()]
        keep = {k: v for k, v in cells.items()
                if all(k[self.DIMS.index(d)] in vs for d, vs in (args.get("filters") or {}).items())}
        groups = {}
        for k, (n, c) in keep.items():
            g = k[self.DIMS.index(args["dimension"])] if args.get("dimension") else None
            a, b = groups.get(g, (0, 0))
            groups[g] = (a + n, b + c)
        value = (lambda n, c: c / n) if args["metric"] == "conversion_rate" else (lambda n, c: n)
        return {"query_id": str(args), "rows": [{"dimension_value": g, "value": value(*v)} for g, v in groups.items()]}

    async def events(self, name, args):
        return {"events": []}

    async def test_global_cross_slice_contributions_reconcile_to_site_change(self):
        inv = Investigation(self.task, self.metric, self.events)
        await inv.check_anomaly()
        first = await inv.drilldown("conversion_rate", "visitor_type")
        total = 0.0
        for parent in ["in", "out"]:
            step = await inv.drilldown("conversion_rate", "browser", parent_step_id=first["step_id"],
                                       parent_value=parent)
            self.assertEqual(step["contribution_scope"], "within_parent_slice")
            self.assertAlmostEqual(sum(i["local_contribution"] for i in step["items"]), step["absolute_change"])
            total += sum(i["global_contribution"] for i in step["items"])
        site = inv.result.anomaly["absolute_change"]
        self.assertAlmostEqual(total, site)
        self.assertNotAlmostEqual(step["absolute_change"], site)
        chrome_in = next(i for i in inv.result.path[1]["items"] if i["name"] == "Chrome")
        self.assertNotAlmostEqual(chrome_in["local_contribution"], chrome_in["global_contribution"])
        self.assertEqual(step["target_conversion"]["status"], "same_metric")
        self.assertEqual(chrome_in["target_contribution"], chrome_in["global_contribution"])

    async def test_target_contribution_follows_explicit_additive_chain(self):
        task = self.task.model_copy(update={"metric": "net"})
        base = self.metric

        async def metric(name, args):
            if name == "get_metric" and args["metric"] == "net":
                return {"analysis_end": "2026-11-26", "decomposition": "net = sessions - returns",
                        "decomposition_spec": {"operator": "sum", "exact": True, "factors": [
                            {"metric": "sessions", "transform": "identity"},
                            {"metric": "returns", "transform": "negate"}]},
                        "aggregation_type": "additive", "dimensions": []}
            if name == "query_metric" and args["metric"] in {"net", "returns"}:
                current = args["start"] == task.start.isoformat()
                sessions = sum(n for n, _ in self.CELLS[current].values())
                value = {"returns": 10 if current else 5}[args["metric"]] if args["metric"] == "returns" \
                    else sessions - (10 if current else 5)
                return {"query_id": str(args), "rows": [{"dimension_value": None, "value": value}]}
            return await base(name, args)

        inv = Investigation(task, metric, self.events)
        await inv.check_anomaly()
        await inv.decompose("net")
        step = await inv.drilldown("sessions", "browser")
        conversion = step["target_conversion"]
        self.assertEqual(conversion["status"], "exact_additive")
        self.assertEqual(conversion["chain"][0]["to_metric"], "net")
        for item in step["items"]:
            self.assertAlmostEqual(item["target_contribution"], item["global_contribution"])


class MCPIntegrationTests(IsolatedAsyncioTestCase):
    async def test_real_mcp_data_and_log_factors_with_stubbed_model(self):
        async def model_decision(agent, message, **kwargs):
            state = json.loads(message)
            path = state["path"]
            if not path:
                decision = Decision(action="decompose", metric="paid_gmv", decomposition="cancellation")
            elif len(path) == 1:
                decision = Decision(action="decompose", metric="gross_gmv", decomposition="traffic_diagnostic")
            elif len(path) == 2:
                decision = Decision(action="drilldown", metric="conversion_rate", dimension="browser")
            elif not state["event_searches"]:
                decision = Decision(action="events", metric="conversion_rate", dimension="browser",
                                    value=path[-1]["items"][0]["name"])
            else:
                decision = Decision(action="finish", causes=[CauseSelection(
                    step_id=path[-1]["step_id"], item_name=path[-1]["items"][0]["name"],
                    reason="Observed slice contribution; event causality remains unconfirmed.")])
            return SimpleNamespace(final_output_as=lambda *a, **kw: decision)

        root = Path(__file__).resolve().parents[1]
        env = {"LITELLM_LOCAL_MODEL_COST_MAP": "True",
               "METRICS_DATA_DIR": str(root / "data/business-records/generated"),
               "METRIC_REGISTRY_PATH": str(root / "data/metric_registry.json"),
               "EVENTS_PATH": str(root / "data/business-records/generated/records.json")}
        with patch.dict(os.environ, env), patch("agents.Runner.run", side_effect=model_decision):
            result = await run_attribution({"metric": "paid_gmv", "start": "2026-10-12", "end": "2026-10-15"})
        self.assertEqual(result.status, "ok", result.limitations)
        self.assertAlmostEqual(result.path[0]["residual"], 0, places=5)
        self.assertAlmostEqual(result.path[-1]["residual"], 0, places=10)
        self.assertEqual(result.root_causes[0]["confidence"], "numerical_driver_only")
        self.assertTrue(result.event_searches[0]["daily_trend"])
        self.assertTrue(all(q.startswith("q_") for q in result.query_ids))
