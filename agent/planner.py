"""Route user questions and Metrics MCP patrol alerts through the ChatBI agents."""

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Protocol
from uuid import uuid4

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool, TypeAdapter, ValidationError, model_validator

from .attribution_agent import AttributionResult, AttributionTask, Period, run_attribution
from .attribution_agent.baseline import select_baselines
from .planner_routing import RouteDecision, route_question
from .query_agent.query import PROJECT_ROOT, QueryEvidence, QueryResult, run_query
from .vertex import configure_vertex_cli

logger = logging.getLogger(__name__)
Source = Literal["user", "patrol"]
Stage = Literal["router", "query", "attribution", "report"]
Status = Literal["ok", "partial", "needs_clarification", "unsupported", "error", "skipped", "inconclusive", "no_anomaly"]
JsonObject = dict[str, JsonValue]
_report_data = TypeAdapter(JsonObject)


class AnomalySignal(BaseModel):
    """The scan result is recorded separately from Attribution's own anomaly assessment."""

    model_config = ConfigDict(extra="allow", allow_inf_nan=False)

    metric: str
    start: date
    end: date
    is_anomaly: StrictBool
    query_id: str | None = None
    score: float | None = None
    current_value: float | None = None
    baseline_value: float | None = None
    change_pct: float | None = None
    normal_change_pct: float | None = None
    normal_sd: float | None = None

    @model_validator(mode="after")
    def validate_signal(self):
        if (self.end - self.start).days != 7:
            raise ValueError("Metrics MCP patrol scans use a seven-day window.")
        if self.is_anomaly and not (self.query_id and self.query_id.strip()):
            raise ValueError("An anomaly requires the detector's query_id.")
        return self


class PlannerResult(BaseModel):
    request_id: str = Field(default_factory=lambda: "plan_" + uuid4().hex[:12])
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source: Source
    intent: Literal["query", "attribution"] | None = None
    status: Status
    stage: Stage
    message: str = ""
    question: str | None = None
    anomaly_signal: AnomalySignal | None = None
    query: QueryResult | None = None
    attribution_task: AttributionTask | None = None
    attribution: AttributionResult | None = None
    query_ids: list[str] = Field(default_factory=list)
    report: JsonObject | None = None


QueryHandler = Callable[[str], Awaitable[QueryResult]]
AttributionHandler = Callable[[AttributionTask], Awaitable[AttributionResult]]
ReportHandler = Callable[[JsonObject], Awaitable[JsonObject]]


class RouteHandler(Protocol):
    async def __call__(self, question: str, *, analysis_end: date, metrics: dict[str, str]) -> RouteDecision: ...


def _state(result: PlannerResult, status: Status, stage: Stage, message: str = "") -> PlannerResult:
    result.status = status
    result.stage = stage
    result.message = message
    return result


def _attach_query_ids(result: PlannerResult, *ids: str | None) -> None:
    result.query_ids = list(dict.fromkeys([*result.query_ids, *(q for q in ids if isinstance(q, str) and q.strip())]))


async def _query_with_evidence(query: QueryHandler, question: str) -> QueryResult:
    try:
        response = await query(question)
        if not isinstance(response, QueryResult):
            raise TypeError("Query handler must return QueryResult.")
        if response.status not in ("ok", "partial"):
            return QueryResult(status=response.status, message=response.message)
        if not (response.sql and response.sql.strip()) or response.truncated != (response.status == "partial"):
            raise ValueError("Query has missing SQL or inconsistent truncation metadata.")
        QueryEvidence.model_validate(response.model_dump(include=set(QueryEvidence.model_fields)))
        return response
    except Exception:
        logger.debug("Query handler failed or returned invalid evidence", exc_info=True)
        return QueryResult(status="error", message="Query Agent 未能返回有效的查询结果。")


async def _checked_report(payload: JsonObject) -> JsonObject:
    from .critic_agent import generate_checked_report

    return await generate_checked_report(payload)


