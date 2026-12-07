"""Route user questions through the ChatBI agents.

With a chat_id, the Planner also keeps conversation memory (see agent/memory_feature): follow-ups and
references to earlier analyses are rewritten into standalone questions before routing, and every
finished request is saved as a short summary.
"""

import argparse
import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, Protocol
from uuid import uuid4

from dotenv import load_dotenv
from pydantic import BaseModel, Field, JsonValue, TypeAdapter

from ..attribution_agent import AttributionResult, AttributionTask, Period, run_attribution
from ..attribution_agent.baseline import select_baselines
from ..memory_feature.memory import contextualize
from ..memory_feature.memory_store import MemoryStore, Turn, default_store
from .planner_routing import (
    RouteDecision, SplitDecision, _metric_names, report_preference, route_question, split_question,
)
from ..query_agent.query import PROJECT_ROOT, QueryEvidence, QueryResult, run_query
from ..usage import merge_usage, normalize_usage
from ..vertex import configure_vertex_cli

logger = logging.getLogger(__name__)
Stage = Literal["memory", "router", "query", "attribution", "report"]
Status = Literal["ok", "partial", "needs_clarification", "unsupported", "error", "inconclusive", "no_anomaly"]
DONE = ("ok", "partial", "inconclusive", "no_anomaly")
MAX_PARTS = 3
JsonObject = dict[str, JsonValue]
_report_data = TypeAdapter(JsonObject)


class PlannerResult(BaseModel):
    request_id: str = Field(default_factory=lambda: "plan_" + uuid4().hex[:12])
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    # "compound": the question asked several things; each one is a PlannerResult in parts.
    intent: Literal["query", "attribution", "compound"] | None = None
    status: Status
    stage: Stage
    message: str = ""
    question: str | None = None
    # The standalone question actually run, when memory rewrote a follow-up; None otherwise.
    interpreted_question: str | None = None
    # request_ids of the earlier turns the rewrite used.
    memory_used: list[str] = Field(default_factory=list)
    query: QueryResult | None = None
    attribution_task: AttributionTask | None = None
    attribution: AttributionResult | None = None
    query_ids: list[str] = Field(default_factory=list)
    parts: list["PlannerResult"] = Field(default_factory=list)
    report: JsonObject | None = None
    # Tokens and cost of every model call in this request: per stage and in total.
    usage: dict[str, Any] = Field(default_factory=lambda: {"total": merge_usage([]), "by_stage": {}})


QueryHandler = Callable[[str], Awaitable[QueryResult]]
AttributionHandler = Callable[[AttributionTask], Awaitable[AttributionResult]]
ReportHandler = Callable[[JsonObject], Awaitable[JsonObject]]
SplitHandler = Callable[[str], Awaitable[SplitDecision]]


class RouteHandler(Protocol):
    async def __call__(self, question: str, *, analysis_end: date, metrics: dict[str, str]) -> RouteDecision: ...


@dataclass
class _Agents:
    route: RouteHandler
    query: QueryHandler
    attribution: AttributionHandler
    metrics: dict[str, str]
    analysis_end: date


def _state(result: PlannerResult, status: Status, stage: Stage, message: str = "") -> PlannerResult:
    result.status = status
    result.stage = stage
    result.message = message
    return result


def _record_usage(result: PlannerResult, stage: Stage, usage: dict | None) -> None:
    usage = normalize_usage(usage)
    if not usage:
        return
    earlier = result.usage["by_stage"].get(stage)
    result.usage["by_stage"][stage] = merge_usage([earlier, usage]) if earlier else usage
    result.usage["total"] = merge_usage(list(result.usage["by_stage"].values()))


def _asked(result: PlannerResult) -> str:
    """The question the agents work on: the rewritten one when memory filled in a follow-up."""
    return result.interpreted_question or result.question or ""


def _attach_query_ids(result: PlannerResult, *ids: str | None) -> None:
    result.query_ids = list(dict.fromkeys([*result.query_ids, *(q for q in ids if isinstance(q, str) and q.strip())]))


