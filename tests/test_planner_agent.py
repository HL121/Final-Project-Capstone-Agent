from datetime import date
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from agent.attribution_agent import AttributionResult, Period
from agent.planner import RouteDecision, run_planner
from agent.query_agent.query import QueryResult


START = date(2026, 11, 19)
END = date(2026, 11, 26)
QUERY_QUESTION = "2026年11月19日至25日，支付 GMV 是多少？"
ATTRIBUTION_QUESTION = "2026年11月19日至25日，支付 GMV 为什么下降了？"


def query_result(**changes):
    return QueryResult.model_validate(
        {
            "status": "ok",
            "sql": "SELECT SUM(sale_price) AS paid_gmv FROM order_items",
            "columns": ["paid_gmv"],
            "rows": [[120.5]],
            "row_count": 1,
            "query_id": "q_12345678",
            **changes,
        }
    )


def anomaly_payload(**changes):
    return {
        "metric": "paid_gmv",
        "start": START.isoformat(),
        "end": END.isoformat(),
        "query_id": "q_12345678",
        "current_value": 80.0,
        "baseline_value": 100.0,
        "change_pct": -0.2,
        "normal_change_pct": 0.02,
        "normal_sd": 0.04,
        "score": -5.5,
        "is_anomaly": True,
        **changes,
    }


def route_to(intent, **decision):
    return AsyncMock(return_value=RouteDecision(intent=intent, **decision))


def attribution_route(**changes):
    return route_to("attribution", **{"metric": "paid_gmv", "start": START, "end": END, **changes})


def attribution_result(**changes):
    fields = {
        "question": ATTRIBUTION_QUESTION,
        "metric": "paid_gmv",
        "current_period": Period(start=START, end=END),
        "status": "ok",
        "anomaly": {"state": "ANOMALOUS", "query_id": "q_98765432"},
        "query_ids": ["q_98765432"],
        **changes,
    }
    return AttributionResult(**fields)


class PlannerQueryTests(IsolatedAsyncioTestCase):
    async def test_query_preserves_table_sql_and_query_id_without_rendering_report(self):
        evidence = query_result()
        query = AsyncMock(return_value=evidence)
        attribution = AsyncMock()
        report = AsyncMock()
        route = route_to("query")

        answer = await run_planner(QUERY_QUESTION, query=query, attribution=attribution, report=report, route=route)

        self.assertEqual(answer.status, "ok")
        self.assertEqual(answer.intent, "query")
        self.assertEqual(answer.query, evidence)
        self.assertEqual(answer.query_ids, [evidence.query_id])
        self.assertIsNone(answer.report)
        self.assertEqual(route.await_args.args, (QUERY_QUESTION,))
        self.assertEqual(route.await_args.kwargs["analysis_end"], END)
        self.assertIn("paid_gmv", route.await_args.kwargs["metrics"])
        query.assert_awaited_once_with(QUERY_QUESTION)
        attribution.assert_not_awaited()
        report.assert_not_awaited()

    async def test_empty_and_partial_query_results_preserve_evidence(self):
        for evidence in (
            query_result(rows=[], row_count=0),
            query_result(status="partial", truncated=True),
        ):
            with self.subTest(status=evidence.status):
                answer = await run_planner(
                    QUERY_QUESTION, query=AsyncMock(return_value=evidence), route=route_to("query")
                )

                self.assertEqual(answer.status, evidence.status)
                self.assertEqual(answer.query, evidence)
                self.assertEqual(answer.query_ids, [evidence.query_id])

    async def test_query_clarification_and_failures_stop_report_generation(self):
        for status, message in (
            ("needs_clarification", "Which metric do you mean?"),
            ("unsupported", "This dataset does not support that metric."),
            ("error", "The query could not be run."),
        ):
            with self.subTest(status=status):
                evidence = QueryResult(status=status, message=message)
                report = AsyncMock()
                answer = await run_planner(
                    QUERY_QUESTION,
                    query=AsyncMock(return_value=evidence),
                    report=report,
                    route=route_to("query", report_requested=True),
                )

                self.assertEqual(answer.status, status)
                self.assertEqual(answer.message, message)
                self.assertEqual(answer.query_ids, [])
                report.assert_not_awaited()

    async def test_requested_report_receives_query_handoff(self):
        evidence = query_result()
        rendered = {"title": "Paid GMV", "sections": []}
        report = AsyncMock(return_value=rendered)
        answer = await run_planner(
            QUERY_QUESTION,
            query=AsyncMock(return_value=evidence),
            report=report,
            route=route_to("query", report_requested=True),
        )

        self.assertEqual(answer.status, "ok")
        self.assertEqual(answer.report, rendered)
        report.assert_awaited_once()
        handoff = report.await_args.args[0]
        self.assertEqual(handoff["request_id"], answer.request_id)
        self.assertEqual(handoff["trigger"], "user")
        self.assertEqual(handoff["user_question"], QUERY_QUESTION)
        self.assertEqual(handoff["results"], [{**evidence.model_dump(), "source": "query", "result_id": "query_1",
                                                "question": QUERY_QUESTION}])

    async def test_unresolved_critic_keeps_report_and_query_with_partial_status(self):
        evidence = query_result()
        rendered = {"quality": {"critic": {"verdict": "revise_report"}}}
        answer = await run_planner(
            QUERY_QUESTION, query=AsyncMock(return_value=evidence), route=route_to("query", report_requested=True),
            report=AsyncMock(return_value=rendered),
        )

        self.assertEqual(answer.status, "partial")
        self.assertEqual(answer.stage, "report")
        self.assertEqual(answer.query, evidence)
        self.assertEqual(answer.query_ids, [evidence.query_id])
        self.assertEqual(answer.report, rendered)

    async def test_malformed_query_evidence_cannot_reach_report(self):
        for evidence in (query_result(query_id=None), query_result(rows=[[120.5, 10]])):
            with self.subTest(evidence=evidence):
                report = AsyncMock()
                answer = await run_planner(
                    QUERY_QUESTION,
                    query=AsyncMock(return_value=evidence),
                    report=report,
                    route=route_to("query", report_requested=True),
                )

                self.assertEqual(answer.status, "error")
                self.assertEqual(answer.stage, "query")
                self.assertEqual(answer.query_ids, [])
                report.assert_not_awaited()

    async def test_query_exception_stops_the_workflow_at_query(self):
        report = AsyncMock()
        answer = await run_planner(
            QUERY_QUESTION,
            query=AsyncMock(side_effect=OSError("Temporary query service failure")),
            report=report,
            route=route_to("query", report_requested=True),
        )

        self.assertEqual(answer.status, "error")
        self.assertEqual(answer.stage, "query")
        self.assertEqual(answer.query_ids, [])
        report.assert_not_awaited()


