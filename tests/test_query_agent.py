import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, call, patch

from httpx import Request, Response
from openai import APITimeoutError, RateLimitError

from agent.query_agent.query import QueryPlan, _answer_question, _tool_payload, run_query


ROOT = Path(__file__).resolve().parents[1]
METRICS_ENV = {
    "METRICS_DATA_DIR": str(ROOT / "data" / "business-records" / "generated"),
    "METRIC_REGISTRY_PATH": str(ROOT / "data" / "metric_registry.json"),
}
QUESTION = "Which product categories had the most paid GMV from November 19 to 25, 2026?"
SQL = """SELECT p.category, SUM(oi.sale_price) AS paid_gmv
FROM order_items oi
JOIN orders o ON oi.order_id = o.order_id
JOIN products p ON oi.product_id = p.id
WHERE o.status <> 'Cancelled'
  AND o.created_at >= TIMESTAMP '2026-11-19'
  AND o.created_at < TIMESTAMP '2026-11-26'
GROUP BY p.category
ORDER BY paid_gmv DESC, p.category"""
DETAIL_SQL = "SELECT category FROM products"


def query_plan(sql=SQL):
    return QueryPlan(status="query", sql=sql, message="")


def result_payload(query_id="query_1", *, truncated=False):
    return {
        "query_id": query_id,
        "columns": ["category", "paid_gmv"],
        "rows": [["Jeans", 450.5], ["Swim", 230.0]],
        "row_count": 2,
        "truncated": truncated,
    }