async def _query_with_evidence(query: QueryHandler, question: str) -> QueryResult:
    try:
        response = await query(question)
        if not isinstance(response, QueryResult):
            raise TypeError("Query handler must return QueryResult.")
        if response.status not in ("ok", "partial"):
            return QueryResult(status=response.status, message=response.message, usage=response.usage)
        if not (response.sql and response.sql.strip()) or response.truncated != (response.status == "partial"):
            raise ValueError("Query has missing SQL or inconsistent truncation metadata.")
        QueryEvidence.model_validate(response.model_dump(include=set(QueryEvidence.model_fields)))
        return response
    except Exception:
        logger.debug("Query handler failed or returned invalid evidence", exc_info=True)
        return QueryResult(status="error", message="The Query Agent did not return a valid result.")


async def _checked_report(payload: JsonObject) -> JsonObject:
    from ..critic_agent import generate_checked_report

    return await generate_checked_report(payload)


def _report_entries(parts: list[PlannerResult]) -> list[JsonObject]:
    entries, queries = [], 0
    for part in parts:
        if part.query is not None:
            queries += 1
            entries.append({**part.query.model_dump(mode="json", exclude={"usage"}), "source": "query",
                            "result_id": f"query_{queries}", "question": part.question})
        elif part.attribution is not None:
            # These operational counters and decision text are not evidence for any report number.
            entries.append(part.attribution.model_dump(mode="json", exclude={"decision_trace", "usage"}))
    return entries


async def _generate_report(result: PlannerResult, report: ReportHandler,
                           parts: list[PlannerResult] | None = None) -> PlannerResult:
    entries = _report_entries(parts or [result])
    if not entries:
        return _state(result, "error", "report", "There is no query or attribution result to report on.")
    payload = {"request_id": result.request_id, "trigger": "user", "user_question": _asked(result),
               "created_at": result.created_at.isoformat(), "results": entries}

    try:
        output = _report_data.validate_python(await report(payload))
        if not output:
            raise ValueError("Report handler returned an empty report.")
        result.report = output
    except Exception:
        logger.debug("Report or Critic failed", exc_info=True)
        return _state(result, "error", "report", "The report could not be generated or verified. The analysis results and query evidence are still available.")

    _record_usage(result, "report", output.get("usage") if isinstance(output.get("usage"), dict) else None)
    result.stage = "report"
    quality = output.get("quality")
    critic = quality.get("critic") if isinstance(quality, dict) else None
    if isinstance(critic, dict) and critic.get("verdict") == "revise_report":
        result.status = "partial" if result.status == "ok" else result.status
        result.message = " ".join(filter(None, ["Some report content could not be fully verified.", result.message]))
    return result


async def _investigate(
    result: PlannerResult,
    decision: RouteDecision,
    metrics: dict[str, str],
    analysis_end: date,
    attribution: AttributionHandler,
    report: ReportHandler | None,
) -> PlannerResult:
    """Run Attribution and, unless report is None or declined, the report on its findings."""
    from MCP.metrics.get_metric import get_metric

    result.intent = "attribution"
    metric = (decision.metric or "").strip().lower()
    start, end = decision.start, decision.end
    if not (metric and start and end):
        return _state(result, "needs_clarification", "router", "Please confirm the metric to investigate and the exact start and end dates.")
    if metric not in metrics:
        return _state(result, "unsupported", "router", f"The metric {metric} is not in the metric registry.")
    if end > analysis_end:
        return _state(result, "unsupported", "router", f"Data is available until {analysis_end}. Please choose a period that ends by then.")
    maturity_lag = get_metric(metric).get("maturity_lag_days") or 0
    if maturity_lag and end > analysis_end - timedelta(days=maturity_lag):
        return _state(result, "unsupported", "router", "Return data for this period is not yet complete. Please choose an earlier period.")

    try:
        baseline = None
        if decision.baseline_start is not None or decision.baseline_end is not None:
            baseline = Period(start=decision.baseline_start, end=decision.baseline_end)
        task = AttributionTask(metric=metric, start=start, end=end, baseline=baseline,
                               question=_asked(result))
        select_baselines(task)
    except (ValueError, OverflowError):
        return _state(result, "needs_clarification", "router",
                      "Please provide a valid period. A comparison period must be the same length "
                      "and end before the investigated period starts.")

    result.attribution_task = task
    try:
        findings = await attribution(task)
        if not isinstance(findings, AttributionResult):
            raise TypeError("Attribution handler must return AttributionResult.")
        if findings.metric != task.metric or findings.current_period != Period(start=task.start, end=task.end):
            raise ValueError("Attribution result does not match the requested metric and window.")
    except Exception:
        logger.debug("Attribution handler failed", exc_info=True)
        return _state(result, "error", "attribution", "The Attribution Agent failed.")

    result.attribution = findings
    _record_usage(result, "attribution", findings.usage)
    current_query_id = findings.anomaly.get("query_id")
    _attach_query_ids(result, current_query_id, *findings.query_ids)
    messages = {"inconclusive": "The evidence is not strong enough to confirm a root cause. "
                                "The data and its limitations are available for review.",
                "no_anomaly": "The change did not exceed the anomaly threshold.",
                "unsupported": "This investigation is not supported by the Attribution Agent.",
                "error": "The attribution run failed. The evidence received so far has been kept."}
    _state(result, findings.status, "attribution", messages.get(findings.status, ""))
    if findings.status in ("error", "unsupported"):
        return result
    if not isinstance(current_query_id, str) or not current_query_id.strip():
        if findings.status == "ok":
            return _state(result, "error", "attribution", "The attribution result has no query evidence for the investigated metric.")
        return result
    if decision.report_declined or report is None:
        return result
    return await _generate_report(result, report)


