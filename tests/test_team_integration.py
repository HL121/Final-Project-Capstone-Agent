import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from agents.usage import Usage

from agent.planner import run_planner


ROOT = Path(__file__).resolve().parents[1]
ENV = {
    "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    "METRICS_DATA_DIR": str(ROOT / "data/business-records/generated"),
    "METRIC_REGISTRY_PATH": str(ROOT / "data/metric_registry.json"),
    "EVENTS_PATH": str(ROOT / "data/business-records/generated/records.json"),
}
QUERY_SQL = """SELECT ls.session_channel, COALESCE(SUM(oi.sale_price), 0) AS paid_gmv
FROM order_items oi
JOIN orders o ON oi.order_id = o.order_id
LEFT JOIN order_item_sessions ls ON ls.order_item_id = oi.id
WHERE o.status <> 'Cancelled'
  AND o.created_at >= TIMESTAMP '2026-11-19'
  AND o.created_at < TIMESTAMP '2026-11-26'
  AND ls.browser = 'Safari'
GROUP BY ls.session_channel
ORDER BY paid_gmv DESC, ls.session_channel"""


def model_result(output):
    return SimpleNamespace(
        final_output=output,
        final_output_as=lambda *_args, **_kwargs: output,
        context_wrapper=SimpleNamespace(usage=Usage(requests=1, input_tokens=5, output_tokens=2)),
    )


def draft_report(report_input, *, query_headline="The leading sales channel had paid GMV of {amount}."):
    from agent.report_agent.report_agent import NumberRef, ReportDraft, SectionDraft, Statement

    sections = []
    for result in report_input["results"]:
        if result["source"] == "query":
            query_id = result["query_id"]
            _, value = result["rows"][0]
            text = query_headline
        else:
            query_id = result["anomaly"]["query_id"]
            value = result["anomaly"]["current_value"]
            text = "Paid GMV in the investigated period was {amount}."
        number = NumberRef(key="amount", value=value, unit="currency", query_id=query_id, display_abs=False)
        sections.append(SectionDraft(
            result_id=result["result_id"], title="Paid GMV", headline=Statement(text=text, numbers=[number]),
            kpis=[], findings=[], charts=[], ruled_out=[], caveats=[],
        ))
    return ReportDraft(title="Paid GMV review", key_takeaways=[], sections=sections, recommendations=[])