class QueryAgentTests(IsolatedAsyncioTestCase):
    async def test_transient_vertex_failures_wait_before_retrying(self):
        request = Request("POST", "https://example.test")
        throttled = RateLimitError("Rate limited", response=Response(429, request=request), body=None)
        make_plan = AsyncMock(side_effect=[throttled, APITimeoutError(request), query_plan()])
        execute_sql = AsyncMock(return_value=result_payload())

        with patch("agent.query_agent.query.asyncio.sleep", new_callable=AsyncMock) as sleep:
            answer = await _answer_question(QUESTION, make_plan, execute_sql)

        self.assertEqual(answer.status, "ok")
        self.assertEqual(sleep.await_args_list, [call(1), call(2)])
        execute_sql.assert_awaited_once_with(SQL)

    async def test_returns_the_executed_sql_and_tool_result(self):
        make_plan = AsyncMock(return_value=query_plan(SQL))
        payload = result_payload()
        execute_sql = AsyncMock(return_value=payload)

        answer = await _answer_question(QUESTION, make_plan, execute_sql)

        execute_sql.assert_awaited_once_with(SQL)
        self.assertEqual(answer.status, "ok")
        self.assertEqual(answer.sql, SQL)
        self.assertEqual(answer.query_id, payload["query_id"])
        self.assertEqual(answer.columns, payload["columns"])
        self.assertEqual(answer.rows, payload["rows"])
        self.assertEqual(answer.row_count, payload["row_count"])
        self.assertFalse(answer.truncated)

    async def test_empty_rows_are_a_successful_query(self):
        payload = {**result_payload(), "rows": [], "row_count": 0}
        make_plan = AsyncMock(return_value=query_plan())
        execute_sql = AsyncMock(return_value=payload)

        answer = await _answer_question(QUESTION, make_plan, execute_sql)

        self.assertEqual(answer.status, "ok")
        self.assertEqual(answer.query_id, payload["query_id"])
        self.assertEqual(answer.rows, [])
        self.assertEqual(answer.row_count, 0)

    async def test_malformed_evidence_is_rejected(self):
        payload = {**result_payload(), "rows": [["Jeans"], ["Swim"]]}
        make_plan = AsyncMock(return_value=query_plan())
        execute_sql = AsyncMock(return_value=payload)

        answer = await _answer_question(QUESTION, make_plan, execute_sql)

        self.assertEqual(answer.status, "error")
        self.assertFalse(answer.query_id)
        self.assertEqual(answer.rows, [])

    async def test_duplicate_column_names_are_repaired_before_reporting(self):
        ambiguous_sql = "SELECT p.category AS value, COUNT(*) AS Value FROM products p GROUP BY 1"
        fixed_sql = "SELECT p.category AS category, COUNT(*) AS product_count FROM products p GROUP BY 1"
        duplicate = {**result_payload("query_ambiguous"), "columns": ["value", "Value"]}
        fixed = {**result_payload("query_fixed"), "columns": ["category", "product_count"]}
        make_plan = AsyncMock(side_effect=[query_plan(ambiguous_sql), query_plan(fixed_sql)])
        execute_sql = AsyncMock(side_effect=[duplicate, fixed])

        answer = await _answer_question("Count products by category.", make_plan, execute_sql)

        self.assertEqual(answer.status, "ok")
        self.assertEqual(answer.query_id, "query_fixed")
        self.assertEqual(answer.sql, fixed_sql)
        self.assertEqual(answer.columns, ["category", "product_count"])
        self.assertIn("distinct, nonempty alias", make_plan.await_args.args[1][0])

    async def test_mcp_transport_failure_is_not_given_to_the_planner_as_a_sql_error(self):
        make_plan = AsyncMock(return_value=query_plan())
        execute_sql = AsyncMock(side_effect=ConnectionError("Metrics MCP subprocess exited"))

        answer = await _answer_question(QUESTION, make_plan, execute_sql)

        self.assertEqual(answer.status, "error")
        self.assertFalse(answer.query_id)
        make_plan.assert_awaited_once()
        execute_sql.assert_awaited_once()

    async def test_sql_error_is_given_to_the_planner_for_a_revision(self):
        original_sql = "SELECT product_category FROM products"
        fixed_sql = "SELECT category FROM products"
        failure = "Column product_category does not exist."
        feedback_history = []

        async def make_plan(question, feedback):
            self.assertEqual(question, QUESTION)
            feedback_history.append(list(feedback))
            return query_plan(original_sql if len(feedback_history) == 1 else fixed_sql)

        execute_sql = AsyncMock(side_effect=[{"error": failure}, result_payload()])

        answer = await _answer_question(QUESTION, make_plan, execute_sql)

        self.assertEqual(answer.status, "ok")
        self.assertEqual(answer.sql, fixed_sql)
        self.assertEqual(feedback_history[0], [])
        self.assertIn(failure, " ".join(feedback_history[1]))
        self.assertEqual([call.args[0] for call in execute_sql.await_args_list], [original_sql, fixed_sql])

    async def test_truncated_query_can_be_replaced_by_a_complete_result(self):
        make_plan = AsyncMock(side_effect=[query_plan(DETAIL_SQL), query_plan()])
        execute_sql = AsyncMock(
            side_effect=[
                result_payload("query_partial", truncated=True),
                result_payload("query_complete"),
            ]
        )

        answer = await _answer_question(QUESTION, make_plan, execute_sql)

        self.assertEqual(answer.status, "ok")
        self.assertEqual(answer.sql, SQL)
        self.assertEqual(answer.query_id, "query_complete")
        self.assertFalse(answer.truncated)

    async def test_preserves_truncated_result_when_refinement_fails(self):
        extra_sql = "SELECT category, COUNT(*) FROM products GROUP BY category"
        make_plan = AsyncMock(side_effect=[query_plan(DETAIL_SQL), query_plan(), query_plan(extra_sql)])
        partial_payload = {
            "query_id": "query_partial",
            "columns": ["category"],
            "rows": [["Jeans"], ["Swim"]],
            "row_count": 2,
            "truncated": True,
        }
        execute_sql = AsyncMock(
            side_effect=[partial_payload, {"error": "Query timed out."}, {"error": "Query timed out."}]
        )

        answer = await _answer_question(QUESTION, make_plan, execute_sql)

        self.assertEqual(answer.status, "partial")
        self.assertEqual(answer.sql, DETAIL_SQL)
        self.assertEqual(answer.query_id, partial_payload["query_id"])
        self.assertEqual(answer.rows, partial_payload["rows"])
        self.assertTrue(answer.truncated)

    async def test_repeated_sql_is_not_executed_again(self):
        make_plan = AsyncMock(return_value=query_plan(f"  {SQL}  "))
        execute_sql = AsyncMock(return_value={"error": "Query timed out."})

        answer = await _answer_question(QUESTION, make_plan, execute_sql)

        self.assertEqual(answer.status, "error")
        self.assertLessEqual(make_plan.await_count, 3)
        self.assertEqual(execute_sql.await_count, 1)
        self.assertFalse(answer.query_id)

    async def test_distinct_failed_queries_stop_after_three_attempts(self):
        def revised_plan(*_):
            return query_plan(f"{SQL} LIMIT {make_plan.await_count}")

        make_plan = AsyncMock(side_effect=revised_plan)
        execute_sql = AsyncMock(return_value={"error": "Query timed out."})

        answer = await _answer_question(QUESTION, make_plan, execute_sql)

        self.assertEqual(answer.status, "error")
        self.assertEqual(make_plan.await_count, 3)
        self.assertEqual(execute_sql.await_count, 3)
        self.assertFalse(answer.query_id)

    async def test_clarification_and_unsupported_plans_do_not_query(self):
        for status, message in (
            ("needs_clarification", "What date range should I use?"),
            ("unsupported", "The dataset does not contain marketing campaign budgets."),
        ):
            with self.subTest(status=status):
                make_plan = AsyncMock(return_value=QueryPlan(status=status, sql="", message=message))
                execute_sql = AsyncMock()

                answer = await _answer_question(QUESTION, make_plan, execute_sql)

                execute_sql.assert_not_awaited()
                self.assertEqual(answer.status, status)
                self.assertEqual(answer.message, message)
                self.assertFalse(answer.query_id)

    async def test_empty_question_never_calls_planner_or_sql(self):
        make_plan = AsyncMock()
        execute_sql = AsyncMock()

        answer = await _answer_question("   ", make_plan, execute_sql)

        make_plan.assert_not_awaited()
        execute_sql.assert_not_awaited()
        self.assertEqual(answer.status, "needs_clarification")