async def _run_question(result: PlannerResult, agents: _Agents, report: ReportHandler | None) -> PlannerResult:
    """Route one question and run its agents. With report=None no report is written."""
    try:
        decision = await agents.route(_asked(result), analysis_end=agents.analysis_end, metrics=agents.metrics)
        if not isinstance(decision, RouteDecision):
            raise TypeError("Route handler must return RouteDecision.")
    except Exception:
        logger.debug("Planner routing failed", exc_info=True)
        return _state(result, "error", "router", "The request could not be understood right now. Please try again.")
    _record_usage(result, "router", decision.usage)

    if decision.intent in ("needs_clarification", "unsupported"):
        fallback = ("Please specify the metric or the period to analyze." if decision.intent == "needs_clarification"
                    else "Supported requests are business data questions and metric change investigations.")
        return _state(result, decision.intent, "router", decision.message or fallback)
    if decision.intent == "attribution":
        return await _investigate(result, decision, agents.metrics, agents.analysis_end, agents.attribution, report)

    result.intent = "query"
    result.query = await _query_with_evidence(agents.query, _asked(result))
    _record_usage(result, "query", result.query.usage)
    _state(result, result.query.status, "query", result.query.message)
    _attach_query_ids(result, result.query.query_id)
    if report is not None and decision.report_requested and result.query.status in ("ok", "partial"):
        return await _generate_report(result, report)
    return result


def _reportable(part: PlannerResult) -> bool:
    if part.query is not None:
        return part.query.status in ("ok", "partial")
    query_id = part.attribution.anomaly.get("query_id") if part.attribution is not None else None
    return part.status in DONE and isinstance(query_id, str) and bool(query_id.strip())


async def _run_compound(result: PlannerResult, questions: list[str], agents: _Agents,
                        report: ReportHandler) -> PlannerResult:
    """Run each sub-question on its own, then write one report covering all of them."""
    result.intent = "compound"
    result.parts = list(await asyncio.gather(*(
        _run_question(PlannerResult(status="needs_clarification", stage="router", question=question), agents, None)
        for question in questions
    )))
    for part in result.parts:
        _attach_query_ids(result, *part.query_ids)
        for stage, usage in part.usage["by_stage"].items():
            _record_usage(result, stage, usage)

    statuses = {part.status for part in result.parts}
    if len(statuses) == 1:
        status = statuses.pop()
    elif statuses & set(DONE):
        status = "partial"
    else:
        status = next(s for s in ("error", "unsupported", "needs_clarification") if s in statuses)
    stages = {part.stage for part in result.parts}
    stage = "router" if stages == {"router"} else "attribution" if "attribution" in stages else "query"
    message = " ".join(f"Part {i}: {part.message}" for i, part in enumerate(result.parts, 1) if part.message)
    _state(result, status, stage, message)

    reportable = [part for part in result.parts if _reportable(part)]
    requested, declined = report_preference(_asked(result))
    if reportable and not declined and (requested or any(part.intent == "attribution" for part in reportable)):
        return await _generate_report(result, report, reportable)
    return result