async def _generate_report(result: PlannerResult, report: ReportHandler) -> PlannerResult:
    if result.query is not None:
        entry = {**result.query.model_dump(mode="json"), "source": "query", "result_id": "query_1",
                 "question": result.question}
    elif result.attribution is not None:
        # These operational counters and decision text are not evidence for any report number.
        entry = result.attribution.model_dump(mode="json", exclude={"decision_trace", "usage"})
    else:
        return _state(result, "error", "report", "缺少可用于报告的查询或归因结果。")
    payload = {"request_id": result.request_id, "trigger": result.source, "user_question": result.question,
               "created_at": result.created_at.isoformat(), "results": [entry]}

    try:
        output = _report_data.validate_python(await report(payload))
        if not output:
            raise ValueError("Report handler returned an empty report.")
        result.report = output
    except Exception:
        logger.debug("Report or Critic failed", exc_info=True)
        return _state(result, "error", "report", "报告生成或核验失败，已有分析结果和查询证据仍可使用。")

    result.stage = "report"
    quality = output.get("quality")
    critic = quality.get("critic") if isinstance(quality, dict) else None
    if isinstance(critic, dict) and critic.get("verdict") == "revise_report":
        result.status = "partial" if result.status == "ok" else result.status
        result.message = "报告中仍有未完全核验的内容。" + result.message
    return result


async def _investigate(
    result: PlannerResult,
    decision: RouteDecision,
    metrics: dict[str, str],
    analysis_end: date,
    attribution: AttributionHandler,
    report: ReportHandler,
) -> PlannerResult:
    from MCP.metrics.get_metric import get_metric

    result.intent = "attribution"
    metric = (decision.metric or "").strip().lower()
    start, end = decision.start, decision.end
    if not (metric and start and end):
        return _state(result, "needs_clarification", "router", "请确认要归因的指标和具体起止日期。")
    if metric not in metrics:
        return _state(result, "unsupported", "router", f"指标 {metric} 不在归因指标注册表中。")
    if end > analysis_end:
        return _state(result, "unsupported", "router", f"归因区间的排他结束日期不能晚于 {analysis_end}。")
    maturity_lag = get_metric(metric).get("maturity_lag_days") or 0
    if maturity_lag and end > analysis_end - timedelta(days=maturity_lag):
        return _state(result, "unsupported", "router", "该时间范围的退货数据尚未完整，请选择更早的日期。")

    try:
        baseline = None
        if decision.baseline_start is not None or decision.baseline_end is not None:
            baseline = Period(start=decision.baseline_start, end=decision.baseline_end)
        task = AttributionTask(metric=metric, start=start, end=end, baseline=baseline, trigger=result.source,
                               question=result.question or "")
        select_baselines(task)
    except (ValueError, OverflowError):
        return _state(result, "needs_clarification", "router",
                      "请提供有效的调查区间。指定基线时，请提供等长且早于调查区间的起止日期。")

    result.attribution_task = task
    try:
        findings = await attribution(task)
        if not isinstance(findings, AttributionResult):
            raise TypeError("Attribution handler must return AttributionResult.")
        if findings.metric != task.metric or findings.current_period != Period(start=task.start, end=task.end):
            raise ValueError("Attribution result does not match the requested metric and window.")
    except Exception:
        logger.debug("Attribution handler failed", exc_info=True)
        return _state(result, "error", "attribution", "Attribution Agent 执行失败。")

    result.attribution = findings
    current_query_id = findings.anomaly.get("query_id")
    _attach_query_ids(result, current_query_id, *findings.query_ids)
    messages = {"inconclusive": "归因证据不足，已有数据和限制说明可供查看。", "no_anomaly": "归因复核未确认异常。",
                "unsupported": "Attribution 不支持本次调查。", "error": "归因执行失败，已保留收到的证据。"}
    _state(result, findings.status, "attribution", messages.get(findings.status, ""))
    if findings.status in ("error", "unsupported") or decision.report_declined:
        return result
    if result.source == "patrol" and findings.status == "no_anomaly":
        return result
    if not isinstance(current_query_id, str) or not current_query_id.strip():
        if findings.status == "ok":
            return _state(result, "error", "attribution", "归因结果缺少当前指标的查询证据。")
        return result
    return await _generate_report(result, report)