class QueryAgentIntegrationTests(TestCase):
    def test_run_query_executes_through_the_real_metrics_mcp_subprocess(self):
        sql = f"{SQL}\nLIMIT 5"

        async def plan_with_real_metric(agent, *_args, **_kwargs):
            self.assertEqual(agent.model.model, "vertex_ai/gemini-3.5-flash")
            metric = await agent.mcp_servers[0].call_tool("get_metric", {"metric": "paid_gmv"})
            self.assertEqual(_tool_payload(metric)["name"], "paid_gmv")
            return SimpleNamespace(final_output_as=lambda *_args, **_kwargs: query_plan(sql))

        with (
            patch.dict(os.environ, {**METRICS_ENV, "LITELLM_LOCAL_MODEL_COST_MAP": "True"}),
            patch("agent.query_agent.query.Runner.run", side_effect=plan_with_real_metric) as runner,
        ):
            answer = asyncio.run(run_query(QUESTION))

        runner.assert_awaited_once()
        self.assertEqual(answer.status, "ok", answer.message)
        self.assertEqual(answer.sql, sql)
        self.assertRegex(answer.query_id, r"^q_[0-9a-f]+$")
        self.assertEqual(answer.columns, ["category", "paid_gmv"])
        self.assertEqual(answer.row_count, 5)
        self.assertEqual(len(answer.rows), 5)
        self.assertFalse(answer.truncated)

    def test_filtered_query_matches_registry_and_supplies_report_evidence(self):
        question = "Report paid GMV by browser for Organic sessions from November 19 to 25, 2026."
        standard_rows = []

        async def plan_using_registry(agent, *_args, **_kwargs):
            server = agent.mcp_servers[0]
            metric = _tool_payload(await server.call_tool("get_metric", {"metric": "paid_gmv"}))
            dimensions = {dim["name"]: dim for dim in metric["dimensions"]}
            browser = dimensions["browser"]
            channel = dimensions["session_channel"]
            self.assertEqual(browser["join_keys"], channel["join_keys"])
            comparison = _tool_payload(await server.call_tool("query_metric", {
                "metric": "paid_gmv",
                "start": "2026-11-19",
                "end": "2026-11-26",
                "dimension": "browser",
                "filters": {"session_channel": ["Organic"]},
            }))
            standard_rows.extend(comparison["rows"])
            sql = metric["sql"].format(
                start="2026-11-19", end="2026-11-26", analysis_end=metric["analysis_end"],
                dimension=f"{browser['column']} AS browser,", joins=browser["join"],
                filters=f"AND {channel['column']} = 'Organic'", group_by="GROUP BY 1",
            ).replace("AS value", "AS paid_gmv")
            return SimpleNamespace(final_output_as=lambda *_args, **_kwargs: query_plan(sql))

        with (
            patch.dict(os.environ, {**METRICS_ENV, "LITELLM_LOCAL_MODEL_COST_MAP": "True"}),
            patch("agent.query_agent.query.Runner.run", side_effect=plan_using_registry),
        ):
            answer = asyncio.run(run_query(question))
            from agent.critic_agent.critic import audit_numbers
            from agent.report_agent.report_agent import check_input
            from agent.report_agent.validate import data_blocks

        self.assertEqual(answer.status, "ok", answer.message)
        self.assertEqual(answer.sql.count("JOIN order_item_sessions"), 1)
        self.assertEqual(answer.columns, ["browser", "paid_gmv"])
        self.assertGreater(answer.row_count, 1)
        actual = dict(answer.rows)
        expected = {row["dimension_value"]: row["value"] for row in standard_rows}
        self.assertEqual(actual.keys(), expected.keys())
        for browser, value in expected.items():
            self.assertAlmostEqual(actual[browser], value, delta=1e-6)

        report_input = check_input({
            "request_id": "req_query_test", "trigger": "user", "user_question": question,
            "results": [{"source": "query", "result_id": answer.query_id,
                         "question": question, **answer.model_dump(mode="json")}],
        })
        table = data_blocks(report_input)[(answer.query_id, "table", None)]
        self.assertEqual(table["query_ids"], [answer.query_id])
        self.assertEqual(table["records"][0], dict(zip(answer.columns, answer.rows[0])))
        value = answer.rows[0][1]
        statement = {"numbers": [{"value": value, "display": str(value), "query_id": answer.query_id}]}
        counts, issues = audit_numbers({"overview": {"key_takeaways": [statement]},
                                        "sections": [], "recommendations": []}, report_input)
        self.assertEqual(issues, [])
        self.assertEqual(counts["in_query_log"], 1)


