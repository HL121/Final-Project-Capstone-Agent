from datetime import date
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from agent.planner_agent.planner_routing import RouteDecision, _ModelDecision, _ModelSplit, route_question, split_question


ANALYSIS_END = date(2026, 11, 26)
METRICS = {"paid_gmv": "Paid GMV", "net_gmv": "Net GMV", "orders": "Orders"}


class PlannerRoutingTests(IsolatedAsyncioTestCase):
    async def test_quantitative_decline_routes_to_query(self):
        with patch("agent.planner_agent.planner_routing._route_with_vertex", new_callable=AsyncMock) as fallback:
            result = await route_question(
                "上周 GMV 下降了多少？请做成一份报告。", analysis_end=ANALYSIS_END, metrics=METRICS,
            )
        self.assertEqual(result.intent, "query")
        self.assertTrue(result.report_requested)
        fallback.assert_not_awaited()

    async def test_top_categories_can_route_without_a_model_call(self):
        with patch("agent.planner_agent.planner_routing._route_with_vertex", new_callable=AsyncMock) as fallback:
            result = await route_question(
                "最近 7 天，支付 GMV 最高的 5 个品类是什么？", analysis_end=ANALYSIS_END, metrics=METRICS,
            )
        self.assertEqual(result.intent, "query")
        fallback.assert_not_awaited()

    async def test_explicitly_declining_report_keeps_a_plain_query(self):
        result = await route_question(
            "上周 GMV 是多少？只给数据，不用报告。", analysis_end=ANALYSIS_END, metrics=METRICS,
        )
        self.assertEqual(result.intent, "query")
        self.assertFalse(result.report_requested)

    async def test_causal_report_routes_to_attribution_using_the_snapshot_week(self):
        result = await route_question(
            "Why did net GMV drop last week? Make a report.", analysis_end=ANALYSIS_END, metrics=METRICS,
        )
        self.assertEqual(result.intent, "attribution")
        self.assertEqual(result.metric, "net_gmv")
        self.assertEqual((result.start, result.end), (date(2026, 11, 16), date(2026, 11, 23)))
        self.assertTrue(result.report_requested)

    async def test_causal_question_can_decline_the_default_report(self):
        result = await route_question(
            "为什么上周 GMV 跌了？不用报告。", analysis_end=ANALYSIS_END, metrics=METRICS,
        )
        self.assertEqual(result.intent, "attribution")
        self.assertTrue(result.report_declined)

    async def test_explicit_chinese_dates_include_the_end_day(self):
        result = await route_question(
            "2026年11月19日至21日，GMV 为什么下跌？", analysis_end=ANALYSIS_END, metrics=METRICS,
        )
        self.assertEqual(result.intent, "attribution")
        self.assertEqual(result.metric, "paid_gmv")
        self.assertEqual((result.start, result.end), (date(2026, 11, 19), date(2026, 11, 22)))

    async def test_rolling_days_use_the_cutoff_and_preserve_requested_length(self):
        for question in ("最近三天 GMV 为什么下降？", "Why did GMV drop over the last 3 days?"):
            with self.subTest(question=question):
                with patch("agent.planner_agent.planner_routing._route_with_vertex", new_callable=AsyncMock) as fallback:
                    result = await route_question(question, analysis_end=ANALYSIS_END, metrics=METRICS)
                self.assertEqual(result.intent, "attribution")
                self.assertEqual((result.start, result.end), (date(2026, 11, 23), date(2026, 11, 26)))
                fallback.assert_not_awaited()

    async def test_user_asked_attribution_requires_a_period(self):
        with patch("agent.planner_agent.planner_routing._route_with_vertex", new_callable=AsyncMock) as fallback:
            result = await route_question("为什么 GMV 下跌了？", analysis_end=ANALYSIS_END, metrics=METRICS)
        self.assertEqual(result.intent, "needs_clarification")
        fallback.assert_not_awaited()

    async def test_prior_four_weeks_total_is_not_the_default_baseline(self):
        result = await route_question(
            "上周 GMV 相比过去四周总额为什么下降？", analysis_end=ANALYSIS_END, metrics=METRICS,
        )
        self.assertEqual(result.intent, "needs_clarification")

    async def test_factor_questions_route_to_attribution_in_both_languages(self):
        for question in (
            "哪些因素导致上周 GMV 下降？",
            "Which factors contributed to the drop in GMV last week?",
        ):
            with self.subTest(question=question):
                result = await route_question(question, analysis_end=ANALYSIS_END, metrics=METRICS)
                self.assertEqual(result.intent, "attribution")
                self.assertEqual(result.metric, "paid_gmv")

    async def test_single_relative_day_stays_a_day(self):
        for question in ("上周一 GMV 为什么下降？", "Why did GMV drop on Monday last week?"):
            with self.subTest(question=question):
                with patch("agent.planner_agent.planner_routing._route_with_vertex", new_callable=AsyncMock) as fallback:
                    result = await route_question(question, analysis_end=ANALYSIS_END, metrics=METRICS)
                self.assertEqual(result.intent, "attribution")
                self.assertEqual((result.start, result.end), (date(2026, 11, 16), date(2026, 11, 17)))
                fallback.assert_not_awaited()

    async def test_single_absolute_day_stays_a_day(self):
        for question in ("2026年11月19日 GMV 为什么下降？", "Why did GMV drop on 2026-11-19?"):
            with self.subTest(question=question):
                with patch("agent.planner_agent.planner_routing._route_with_vertex", new_callable=AsyncMock) as fallback:
                    result = await route_question(question, analysis_end=ANALYSIS_END, metrics=METRICS)
                self.assertEqual(result.intent, "attribution")
                self.assertEqual((result.start, result.end), (date(2026, 11, 19), date(2026, 11, 20)))
                fallback.assert_not_awaited()

    async def test_week_of_a_date_is_a_whole_week(self):
        cases = (
            ("Why did GMV change in the week of 2026-10-05?", date(2026, 10, 5), date(2026, 10, 12)),
            ("Why did GMV drop in the week of 2026-10-08?", date(2026, 10, 5), date(2026, 10, 12)),
            ("Why did GMV drop in the week starting 2026-10-08?", date(2026, 10, 8), date(2026, 10, 15)),
            ("Why did GMV drop in the week beginning on 2026-10-05?", date(2026, 10, 5), date(2026, 10, 12)),
        )
        for question, start, end in cases:
            with self.subTest(question=question):
                with patch("agent.planner_agent.planner_routing._route_with_vertex", new_callable=AsyncMock) as fallback:
                    result = await route_question(question, analysis_end=ANALYSIS_END, metrics=METRICS)
                self.assertEqual(result.intent, "attribution")
                self.assertEqual((result.start, result.end), (start, end))
                fallback.assert_not_awaited()

    async def test_explicit_historical_period_is_sent_with_target(self):
        questions = (
            "2026年11月19日至21日相比2026年11月12日至14日，为什么 GMV 下降？",
            "Why did GMV drop from 2026-11-19 to 2026-11-21 versus 2026-11-12 to 2026-11-14?",
        )
        for question in questions:
            with self.subTest(question=question):
                with patch("agent.planner_agent.planner_routing._route_with_vertex", new_callable=AsyncMock) as fallback:
                    result = await route_question(question, analysis_end=ANALYSIS_END, metrics=METRICS)
                self.assertEqual(result.intent, "attribution")
                self.assertEqual((result.start, result.end), (date(2026, 11, 19), date(2026, 11, 22)))
                self.assertEqual((result.baseline_start, result.baseline_end), (date(2026, 11, 12), date(2026, 11, 15)))
                fallback.assert_not_awaited()

    async def test_model_cannot_omit_a_requested_comparison(self):
        question = "Why did GMV drop on 2026-11-19 compared to the same time in the past?"
        model_decision = _ModelDecision(
            intent="attribution", metric="paid_gmv", start="2026-11-19", end="2026-11-20",
            baseline_start="", baseline_end="", report_requested=False, message="",
        )
        with (
            patch("agent.planner_agent.planner_routing.vertex_model", return_value="test-model"),
            patch("agent.planner_agent.planner_routing.Runner.run", new_callable=AsyncMock) as run,
        ):
            run.return_value = SimpleNamespace(final_output_as=lambda *args, **kwargs: model_decision)
            result = await route_question(question, analysis_end=ANALYSIS_END, metrics=METRICS)
        self.assertEqual(result.intent, "needs_clarification")
        self.assertIn("historical dates", result.message)

    async def test_qualified_relative_dates_are_not_replaced_with_snapshot_week(self):
        question = "Why did GMV drop in the last seven days of November 2025?"
        clarification = RouteDecision(intent="needs_clarification", message="Which seven days?")
        with patch("agent.planner_agent.planner_routing._route_with_vertex", new_callable=AsyncMock,
                   return_value=clarification) as fallback:
            result = await route_question(question, analysis_end=ANALYSIS_END, metrics=METRICS)
        self.assertEqual(result.intent, "needs_clarification")
        fallback.assert_awaited_once()

    async def test_partial_and_intraday_ranges_do_not_silently_become_whole_days(self):
        questions = (
            "Why did GMV drop 2026-11-19 through November 21?",
            "Why did GMV drop after 2026-11-19T13:00:00Z?",
        )
        for question in questions:
            with self.subTest(question=question):
                clarification = RouteDecision(intent="needs_clarification")
                with patch("agent.planner_agent.planner_routing._route_with_vertex", new_callable=AsyncMock,
                           return_value=clarification) as fallback:
                    result = await route_question(question, analysis_end=ANALYSIS_END, metrics=METRICS)
                self.assertEqual(result, clarification)
                fallback.assert_awaited_once()

    async def test_fact_words_do_not_fast_route_forecasts_or_unrelated_questions(self):
        for question in ("帮我预测下周 GMV 是多少？", "How many people live in Antarctica?"):
            with self.subTest(question=question):
                unsupported = RouteDecision(intent="unsupported")
                with patch("agent.planner_agent.planner_routing._route_with_vertex", new_callable=AsyncMock,
                           return_value=unsupported) as fallback:
                    result = await route_question(question, analysis_end=ANALYSIS_END, metrics=METRICS)
                self.assertEqual(result.intent, "unsupported")
                fallback.assert_awaited_once()

    async def test_multiple_metrics_request_selects_no_metric_silently(self):
        result = await route_question(
            "上周 GMV 和订单数为什么下跌？", analysis_end=ANALYSIS_END, metrics=METRICS,
        )
        self.assertEqual(result.intent, "needs_clarification")

    async def test_novel_intent_can_use_vertex_with_registry_context(self):
        decision = RouteDecision(intent="query")
        question = "展现我们不同浏览器的购物行为"
        with patch("agent.planner_agent.planner_routing._route_with_vertex", new_callable=AsyncMock, return_value=decision) as fallback:
            result = await route_question(question, analysis_end=ANALYSIS_END, metrics=METRICS)
        self.assertEqual(result, decision)
        fallback.assert_awaited_once()
        self.assertEqual(fallback.await_args.args[:3], (question, ANALYSIS_END, METRICS))

    async def test_single_questions_are_not_sent_to_the_splitter(self):
        for question in (
            "2026年10月12日至14日，为什么支付 GMV 下降？请生成报告。",
            "Why did paid GMV drop last week? Please write a report.",
            "哪些因素导致上周支付 GMV 下降？",
            "上周各渠道的订单量和 GMV 分别是多少？",
            "Last week, why did paid GMV drop?",
        ):
            with self.subTest(question=question):
                with patch("agents.Runner.run", new_callable=AsyncMock) as runner:
                    result = await split_question(question)
                self.assertEqual(result.parts, [question])
                runner.assert_not_awaited()

    async def test_compound_questions_are_split_by_the_model(self):
        parts = ["上周 GMV 是多少？", "上周 GMV 为什么下降了？"]
        output = SimpleNamespace(final_output_as=lambda *_args, **_kwargs: _ModelSplit(parts=parts),
                                 context_wrapper=SimpleNamespace(usage=None))
        for question in (
            "上周 GMV 是多少，为什么下降了？",
            "上周 GMV 是多少？订单量为什么下降？",
            "What was GMV last week and why did it drop?",
            "Why did paid GMV drop last week? Also show the top 5 categories.",
        ):
            with self.subTest(question=question):
                with patch("agents.Runner.run", new_callable=AsyncMock, return_value=output) as runner:
                    result = await split_question(question)
                self.assertEqual(result.parts, parts)
                runner.assert_awaited_once()