class PlannerAttributionTests(IsolatedAsyncioTestCase):
    async def test_native_attribution_and_report_preserve_the_contract(self):
        query = AsyncMock()
        findings = attribution_result(decision_trace=[{"max_steps": 12}], usage={"input_tokens": 500})
        analyze = AsyncMock(return_value=findings)
        report = AsyncMock(return_value={"title": "Attribution"})
        result = await run_planner(
            ATTRIBUTION_QUESTION, query=query, attribution=analyze, report=report, route=attribution_route()
        )

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.report, {"title": "Attribution"})
        self.assertIsNone(result.query)
        self.assertEqual(result.attribution, findings)
        self.assertEqual(result.query_ids, findings.query_ids)
        query.assert_not_awaited()
        analyze.assert_awaited_once_with(result.attribution_task)
        task = result.attribution_task
        self.assertEqual((task.metric, task.start, task.end, task.trigger), ("paid_gmv", START, END, "user"))
        self.assertEqual(task.question, ATTRIBUTION_QUESTION)
        self.assertIsNone(task.baseline)
        report.assert_awaited_once()
        self.assertEqual(report.await_args.args[0]["results"],
                         [findings.model_dump(mode="json", exclude={"decision_trace", "usage"})])

    async def test_explicit_equal_length_baseline_reaches_attribution(self):
        findings = attribution_result(status="inconclusive")
        route = attribution_route(baseline_start=date(2026, 11, 12), baseline_end=START, report_declined=True)
        analyze = AsyncMock(return_value=findings)
        result = await run_planner(ATTRIBUTION_QUESTION, attribution=analyze, route=route)

        self.assertEqual(result.status, "inconclusive")
        self.assertEqual(result.attribution_task.baseline, Period(start=date(2026, 11, 12), end=START))
        analyze.assert_awaited_once_with(result.attribution_task)

    async def test_alert_skips_user_routing_and_retains_detector_evidence(self):
        payload = anomaly_payload()
        query, route = AsyncMock(), AsyncMock()
        attribution = AsyncMock(return_value=attribution_result())
        report = AsyncMock(return_value={"title": "Attribution"})
        result = await run_planner(anomaly=payload, query=query, attribution=attribution, report=report, route=route)

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.stage, "report")
        self.assertCountEqual(result.query_ids, [payload["query_id"], "q_98765432"])
        task = result.attribution_task
        self.assertEqual((task.start, task.end, task.trigger), (START, END, "patrol"))
        self.assertIsNone(task.baseline)
        self.assertEqual(result.anomaly_signal.query_id, payload["query_id"])
        self.assertEqual(result.anomaly_signal.score, payload["score"])
        self.assertEqual(report.await_args.args[0]["trigger"], "patrol")
        self.assertNotIn(payload["query_id"], report.await_args.args[0]["results"][0]["query_ids"])
        query.assert_not_awaited()
        route.assert_not_awaited()
        attribution.assert_awaited_once()

    async def test_patrol_recheck_can_close_alert_without_report(self):
        report = AsyncMock()
        findings = attribution_result(status="no_anomaly", anomaly={"state": "NORMAL", "query_id": "q_98765432"})
        result = await run_planner(anomaly=anomaly_payload(), attribution=AsyncMock(return_value=findings), report=report)

        self.assertEqual(result.status, "no_anomaly")
        self.assertTrue(result.anomaly_signal.is_anomaly)
        self.assertEqual(result.attribution, findings)
        report.assert_not_awaited()

    async def test_non_anomalous_signal_stops_without_dispatch(self):
        payload = anomaly_payload(is_anomaly=False, current_value=100.0, change_pct=0.0, score=-0.5)
        query, attribution, report, route = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
        result = await run_planner(anomaly=payload, query=query, attribution=attribution, report=report, route=route)

        self.assertEqual(result.status, "skipped")
        query.assert_not_awaited()
        attribution.assert_not_awaited()
        report.assert_not_awaited()
        route.assert_not_awaited()

    async def test_invalid_attribution_window_or_immature_metric_stops_before_dispatch(self):
        for route in (
            attribution_route(start=END),
            attribution_route(start=date(2026, 11, 20), end=date(2026, 11, 27)),
            attribution_route(metric="returned_gmv"),
            attribution_route(baseline_start=date(2026, 10, 22), baseline_end=START),
        ):
            with self.subTest(decision=route.return_value):
                attribution = AsyncMock()
                result = await run_planner(ATTRIBUTION_QUESTION, attribution=attribution, route=route)

                self.assertIn(result.status, {"needs_clarification", "unsupported", "error"})
                self.assertEqual(result.query_ids, [])
                attribution.assert_not_awaited()

    async def test_invalid_scanner_payload_stops_before_any_backend(self):
        for payload in (
            anomaly_payload(query_id=""),
            anomaly_payload(end="2026-11-30"),
            anomaly_payload(metric="net_gmv"),
        ):
            with self.subTest(payload=payload):
                query, attribution, route = AsyncMock(), AsyncMock(), AsyncMock()
                result = await run_planner(anomaly=payload, query=query, attribution=attribution, route=route)

                self.assertIn(result.status, {"needs_clarification", "unsupported", "error"})
                query.assert_not_awaited()
                attribution.assert_not_awaited()
                route.assert_not_awaited()

    async def test_report_failure_preserves_the_completed_attribution(self):
        findings = attribution_result(status="inconclusive", limitations=["Thin evidence"])
        result = await run_planner(
            ATTRIBUTION_QUESTION,
            attribution=AsyncMock(return_value=findings),
            report=AsyncMock(side_effect=OSError("Temporary report service failure")),
            route=attribution_route(),
        )

        self.assertEqual(result.status, "error")
        self.assertEqual(result.stage, "report")
        self.assertEqual(result.attribution, findings)
        self.assertEqual(result.query_ids, findings.query_ids)
        self.assertIsNone(result.report)

    async def test_attribution_opt_out_returns_findings_without_report(self):
        findings = attribution_result()
        report = AsyncMock()
        result = await run_planner(
            f"{ATTRIBUTION_QUESTION} 不用生成报告。",
            attribution=AsyncMock(return_value=findings),
            report=report,
            route=attribution_route(report_declined=True),
        )

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.attribution, findings)
        self.assertEqual(result.query_ids, findings.query_ids)
        self.assertIsNone(result.report)
        report.assert_not_awaited()

    async def test_incomplete_attribution_evidence_cannot_reach_report(self):
        for status, expected in (("ok", "error"), ("inconclusive", "inconclusive"), ("unsupported", "unsupported")):
            with self.subTest(status=status):
                findings = attribution_result(status=status, anomaly={})
                report = AsyncMock()
                result = await run_planner(
                    ATTRIBUTION_QUESTION,
                    attribution=AsyncMock(return_value=findings),
                    report=report,
                    route=attribution_route(),
                )

                self.assertEqual(result.status, expected)
                self.assertEqual(result.stage, "attribution")
                self.assertLessEqual(set(result.query_ids), set(findings.query_ids))
                report.assert_not_awaited()