async def run_planner(
    question: str | None = None,
    *,
    anomaly: AnomalySignal | JsonObject | None = None,
    query: QueryHandler | None = None,
    attribution: AttributionHandler | None = None,
    report: ReportHandler | None = None,
    route: RouteHandler = route_question,
) -> PlannerResult:
    """Run a single user question or patrol alert against the current team agents."""
    result = PlannerResult(status="needs_clarification", stage="router", source="user")
    if question is not None and anomaly is not None:
        return _state(result, "needs_clarification", "router", "请一次提交一条用户问题或一条巡检结果。")
    clean_question = question.strip() if question is not None else ""
    if anomaly is None and not clean_question:
        return _state(result, "needs_clarification", "router", "请输入要查询或归因的业务问题。")
    result.question = clean_question or None

    if anomaly is not None:
        result.source = "patrol"
        try:
            result.anomaly_signal = AnomalySignal.model_validate(anomaly)
        except ValidationError:
            return _state(result, "error", "router", "巡检结果格式不完整，请传入有效的 detect_anomaly 输出。")
        if not result.anomaly_signal.is_anomaly:
            return _state(result, "skipped", "router", "巡检未发现异常。")
        _attach_query_ids(result, result.anomaly_signal.query_id)

    try:
        from MCP.metrics.get_metric import get_metric

        registry = get_metric()
        analysis_end = date.fromisoformat(registry["analysis_end"])
        metrics = {item["name"]: item["description"] for item in registry["metrics"]}
        if result.anomaly_signal is not None:
            signal = result.anomaly_signal
            decision = RouteDecision(intent="attribution", metric=signal.metric, start=signal.start, end=signal.end)
        else:
            decision = await route(clean_question, analysis_end=analysis_end, metrics=metrics)
            if not isinstance(decision, RouteDecision):
                raise TypeError("Route handler must return RouteDecision.")
    except Exception:
        logger.debug("Planner routing failed", exc_info=True)
        return _state(result, "error", "router", "Planner 暂时无法识别任务，请稍后重试。")

    if decision.intent in ("needs_clarification", "unsupported"):
        fallback = "请补充想要分析的指标或范围。" if decision.intent == "needs_clarification" else "目前支持业务问数和指标归因。"
        return _state(result, decision.intent, "router", decision.message or fallback)
    report = report or _checked_report
    if decision.intent == "attribution":
        return await _investigate(result, decision, metrics, analysis_end, attribution or run_attribution, report)

    result.intent = "query"
    result.query = await _query_with_evidence(query or run_query, clean_question)
    _state(result, result.query.status, "query", result.query.message)
    _attach_query_ids(result, result.query.query_id)
    if decision.report_requested and result.query.status in ("ok", "partial"):
        return await _generate_report(result, report)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", nargs="?", help="The user's question")
    parser.add_argument("--anomaly-json", metavar="FILE", help="A detect_anomaly JSON result. Use - for stdin.")
    parser.add_argument("--debug", action="store_true", help="Show stage errors on stderr")
    args = parser.parse_args()
    if (args.question is None) == (args.anomaly_json is None):
        parser.error("Supply a question or --anomaly-json.")
    if args.debug:
        logging.basicConfig()
        logger.setLevel(logging.DEBUG)

    load_dotenv(PROJECT_ROOT / ".env")
    if args.question is not None:
        configure_vertex_cli()
        result = asyncio.run(run_planner(args.question))
    else:
        try:
            raw = sys.stdin.read() if args.anomaly_json == "-" else Path(args.anomaly_json).read_text(encoding="utf-8")
            anomaly = json.loads(raw)
            if not isinstance(anomaly, dict):
                raise ValueError("Expected a JSON object.")
        except (OSError, ValueError) as exc:
            parser.error(f"Invalid anomaly JSON: {exc}")
        if anomaly.get("is_anomaly") is True:
            configure_vertex_cli()
        result = asyncio.run(run_planner(anomaly=anomaly))
    print(result.model_dump_json(indent=2))
    return int(result.status == "error")


if __name__ == "__main__":
    raise SystemExit(main())