async def _plan(result: PlannerResult, agents: _Agents, report: ReportHandler | None,
                split: SplitHandler) -> PlannerResult:
    try:
        plan = await split(_asked(result))
        if not isinstance(plan, SplitDecision):
            raise TypeError("Split handler must return SplitDecision.")
    except Exception:
        logger.debug("Question splitting failed", exc_info=True)
        return _state(result, "error", "router", "The request could not be understood right now. Please try again.")
    _record_usage(result, "router", plan.usage)

    report = report or _checked_report
    if len(plan.parts) <= 1:
        return await _run_question(result, agents, report)
    if len(plan.parts) > MAX_PARTS:
        return _state(result, "needs_clarification", "router",
                      f"Please ask at most {MAX_PARTS} questions at a time.")
    return await _run_compound(result, plan.parts, agents, report)


async def _remember(store: MemoryStore, result: PlannerResult, user_id: str, chat_id: str,
                    metrics: dict[str, str]) -> None:
    """Save a short summary of this request; the data and the report stay out of memory."""
    names = set(_metric_names(_asked(result), metrics))
    periods = []
    for part in (result, *result.parts):
        if part.attribution_task is not None:
            task = part.attribution_task
            names.add(task.metric)
            periods.append({"start": task.start.isoformat(), "end": task.end.isoformat()})
    header = result.report.get("header") if result.report else None
    title = header.get("title") if isinstance(header, dict) else None
    turn = Turn(user_id=user_id, chat_id=chat_id, request_id=result.request_id, created_at=result.created_at,
                question=result.question or "", interpreted_question=_asked(result), intent=result.intent,
                status=result.status, message=result.message[:500], metrics=sorted(names), periods=periods,
                report_title=title if isinstance(title, str) else None)
    try:
        await store.add(turn)
    except Exception:
        logger.debug("Could not save the turn to memory", exc_info=True)


async def run_planner(
    question: str,
    *,
    chat_id: str | None = None,
    user_id: str | None = None,
    query: QueryHandler | None = None,
    attribution: AttributionHandler | None = None,
    report: ReportHandler | None = None,
    route: RouteHandler = route_question,
    split: SplitHandler = split_question,
    memory: MemoryStore | None = None,
) -> PlannerResult:
    """Answer one user message. A message that asks several things is split and answered in one report.

    chat_id turns on conversation memory for that chat; user_id scopes it (default "local").
    Without chat_id nothing is read from or written to memory.
    """
    result = PlannerResult(status="needs_clarification", stage="router")
    clean_question = (question or "").strip()
    if not clean_question:
        return _state(result, "needs_clarification", "router", "Please enter a business question to query or investigate.")
    result.question = clean_question

    try:
        from MCP.metrics.get_metric import get_metric

        registry = get_metric()
        agents = _Agents(route=route, query=query or run_query, attribution=attribution or run_attribution,
                         metrics={item["name"]: item["description"] for item in registry["metrics"]},
                         analysis_end=date.fromisoformat(registry["analysis_end"]))
    except Exception:
        logger.debug("Planner setup failed", exc_info=True)
        return _state(result, "error", "router", "The request could not be understood right now. Please try again.")

    store = None
    if chat_id:
        try:
            store = memory or default_store()
        except Exception:
            logger.debug("Memory store is unavailable; answering without memory", exc_info=True)
    if store is None:
        return await _plan(result, agents, report, split)

    user_id = user_id or "local"
    context = await contextualize(clean_question, user_id=user_id, chat_id=chat_id, store=store,
                                  metrics=agents.metrics)
    _record_usage(result, "memory", context.usage)
    if context.rewritten:
        result.interpreted_question = context.question
        result.memory_used = context.used
    if context.clarification:
        _state(result, "needs_clarification", "memory", context.clarification)
    else:
        await _plan(result, agents, report, split)
    await _remember(store, result, user_id, chat_id, agents.metrics)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", help="The user's question")
    parser.add_argument("--chat-id", help="Keep conversation memory for this chat (follow-ups across runs)")
    parser.add_argument("--user-id", help="Whose memory to use (default: local)")
    parser.add_argument("--debug", action="store_true", help="Show stage errors on stderr")
    args = parser.parse_args()
    if args.debug:
        logging.basicConfig()
        logger.setLevel(logging.DEBUG)

    load_dotenv(PROJECT_ROOT / ".env")
    configure_vertex_cli()
    result = asyncio.run(run_planner(args.question, chat_id=args.chat_id, user_id=args.user_id))
    print(result.model_dump_json(indent=2))
    return int(result.status == "error")


if __name__ == "__main__":
    raise SystemExit(main())
