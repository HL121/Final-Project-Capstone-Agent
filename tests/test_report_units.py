from unittest import TestCase

from agent.report_agent.render import format_number
from agent.report_agent.report_agent import (
    ChartData, ChartDraft, NumberRef, ReportDraft, SectionDraft, Statement, fix_units,
)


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
