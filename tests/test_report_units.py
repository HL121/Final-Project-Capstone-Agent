"""Typed number units/scopes for report numbers: pct vs percentage points, contribution scope."""
import unittest
from types import SimpleNamespace
from unittest import TestCase

from agent.report_agent.number_semantics import number_catalog, number_issues
from agent.report_agent.render import format_number
from agent.report_agent.report_agent import (
    ChartData, ChartDraft, NumberRef, ReportDraft, SectionDraft, Statement, fix_units,
)


def attribution_input():
    return {"request_id": "t", "results": [{
        "source": "attribution", "metric": "conversion_rate", "query_ids": ["q1"],
        "anomaly": {"current_value": 0.2423, "baseline_value": 0.334,
                    "absolute_change": -0.0917, "change_pct": -0.2747, "query_ids": ["q1"]},
        "root_causes": [{"metric": "conversion_rate", "dimension": "browser", "name": "Safari",
                         "contribution": -0.0685, "contribution_share": 0.7473,
                         "contribution_scope": "within_parent_slice", "query_ids": ["q2"]}]}]}


def ref(value, unit, query_id="q1", **kw):
    return SimpleNamespace(value=value, unit=unit, query_id=query_id, **kw)


class NumberSemanticsTests(unittest.TestCase):
    def setUp(self):
        self.catalog = number_catalog(attribution_input())

    def test_rate_level_change_and_share_units(self):
        units = {c["source_path"].rsplit(".", 1)[-1]: c["unit"] for c in self.catalog}
        self.assertEqual(units["current_value"], "pct")
        self.assertEqual(units["absolute_change"], "pp")
        self.assertEqual(units["change_pct"], "pct")
        self.assertEqual(units["contribution_share"], "pct")
        self.assertEqual(units["contribution"], "pp")

    def test_wrong_unit_is_reported(self):
        self.assertEqual(number_issues(ref(-0.0917, "pp"), self.catalog), [])
        self.assertTrue(number_issues(ref(-0.0917, "pct"), self.catalog))
        self.assertTrue(number_issues(ref(-0.2747, "pp"), self.catalog))

    def test_local_contribution_scope(self):
        self.assertEqual(number_issues(ref(-0.0685, "pp", "q2", scope="local"), self.catalog), [])
        self.assertEqual(number_issues(ref(-0.0685, "pp", "q2", scope="global"), self.catalog),
                         ["incorrect contribution scope"])

    def test_mismatched_source_path(self):
        issues = number_issues(ref(-0.0917, "pp", source_path="results[0].anomaly.change_pct"), self.catalog)
        self.assertEqual(issues, ["source_path does not match this value and query_id"])

    def test_format_percentage_points(self):
        self.assertEqual(format_number(-0.0917, "pp"), "-9.17 pp")
        self.assertEqual(format_number(0.2423, "pct"), "24.23%")


    def test_unit_repeated_after_placeholder_is_rejected(self):
        from agent.report_agent.validate import Context, check_statement
        ctx = Context(index={}, allowed=[], input_text="", input_values=[], typed_numbers=[])
        number = SimpleNamespace(key="n1", value=0.02, unit="pp", query_id="q1", display_abs=False)
        for text, bad in (("rose by {n1} percentage points.", True), ("rose by {n1} pp.", True), ("rose by {n1}.", False)):
            errors = []
            check_statement("s", SimpleNamespace(text=text, numbers=[number]), ctx, errors)
            self.assertEqual(any("repeats its unit" in e for e in errors), bad, errors)


    def test_source_path_fills_value_unit_and_scope(self):
        from agent.report_agent.number_semantics import attach_number
        inp = attribution_input()
        index = {c["source_path"]: c for c in number_catalog(inp)}
        n = ref(None, None, "", source_path="results[0].anomaly.absolute_change", scope=None, estimated=None)
        self.assertIsNone(attach_number(n, inp, index))
        self.assertEqual((n.value, n.unit, n.query_id), (-0.0917, "pp", "q1"))
        local = ref(None, None, "", source_path="results[0].root_causes[0].contribution", scope=None, estimated=None)
        self.assertIsNone(attach_number(local, inp, index))
        self.assertEqual((local.unit, local.scope, local.query_id), ("pp", "local", "q2"))
        bad = ref(None, None, "", source_path="results[0].anomaly.nope", scope=None, estimated=None)
        self.assertIn("does not point to a number", attach_number(bad, inp, index))

    def test_negative_abs_number_needs_direction_word(self):
        from agent.report_agent.validate import direction_problem
        n = SimpleNamespace(value=-62.25, display_abs=True)
        self.assertTrue(direction_problem(n, "New customers contributed {n1} to orders."))
        self.assertFalse(direction_problem(n, "New customers contributed a decline of {n1}."))
        self.assertFalse(direction_problem(SimpleNamespace(value=5, display_abs=True), "added {n1}."))

    def test_report_view_keeps_paths_and_drops_bulk(self):
        from agent.report_agent.number_semantics import resolve_path
        from agent.report_agent.view import report_view
        inp = attribution_input()
        result = inp["results"][0]
        result["numerical_drivers"] = result["root_causes"]
        result["decision_trace"] = [{"action": "finish"}]
        result["event_searches"] = [{"daily_trend": [{"value": 1}], "events": [
            {"event_id": "e", "source_ref": "x", "scope_validation": {"status": "supported",
             "daily_trend": [1, 2], "comparison": {"current_value": 1, "baseline_values": [1]}}}]}]
        view = report_view(inp)["results"][0]
        self.assertNotIn("numerical_drivers", view)
        self.assertNotIn("decision_trace", view)
        event = view["event_searches"][0]["events"][0]
        self.assertNotIn("source_ref", event)
        self.assertEqual(event["scope_validation"], {"status": "supported", "comparison": {"current_value": 1}})
        self.assertIn("numerical_drivers", result)  # the full input is untouched
        for path in ("results[0].anomaly.change_pct", "results[0].root_causes[0].contribution_share"):
            self.assertEqual(resolve_path(report_view(inp), path), resolve_path(inp, path))


    def test_decompose_factor_contributions_have_factor_scope(self):
        inp = attribution_input()
        inp["results"][0]["path"] = [{"kind": "decompose", "metric": "conversion_rate", "step_id": "step_1",
                                      "query_ids": ["q3"], "items": [{"name": "converted_sessions",
                                      "contribution": 0.03, "current_value": 10, "baseline_value": 8}]}]
        catalog = {c["source_path"]: c for c in number_catalog(inp)}
        factor = catalog["results[0].path[0].items[0].contribution"]
        self.assertEqual((factor["scope"], factor["unit"]), ("factor", "pp"))
        from agent.report_agent.validate import Context, check_statement
        ctx = Context(index={"q3": [0.03]}, allowed=[], input_text="", input_values=[], typed_numbers=list(catalog.values()),
                      inp=inp, catalog_index=catalog)
        number = SimpleNamespace(key="n1", value=None, unit=None, query_id="", display_abs=False, scope=None,
                                 estimated=None, source_path="results[0].path[0].items[0].contribution")
        for text, bad in (("Converted sessions made a global contribution of {n1}.", True),
                          ("Converted sessions contributed {n1} to the change in conversion rate.", False)):
            errors = []
            check_statement("s", SimpleNamespace(text=text, numbers=[number]), ctx, errors)
            self.assertEqual(any("decomposition factor" in e for e in errors), bad, errors)


