import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from agent.memory_feature.memory import _Rewrite, contextualize, needs_chat_history, pick_past, refers_to_past
from agent.memory_feature.memory_store import FileStore, Turn
from agent.planner_agent.planner import RouteDecision, run_planner
from agent.planner_agent.planner_routing import SplitDecision
from agent.query_agent.query import QueryResult

METRICS = {"paid_gmv": "Paid GMV", "net_gmv": "Net GMV", "orders": "Orders"}
NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)


def turn(request_id, question, *, chat_id="c1", user_id="u1", minutes=0, **fields):
    return Turn(user_id=user_id, chat_id=chat_id, request_id=request_id, question=question,
                interpreted_question=question, created_at=NOW + timedelta(minutes=minutes),
                **{"status": "ok", "intent": "query", **fields})


def model_output(**fields):
    rewrite = _Rewrite(**{"standalone": False, "question": "", "used": [], "clarification": "", **fields})
    return SimpleNamespace(final_output_as=lambda *_args, **_kwargs: rewrite,
                           context_wrapper=SimpleNamespace(usage=None))


class MemoryTestCase(IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = FileStore(Path(self.tmp.name) / "memory.jsonl")

    def tearDown(self):
        self.tmp.cleanup()


class FileStoreTests(MemoryTestCase):
    async def test_chat_and_user_reads_are_scoped_and_newest_first(self):
        for item in (turn("r1", "a", minutes=1), turn("r2", "b", minutes=2), turn("r3", "c", chat_id="c2", minutes=3),
                     turn("r4", "d", user_id="u2", minutes=4)):
            await self.store.add(item)

        self.assertEqual([t.request_id for t in await self.store.chat_turns("u1", "c1", 5)], ["r2", "r1"])
        self.assertEqual([t.request_id for t in await self.store.user_turns("u1", 5)], ["r3", "r2", "r1"])
        self.assertEqual([t.request_id for t in await self.store.chat_turns("u1", "c1", 1)], ["r2"])

    async def test_delete_forgets_one_chat_or_all_of_one_users_turns(self):
        for item in (turn("r1", "a"), turn("r2", "b", chat_id="c2"), turn("r3", "c", chat_id="c3"),
                     turn("r4", "d", user_id="u2")):
            await self.store.add(item)

        self.assertEqual(await self.store.delete_turns("u1", "c1"), 1)
        self.assertEqual(sorted(t.request_id for t in await self.store.user_turns("u1", 5)), ["r2", "r3"])
        self.assertEqual(await self.store.delete_turns("u1"), 2)
        self.assertEqual(await self.store.user_turns("u1", 5), [])
        self.assertEqual([t.request_id for t in await self.store.user_turns("u2", 5)], ["r4"])

    async def test_expired_turns_are_ignored(self):
        await self.store.add(turn("old", "a", expire_at=datetime.now(timezone.utc) - timedelta(days=1)))
        self.assertEqual(await self.store.user_turns("u1", 5), [])


class RuleTests(IsolatedAsyncioTestCase):
    async def test_follow_ups_need_chat_history_and_complete_questions_do_not(self):
        latest = turn("r1", "上周 GMV 是多少？")
        for question in ("为什么下降了？", "那订单量呢？", "10 月的呢？", "What about orders?", "Why did it drop?"):
            with self.subTest(question=question):
                self.assertTrue(needs_chat_history(question, latest, METRICS))
        for question in ("2026年10月订单量最高的 5 个品类是什么？", "上周订单量是多少？",
                         "Top 5 categories by paid GMV last week?"):
            with self.subTest(question=question):
                self.assertFalse(needs_chat_history(question, latest, METRICS))

    async def test_an_answer_to_a_clarifying_question_always_uses_the_chat(self):
        latest = turn("r1", "上周为什么下降了？", status="needs_clarification",
                      message="Which metric should I investigate first?")
        self.assertTrue(needs_chat_history("2026年11月16日至22日的支付 GMV", latest, METRICS))

    async def test_references_to_earlier_analyses(self):
        for question in ("上次那个 GMV 归因，换成订单量看看", "Use the same period as last time for orders"):
            self.assertTrue(refers_to_past(question))
        self.assertFalse(refers_to_past("上周 GMV 是多少？"))

    async def test_past_candidates_match_metric_and_intent(self):
        turns = [turn("q", "上周订单量是多少？", metrics=["orders"]),
                 turn("a1", "上周 GMV 为什么下降？", intent="attribution", metrics=["paid_gmv"]),
                 turn("q2", "上周 GMV 是多少？", metrics=["paid_gmv"]),
                 turn("err", "GMV 为什么下降？", intent="attribution", metrics=["paid_gmv"], status="error")]
        self.assertEqual([t.request_id for t in pick_past("上次 GMV 为什么下降的分析", turns, METRICS)], ["a1"])


class ContextualizeTests(MemoryTestCase):
    async def contextualize(self, question):
        return await contextualize(question, user_id="u1", chat_id="c1", store=self.store, metrics=METRICS)

    async def test_no_history_or_a_complete_question_skips_the_model(self):
        with patch("agent.memory_feature.memory.Runner.run", new_callable=AsyncMock) as runner:
            first = await self.contextualize("为什么下降了？")
            await self.store.add(turn("r1", "上周 GMV 是多少？"))
            complete = await self.contextualize("2026年10月订单量最高的 5 个品类是什么？")
        self.assertEqual((first.question, first.rewritten), ("为什么下降了？", False))
        self.assertEqual((complete.question, complete.rewritten), ("2026年10月订单量最高的 5 个品类是什么？", False))
        runner.assert_not_awaited()

    async def test_follow_up_is_rewritten_with_the_turns_it_used(self):
        await self.store.add(turn("r1", "上周 GMV 是多少？", metrics=["paid_gmv"]))
        output = model_output(question="上周 GMV 为什么下降了？", used=["r1", "made_up"])
        with patch("agent.memory_feature.memory.Runner.run", new_callable=AsyncMock, return_value=output) as runner:
            context = await self.contextualize("为什么下降了？")
        self.assertEqual((context.question, context.rewritten, context.used), ("上周 GMV 为什么下降了？", True, ["r1"]))
        self.assertIn("上周 GMV 是多少？", runner.await_args.args[1])

    async def test_standalone_answer_keeps_the_original_wording(self):
        await self.store.add(turn("r1", "上周 GMV 是多少？"))
        output = model_output(standalone=True, question="What are the top inventory items?")
        with patch("agent.memory_feature.memory.Runner.run", new_callable=AsyncMock, return_value=output):
            context = await self.contextualize("库存最多的 5 个商品是什么？")
        self.assertEqual((context.question, context.rewritten), ("库存最多的 5 个商品是什么？", False))

    async def test_ambiguous_reference_asks_which_analysis(self):
        await self.store.add(turn("a1", "上周 GMV 为什么下降？", chat_id="old", intent="attribution", metrics=["paid_gmv"]))
        await self.store.add(turn("a2", "10 月 GMV 为什么下降？", chat_id="old", intent="attribution", metrics=["paid_gmv"]))
        output = model_output(clarification="Which earlier analysis do you mean?")
        with patch("agent.memory_feature.memory.Runner.run", new_callable=AsyncMock, return_value=output):
            context = await self.contextualize("上次 GMV 为什么下降的分析，换成订单量")
        self.assertEqual(context.clarification, "Which earlier analysis do you mean?")

    async def test_model_failure_falls_back_to_the_question_as_asked(self):
        await self.store.add(turn("r1", "上周 GMV 是多少？"))
        with patch("agent.memory_feature.memory.Runner.run", new_callable=AsyncMock, side_effect=OSError("down")):
            context = await self.contextualize("为什么下降了？")
        self.assertEqual((context.question, context.rewritten), ("为什么下降了？", False))


class PlannerMemoryTests(MemoryTestCase):
    def handlers(self):
        query = AsyncMock(return_value=QueryResult(status="ok", sql="SELECT 1 AS paid_gmv", query_id="q_1",
                                                   columns=["paid_gmv"], rows=[[1.0]], row_count=1))
        route = AsyncMock(return_value=RouteDecision(intent="query"))
        split = AsyncMock(side_effect=lambda question: SplitDecision(parts=[question]))
        return dict(query=query, route=route, split=split, memory=self.store)

    async def test_follow_up_runs_the_rewritten_question_and_both_turns_are_saved(self):
        handlers = self.handlers()
        first = await run_planner("上周 GMV 是多少？", chat_id="c1", user_id="u1", **handlers)
        output = model_output(question="上周订单量是多少？", used=[first.request_id])
        with patch("agent.memory_feature.memory.Runner.run", new_callable=AsyncMock, return_value=output):
            second = await run_planner("那订单量呢？", chat_id="c1", user_id="u1", **handlers)

        self.assertIsNone(first.interpreted_question)
        self.assertEqual((second.question, second.interpreted_question), ("那订单量呢？", "上周订单量是多少？"))
        self.assertEqual(second.memory_used, [first.request_id])
        self.assertEqual(handlers["route"].await_args.args[0], "上周订单量是多少？")
        handlers["query"].assert_awaited_with("上周订单量是多少？")
        saved = await self.store.chat_turns("u1", "c1", 5)
        self.assertEqual([t.request_id for t in saved], [second.request_id, first.request_id])
        self.assertEqual(saved[0].interpreted_question, "上周订单量是多少？")
        self.assertIn("paid_gmv", saved[1].metrics)

    async def test_memory_clarification_stops_before_routing(self):
        handlers = self.handlers()
        await self.store.add(turn("a1", "上周 GMV 为什么下降？", chat_id="old", intent="attribution", metrics=["paid_gmv"]))
        output = model_output(clarification="Which earlier analysis do you mean?")
        with patch("agent.memory_feature.memory.Runner.run", new_callable=AsyncMock, return_value=output):
            result = await run_planner("上次那个分析换成订单量", chat_id="c1", user_id="u1", **handlers)
        self.assertEqual((result.status, result.stage), ("needs_clarification", "memory"))
        handlers["route"].assert_not_awaited()

    async def test_without_chat_id_memory_is_neither_read_nor_written(self):
        handlers = self.handlers()
        await run_planner("上周 GMV 是多少？", **handlers)
        self.assertEqual(await self.store.user_turns("local", 5), [])

    async def test_attribution_turn_records_metric_and_period(self):
        from agent.attribution_agent import AttributionResult, Period

        start, end = date(2026, 11, 16), date(2026, 11, 23)
        findings = AttributionResult(question="q", metric="paid_gmv", current_period=Period(start=start, end=end),
                                     status="inconclusive", anomaly={"state": "NORMAL", "query_id": "q_9"},
                                     query_ids=["q_9"])
        handlers = self.handlers()
        handlers["route"] = AsyncMock(return_value=RouteDecision(intent="attribution", metric="paid_gmv", start=start,
                                                                 end=end, report_declined=True))
        await run_planner("2026-11-16 那周 GMV 为什么下降？不用报告", chat_id="c1", user_id="u1",
                          attribution=AsyncMock(return_value=findings), **handlers)
        saved = (await self.store.chat_turns("u1", "c1", 1))[0]
        self.assertEqual((saved.intent, saved.metrics), ("attribution", ["paid_gmv"]))
        self.assertEqual(saved.periods, [{"start": "2026-11-16", "end": "2026-11-23"}])