class TeamIntegrationTests(IsolatedAsyncioTestCase):
    """Real DuckDB, MCP and teammate modules with only the model responses stubbed."""

    async def test_query_report_critic_revision_keeps_sql_and_verified_number(self):
        from agent.query_agent.query import QueryPlan, _tool_payload

        question = "Show paid GMV by session channel for Safari from 2026-11-19 through 2026-11-25 in a report."
        drafts = []
        audits = []
        reference_rows = []

        async def model(agent, message, **_kwargs):
            from agent.critic_agent.critic import CriticIssue, CriticReview

            if agent.name == "query":
                self.assertEqual(json.loads(message)["question"], question)
                expected = _tool_payload(await agent.mcp_servers[0].call_tool("query_metric", {
                    "metric": "paid_gmv", "start": "2026-11-19", "end": "2026-11-26",
                    "dimension": "session_channel", "filters": {"browser": ["Safari"]},
                }))
                reference_rows.extend(expected["rows"])
                return model_result(QueryPlan(status="query", sql=QUERY_SQL, message=""))
            if agent.name == "report":
                payload, _ = json.JSONDecoder().raw_decode(message)
                report_input = payload["report_input"]
                if drafts:
                    self.assertIn("Keep the scope to Safari sessions.", message)
                    headline = "Among Safari sessions, the leading sales channel had paid GMV of {amount}."
                    drafts.append(report_input)
                    return model_result(draft_report(report_input, query_headline=headline))
                drafts.append(report_input)
                return model_result(draft_report(report_input))
            if agent.name == "critic":
                payload = json.loads(message)
                audits.append(payload)
                issues = [] if len(audits) > 1 else [CriticIssue(
                    where=payload["report"][0]["id"], type="wrong_scope", severity="blocker",
                    explanation="The scope of the comparison should be explicit.", evidence="results[0].rows",
                    fix="Keep the scope to Safari sessions.",
                )]
                return model_result(CriticReview(issues=issues))
            self.fail(f"Unexpected model call from {agent.name}")

        with patch.dict(os.environ, ENV), patch("agents.Runner.run", side_effect=model):
            result = await run_planner(question)

        self.assertEqual(result.status, "ok", result.message)
        self.assertEqual(result.query.row_count, len(reference_rows))
        self.assertGreater(result.query.row_count, 1)
        for row, expected in zip(result.query.rows, reference_rows):
            self.assertEqual(row[0], expected["dimension_value"])
            self.assertAlmostEqual(row[1], expected["value"], places=5)
        query_id = result.query.query_id
        self.assertEqual(result.query_ids, [query_id])
        self.assertEqual(len(drafts), 2)
        self.assertEqual(drafts[0], drafts[1])
        self.assertEqual(drafts[0]["user_question"], question)
        evidence = drafts[0]["results"][0]
        self.assertEqual((evidence["source"], evidence["question"], evidence["query_id"]), ("query", question, query_id))
        self.assertEqual(evidence["rows"], result.query.rows)
        self.assertEqual(evidence["sql"], QUERY_SQL)
        self.assertEqual(result.report["appendix"]["queries"][0]["sql"], QUERY_SQL)
        self.assertIn("Among Safari sessions", result.report["sections"][0]["headline"]["rendered"])
        review = result.report["quality"]["critic"]
        self.assertEqual((review["verdict"], review["revisions"]), ("pass", 1))
        self.assertEqual(review["number_audit"]["not_found"], 0)
        self.assertGreater(review["number_audit"]["in_query_log"], 0)

    async def test_three_day_user_investigation_uses_attribution_owned_baseline_and_report(self):
        from agent.attribution_agent.models import CauseSelection, Decision

        async def model(agent, message, **_kwargs):
            from agent.critic_agent.critic import CriticReview

            payload = json.loads(message)
            if agent.name == "attribution":
                path = payload["path"]
                if not path:
                    decision = Decision(action="decompose", metric="paid_gmv", decomposition="cancellation")
                elif len(path) == 1:
                    decision = Decision(action="decompose", metric="gross_gmv", decomposition="traffic_diagnostic")
                elif len(path) == 2:
                    decision = Decision(action="drilldown", metric="conversion_rate", dimension="browser")
                elif not payload["event_searches"]:
                    decision = Decision(action="events", metric="conversion_rate", dimension="browser",
                                        value=path[-1]["items"][0]["name"])
                else:
                    decision = Decision(action="finish", causes=[CauseSelection(
                        step_id=path[-1]["step_id"], item_name=path[-1]["items"][0]["name"],
                        reason="Observed contribution to the change.",
                    )])
                return model_result(decision)
            if agent.name == "report":
                report_input = payload["report_input"]
                self.assertEqual(report_input["results"][0]["source"], "attribution")
                self.assertNotIn("usage", report_input["results"][0])
                self.assertNotIn("decision_trace", report_input["results"][0])
                return model_result(draft_report(report_input))
            if agent.name == "critic":
                return model_result(CriticReview(issues=[]))
            self.fail(f"Unexpected model call from {agent.name}")

        question = "Why did paid GMV fall from 2026-10-12 through 2026-10-14? Write a report."
        with patch.dict(os.environ, ENV), patch("agents.Runner.run", side_effect=model):
            result = await run_planner(question)

        self.assertEqual(result.status, "ok", result.message)
        self.assertIsNone(result.query)
        self.assertIsNone(result.attribution_task.baseline)
        self.assertEqual(result.attribution.current_period.days, 3)
        history = result.attribution.baseline_period
        self.assertEqual(history["method"], "four_weekday_aligned_nonoverlapping_windows")
        self.assertEqual(history["windows"][0], {"start": "2026-10-05", "end": "2026-10-08"})
        self.assertEqual(len(history["windows"]), 4)
        self.assertEqual(result.attribution.root_causes[0]["confidence"], "numerical_driver_only")
        self.assertEqual(result.query_ids, result.attribution.query_ids)
        self.assertEqual(result.report["sections"][0]["result_id"], result.attribution.result_id)
        self.assertEqual(result.report["quality"]["critic"]["number_audit"]["not_found"], 0)

    async def test_patrol_keeps_legacy_detector_and_actual_investigation_evidence_separate(self):
        from agent.attribution_agent.models import Decision

        async def model(agent, message, **_kwargs):
            from agent.critic_agent.critic import CriticReview

            payload = json.loads(message)
            if agent.name == "attribution":
                self.assertEqual(payload["task"]["trigger"], "patrol")
                return model_result(Decision(action="finish"))
            if agent.name == "report":
                report_input = payload["report_input"]
                self.assertEqual(report_input["trigger"], "patrol")
                return model_result(draft_report(report_input))
            if agent.name == "critic":
                return model_result(CriticReview(issues=[]))
            self.fail(f"Unexpected model call from {agent.name}")

        detector = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", "import json\nfrom MCP.metrics.detect_anomaly import detect_anomaly\n"
             "print(json.dumps(detect_anomaly('paid_gmv', '2026-04-13', '2026-04-20')))"],
            cwd=ROOT, env={**os.environ, **ENV, "METRICS_ANALYSIS_ONLY": "1"},
            check=True, capture_output=True, text=True, timeout=30,
        )
        signal = json.loads(detector.stdout)
        self.assertTrue(signal["is_anomaly"])
        with patch.dict(os.environ, ENV), patch("agents.Runner.run", side_effect=model) as runner:
            result = await run_planner(anomaly=signal)
            calls = runner.await_count
            skipped = await run_planner(anomaly={**signal, "is_anomaly": False})
            self.assertEqual(runner.await_count, calls)

        self.assertEqual(result.source, "patrol")
        self.assertEqual(result.status, "inconclusive", result.message)
        self.assertEqual(result.anomaly_signal.query_id, signal["query_id"])
        self.assertIn(signal["query_id"], result.query_ids)
        attr_query_id = result.attribution.anomaly["query_id"]
        self.assertNotEqual(attr_query_id, signal["query_id"])
        self.assertIn(attr_query_id, result.report["sections"][0]["query_ids"])
        self.assertEqual(skipped.status, "skipped")