# --- fix_units: relabel rate-metric differences shown as pct (from the frontend branch)
def attribution(metric):
    """A minimal attribution input: one decomposition step and one root cause."""
    return {"results": [{
        "source": "attribution", "result_id": "attr_1", "metric": metric,
        "anomaly": {"query_id": "q_00000001", "current_value": 0.2196, "baseline_value": 0.1408,
                    "change_pct": 0.5597, "absolute_change": 0.0788},
        "path": [{"step_id": "step_1", "kind": "drilldown", "metric": metric, "query_ids": ["q_00000002"],
                  "items": [{"name": "Jeans", "contribution": 0.0536, "contribution_share": 0.6802,
                             "current_value": 0.5343, "baseline_value": 0.1915}]}],
        "root_causes": [],
    }]}


def number(key, value, unit="pct"):
    return NumberRef(key=key, value=value, unit=unit, query_id="q_00000001", display_abs=False)


def draft(numbers, chart_y="contribution"):
    chart = ChartDraft(chart_type="bar", title="Contribution by category",
                       data=ChartData(result_id="attr_1", block="step", step_id="step_1"), x="name", y=chart_y,
                       series=None, unit="pct", axis_title="Contribution", sort="desc", highlight=[], caption="")
    section = SectionDraft(result_id="attr_1", title="t", headline=Statement(text="h", numbers=numbers),
                           kpis=[], findings=[], charts=[chart], ruled_out=[], caveats=[])
    return ReportDraft(title="t", key_takeaways=[], sections=[section], recommendations=[])


class ReportUnitTests(TestCase):
    def test_point_differences_of_a_rate_metric_are_shown_in_pp(self):
        numbers = [number("change", 0.0788), number("contrib", 0.0536), number("rate", 0.2196),
                   number("relative", 0.5597), number("share", 0.6802)]
        report = draft(numbers)
        fix_units(report, attribution("cancel_rate"))

        units = {n.key: n.unit for n in report.sections[0].headline.numbers}
        self.assertEqual(units, {"change": "pp", "contrib": "pp", "rate": "pct", "relative": "pct", "share": "pct"})
        self.assertEqual(report.sections[0].charts[0].unit, "pp")
        self.assertEqual(report.sections[0].headline.numbers[0].value, 0.0788)  # value unchanged

    def test_money_metrics_and_share_charts_are_left_alone(self):
        report = draft([number("contrib", 0.0536)], chart_y="contribution_share")
        fix_units(report, attribution("paid_gmv"))
        self.assertEqual(report.sections[0].headline.numbers[0].unit, "pct")

        report = draft([], chart_y="contribution_share")
        fix_units(report, attribution("cancel_rate"))
        self.assertEqual(report.sections[0].charts[0].unit, "pct")

    def test_pp_formatting(self):
        self.assertEqual(format_number(0.0536, "pp"), "5.36 pp")
        self.assertEqual(format_number(-0.0246, "pp"), "-2.46 pp")
        self.assertEqual(format_number(0.1034, "pp"), "10.3 pp")


if __name__ == "__main__":
    unittest.main()