class MetricsCutoffTests(TestCase):
    def test_analysis_views_use_utc_cutoff_and_date_items_by_their_order(self):
        script = """
import json

from MCP.metrics.db import get_connection
from MCP.metrics.get_metric import ANALYSIS_END

with get_connection() as connection:
    cutoff = f"{ANALYSIS_END} 00:00:00+00"
    orders_after = connection.execute(
        "SELECT COUNT(*) FROM orders WHERE created_at >= CAST(? AS TIMESTAMPTZ)",
        [cutoff],
    ).fetchone()[0]
    items_after = connection.execute(
        "SELECT COUNT(*) FROM order_items oi JOIN orders o USING (order_id) "
        "WHERE oi.created_at >= CAST(? AS TIMESTAMPTZ) "
        "AND o.created_at < CAST(? AS TIMESTAMPTZ)",
        [cutoff, cutoff],
    ).fetchone()[0]
    items_without_order = connection.execute(
        "SELECT COUNT(*) FROM order_items oi LEFT JOIN orders o USING (order_id) "
        "WHERE o.order_id IS NULL"
    ).fetchone()[0]
    print(json.dumps([orders_after, items_after, items_without_order]))
"""
        full_orders, full_items, _ = self._run_metrics_check(script, analysis_only=False)
        scoped_orders, scoped_items, scoped_orphans = self._run_metrics_check(script, analysis_only=True)

        self.assertGreater(full_orders, 0)
        self.assertGreater(full_items, 0)
        self.assertEqual(scoped_orders, 0)
        self.assertEqual(scoped_items, full_items)
        self.assertEqual(scoped_orphans, 0)

    def test_scoped_sessions_preserve_registry_conversion_by_browser(self):
        script = """
import json

from MCP.metrics.db import get_connection
from MCP.metrics.get_metric import ANALYSIS_END
from MCP.metrics.query_metric import build_sql

with get_connection() as connection:
    cutoff = f"{ANALYSIS_END} 00:00:00+00"
    rates = dict(connection.execute(
        build_sql("conversion_rate", "2026-11-19", "2026-11-26", dimension="browser")
    ).fetchall())
    late_sessions = connection.execute(
        "SELECT COUNT(*) FROM ("
        "SELECT session_id FROM events GROUP BY session_id "
        "HAVING MIN(created_at) >= CAST(? AS TIMESTAMPTZ))",
        [cutoff],
    ).fetchone()[0]
    print(json.dumps([rates, late_sessions]))
"""
        full_rates, full_late_sessions = self._run_metrics_check(script, analysis_only=False)
        scoped_rates, scoped_late_sessions = self._run_metrics_check(script, analysis_only=True)

        self.assertIn("Safari", full_rates)
        self.assertGreater(full_late_sessions, 0)
        self.assertEqual(scoped_late_sessions, 0)
        self.assertEqual(scoped_rates, full_rates)

    def _run_metrics_check(self, script, *, analysis_only):
        result = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=ROOT,
            env={
                **os.environ,
                **METRICS_ENV,
                "METRICS_ANALYSIS_ONLY": "1" if analysis_only else "0",
            },
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)
