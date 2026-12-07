"""DeltaLens web service: the analysis workspace and its API.

One FastAPI app serves the frontend (index.html) and runs every question through the Planner, which
calls Memory, Query, Attribution, Report and Critic. The agents are not changed here: the
Planner accepts its handlers as arguments, and this module wraps them to report progress.

    uv run --no-dev uvicorn app:app --port 8000          # local
    uvicorn app:app --host 0.0.0.0 --port $PORT          # Cloud Run

Endpoints
    GET  /                          analysis workspace (index.html)
    GET  /api/meta                  signed-in user, data cutoff, metric catalog, examples
    POST /api/ask                   run one question; Server-Sent Events with progress, then the result
    POST /api/chat                  run one question; plain JSON (scripts, evaluation)
    GET  /api/chats                 this user's conversations, newest first
    GET  /api/chats/{chat_id}       every result of one conversation
    DELETE /api/chats/{chat_id}     delete one conversation (results and memory)
    DELETE /api/chats               delete all of the user's conversations
    GET  /api/results/{request_id}  one stored result
    GET  /api/queries/{query_id}    the SQL and rows behind a number (only for the user's own results)
    GET  /reports/{request_id}      standalone, printable report page
    GET  /api/health                liveness

Users are identified by Cloud IAP (X-Goog-Authenticated-User-Email); locally everyone is "local".
Results are kept under logs/results (RESULTS_DIR) so conversations survive a page reload.
"""

import asyncio
import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
os.environ.setdefault("METRICS_DATA_DIR", "data/business-records/generated")

from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from agent.attribution_agent import AttributionResult, AttributionTask, run_attribution  # noqa: E402
from agent.memory_feature.memory_store import MemoryStore, Turn, default_store  # noqa: E402
from agent.planner_agent.planner import PlannerResult, run_planner  # noqa: E402
from agent.planner_agent.planner_routing import (  # noqa: E402
    RouteDecision, SplitDecision, _metric_names, route_question, split_question,
)
from agent.query_agent.query import QueryResult, run_query  # noqa: E402
from agent.report_agent.render import display_name, render_html, resolve_chart  # noqa: E402
from agent.report_agent.report_agent import ChartData, ChartDraft  # noqa: E402
from agent.vertex import VERTEX_MODEL, configure_vertex_cli  # noqa: E402
from MCP.metrics.get_metric import get_metric  # noqa: E402

configure_vertex_cli()
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("chatbi.app")
for noisy in ("LiteLLM", "litellm", "httpx", "mcp"):
    logging.getLogger(noisy).setLevel(logging.WARNING)

INDEX_HTML = ROOT / "index.html"
RESULTS_DIR = Path(os.environ.get("RESULTS_DIR") or ROOT / "logs" / "results")
QUERY_LOG = ROOT / "logs" / "queries.jsonl"  # written by MCP/metrics/db.py
MAX_CONCURRENT_RUNS = int(os.environ.get("MAX_CONCURRENT_RUNS", "4"))
RUN_TIMEOUT_SECONDS = int(os.environ.get("RUN_TIMEOUT_SECONDS", "900"))
MAX_QUESTION_CHARS = 2000
EVIDENCE_ROWS = 500
HEARTBEAT_SECONDS = 15
QUERY_ID = re.compile(r"\bq_[0-9a-f]{8}\b")

EXAMPLES = [
    {"kind": "query", "label": "Ranking",
     "question": "What were the top 5 categories by paid GMV in the last 7 days?"},
    {"kind": "query", "label": "Trend",
     "question": "Show daily orders by browser for 2026-11-12 to 2026-11-25."},
    {"kind": "attribution", "label": "Explain a change",
     "question": "Why did paid GMV change from 2026-10-12 to 2026-10-14? Please write a report."},
    {"kind": "compound", "label": "Several questions",
     "question": "What was paid GMV last week, and why did conversion rate change last week?"},
]


# --------------------------------------------------------------------------- identity


def current_user(request: Request) -> str:
    """Cloud IAP puts 'accounts.google.com:<email>' in this header; without IAP the user is local."""
    header = request.headers.get("x-goog-authenticated-user-email", "")
    email = header.split(":", 1)[-1].strip().lower()
    return email or "local"


# --------------------------------------------------------------------------- result store


class ResultStore:
    """Finished results as JSON files plus a small index for listing conversations.

    One file per request (RESULTS_DIR/<request_id>.json) and one line per request in
    index.jsonl. Local disk suits development and a single Cloud Run instance; it is not
    shared between instances.
    """

    def __init__(self, directory: Path):
        self.dir = directory
        self.index_path = directory / "index.jsonl"
        self._lock = threading.Lock()

    def _path(self, request_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,80}", request_id):
            raise KeyError(request_id)
        return self.dir / f"{request_id}.json"

    def save(self, record: dict[str, Any]) -> None:
        result = record["result"]
        text = json.dumps(record, default=str, ensure_ascii=False)
        entry = {
            "request_id": result["request_id"], "user_id": record["user_id"], "chat_id": record["chat_id"],
            "created_at": result["created_at"], "question": result.get("question") or "",
            "status": result["status"], "intent": result.get("intent"),
            "title": ((result.get("report") or {}).get("header") or {}).get("title"),
            # Every query this result cites (report numbers, charts, baselines), for evidence access.
            "query_ids": sorted(set(QUERY_ID.findall(text))),
        }
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            self._path(entry["request_id"]).write_text(text)
            with open(self.index_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _entries(self, user_id: str) -> list[dict[str, Any]]:
        if not self.index_path.exists():
            return []
        with self._lock:
            lines = self.index_path.read_text(encoding="utf-8").splitlines()
        entries = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("user_id") == user_id:
                entries.append(entry)
        return entries

    def load(self, request_id: str, user_id: str) -> dict[str, Any] | None:
        try:
            record = json.loads(self._path(request_id).read_text(encoding="utf-8"))
        except (KeyError, OSError, ValueError):
            return None
        return record if record.get("user_id") == user_id else None

    def chats(self, user_id: str) -> list[dict[str, Any]]:
        chats: dict[str, dict[str, Any]] = {}
        for entry in self._entries(user_id):
            chat = chats.setdefault(entry["chat_id"], {"chat_id": entry["chat_id"], "title": entry["question"],
                                                       "created_at": entry["created_at"], "turns": 0})
            chat["updated_at"] = entry["created_at"]
            chat["turns"] += 1
        return sorted(chats.values(), key=lambda c: c["updated_at"], reverse=True)

    def chat_results(self, user_id: str, chat_id: str) -> list[dict[str, Any]]:
        records = []
        for entry in self._entries(user_id):
            if entry["chat_id"] == chat_id:
                record = self.load(entry["request_id"], user_id)
                if record:
                    records.append(record)
        return sorted(records, key=lambda r: r["result"]["created_at"])

    def delete(self, user_id: str, chat_id: str | None = None) -> int:
        """Remove one chat of the user, or all of the user's chats when chat_id is None."""
        with self._lock:
            if not self.index_path.exists():
                return 0
            kept, removed = [], []
            for line in self.index_path.read_text(encoding="utf-8").splitlines():
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if entry.get("user_id") == user_id and (chat_id is None or entry.get("chat_id") == chat_id):
                    removed.append(entry["request_id"])
                else:
                    kept.append(line)
            if not removed:
                return 0
            tmp = self.index_path.with_suffix(".tmp")
            tmp.write_text("".join(line + "\n" for line in kept), encoding="utf-8")
            tmp.replace(self.index_path)
            for request_id in removed:
                try:
                    self._path(request_id).unlink(missing_ok=True)
                except KeyError:
                    pass
        return len(removed)

    def owns_query(self, user_id: str, query_id: str) -> bool:
        return any(query_id in entry.get("query_ids", []) for entry in self._entries(user_id))

    def query_columns(self, user_id: str, query_id: str) -> list[str]:
        """Column names of a Query Agent result; the query log keeps run_sql rows without them."""
        for entry in self._entries(user_id):
            if query_id not in entry.get("query_ids", []):
                continue
            result = (self.load(entry["request_id"], user_id) or {}).get("result") or {}
            for part in (result, *result.get("parts", [])):
                query = part.get("query") or {}
                if query.get("query_id") == query_id:
                    return query.get("columns") or []
        return []


store = ResultStore(RESULTS_DIR)


def find_query(query_id: str) -> dict[str, Any] | None:
    """The Metrics MCP log record of one query (latest write wins)."""
    if not QUERY_LOG.exists():
        return None
    needle = f'"query_id": "{query_id}"'
    found = None
    with open(QUERY_LOG, encoding="utf-8") as f:
        for line in f:
            if needle in line:
                found = line
    return json.loads(found) if found else None


# --------------------------------------------------------------------------- query presentation

DATE_VALUE = re.compile(r"^\d{4}-\d{2}-\d{2}")
ID_LIKE = re.compile(r"(^|_)(id|year|month|week|day|hour|rank|zip|code)$", re.IGNORECASE)
PCT_NAME = re.compile(r"rate|pct|percent|share|ratio", re.IGNORECASE)
CURRENCY_NAME = re.compile(r"gmv|revenue|sales|price|cost|margin|amount|spend|aov|value", re.IGNORECASE)
REGISTRY_UNITS = {"USD": "currency", "count": "count", "ratio": "pct"}


def _registry_units() -> dict[str, str]:
    from agent.report_agent.report_agent import load_registry

    try:
        return {m["name"]: REGISTRY_UNITS.get(m.get("unit"), "number") for m in load_registry()["metrics"]}
    except Exception:
        return {}


METRIC_UNITS = _registry_units()


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def column_unit(name: str, values: list[Any]) -> str:
    """text, plain (ids, years), pct, currency, count or number. Only used for display."""
    present = [v for v in values if v is not None]
    if not present or not all(is_number(v) for v in present):
        return "date" if present and all(isinstance(v, str) and DATE_VALUE.match(v) for v in present) else "text"
    if name in METRIC_UNITS:
        return METRIC_UNITS[name]
    if ID_LIKE.search(name):
        return "plain"
    if PCT_NAME.search(name) and all(abs(v) <= 1.5 for v in present):
        return "pct"
    if CURRENCY_NAME.search(name):
        return "currency"
    if all(float(v).is_integer() for v in present):
        return "count"
    return "number"


def label(column: str) -> str:
    name = display_name(column)
    return name if name != column else column.replace("_", " ").strip().capitalize()


ORDER_BY = re.compile(r"\bORDER\s+BY\s+\"?([A-Za-z_]\w*)", re.IGNORECASE)


def rank_measures(measures: list[str], question: str, sql: str) -> list[str]:
    """Put the measure the user asked about first, then the one the SQL sorts by.

    The Query Agent often returns helper columns (e.g. sessions and converted sessions next to
    conversion_rate); the default chart and KPI order should still lead with the asked metric.
    """
    asked = _metric_names(question or "", METRIC_UNITS)
    order = ORDER_BY.search(sql or "")
    sort_column = order.group(1).lower() if order else None

    def rank(column: str) -> int:
        if column.lower() in asked:
            return 0
        if column.lower() == sort_column:
            return 1
        return 2

    return sorted(measures, key=rank)  # stable: otherwise keep the column order


def query_presentation(query: dict[str, Any], question: str = "") -> dict[str, Any] | None:
    """Column units, KPI tiles for one-row answers and charts drawn with the report's chart code."""
    columns, rows = query.get("columns") or [], query.get("rows") or []
    if query.get("status") not in ("ok", "partial") or not columns:
        return None
    units = {c: column_unit(c, [row[i] for row in rows]) for i, c in enumerate(columns)}
    measures = rank_measures([c for c in columns if units[c] in ("pct", "currency", "count", "number")],
                             question, query.get("sql") or "")
    view: dict[str, Any] = {"units": units, "labels": {c: label(c) for c in columns}, "kpis": [], "charts": []}
    if len(rows) == 1:
        view["kpis"] = [{"label": label(c), "column": c, "value": rows[0][columns.index(c)], "unit": units[c]}
                        for c in measures[:6]]
        return view
    if len(rows) < 2 or not measures:
        return view

    dims = [c for c in columns if units[c] in ("date", "text")]
    dates = [c for c in dims if units[c] == "date"]
    x = dates[0] if dates else (dims[0] if dims else next((c for c in columns if units[c] == "plain"), None))
    if x is None:
        return view
    records = [dict(zip(columns, row)) for row in rows]
    others = [c for c in dims if c != x]
    series = None
    if others and len({r[others[0]] for r in records}) <= 8:
        series = others[0]
    elif others:
        return view  # too many series to draw clearly: table only
    x_values = {r[x] for r in records}
    if not series and len(x_values) != len(records):
        return view  # repeated categories would be summed silently
    if dates:
        chart_type = "line"
    elif series:
        chart_type = "grouped_bar" if len(x_values) <= 15 else None
    else:
        chart_type = "bar" if len(records) <= 40 else None
    if not chart_type:
        return view

    for n, measure in enumerate(measures[:4], start=1):
        draft = ChartDraft(
            chart_type=chart_type, title=label(measure), data=ChartData(result_id="query", block="table", step_id=None),
            x=x, y=measure, series=series, unit="number" if units[measure] == "plain" else units[measure],
            axis_title=label(measure), sort="none", highlight=[], caption="")
        block = {"records": [r for r in records if r.get(measure) is not None], "query_ids": [query.get("query_id")]}
        try:
            chart = resolve_chart(draft, block, f"{query.get('query_id')}-{n}")
        except Exception:
            logger.debug("Could not draw %s", measure, exc_info=True)
            continue
        view["charts"].append({"measure": measure, "label": label(measure), "type": chart_type,
                               "vega_lite": chart["vega_lite"]})
    return view


def present(result: dict[str, Any]) -> dict[str, Any]:
    """Add display hints to every query result; drop the attribution decision trace."""
    for part in (result, *result.get("parts", [])):
        if part.get("query"):
            question = part.get("interpreted_question") or part.get("question") or ""
            part["query"]["presentation"] = query_presentation(part["query"], question)
        if part.get("attribution"):
            part["attribution"].pop("decision_trace", None)
            part["attribution"]["metric_unit"] = METRIC_UNITS.get(part["attribution"].get("metric"), "number")
    return result


# --------------------------------------------------------------------------- progress


class Progress:
    """Steps of one run, sent to the browser as they start and finish."""

    def __init__(self, emit):
        self.emit = emit
        self.count = 0
        self.open: dict[str, dict[str, Any]] = {}

    def start(self, kind: str, label_text: str, detail: str = "") -> str:
        self.count += 1
        step_id = f"s{self.count}"
        step = {"id": step_id, "kind": kind, "label": label_text, "detail": detail, "state": "running",
                "started_at": time.time()}
        self.open[step_id] = step
        self.emit({"type": "step", **step})
        return step_id

    def finish(self, step_id: str, detail: str | None = None, state: str = "done") -> None:
        step = self.open.pop(step_id, None)
        if step is None:
            return
        step.update(state=state, ended_at=time.time())
        if detail is not None:
            step["detail"] = detail
        self.emit({"type": "step", **step})

    def finish_kind(self, kind: str) -> None:
        for step_id, step in list(self.open.items()):
            if step["kind"] == kind:
                self.finish(step_id)

    def close_all(self, state: str) -> None:
        for step_id in list(self.open):
            self.finish(step_id, state=state)


def short(text: str, limit: int = 90) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def period_text(start, end) -> str:
    from datetime import timedelta

    last = end - timedelta(days=1)
    return start.isoformat() if last == start else f"{start.isoformat()} to {last.isoformat()}"


class TrackedMemory:
    """A MemoryStore that reports when the Planner reads conversation history."""

    def __init__(self, inner: MemoryStore, progress: Progress):
        self.inner, self.progress, self.step = inner, progress, None

    def _reading(self):
        if self.step is None:
            self.step = self.progress.start("memory", "Reading conversation context")

    async def add(self, turn: Turn) -> None:
        await self.inner.add(turn)

    async def chat_turns(self, user_id: str, chat_id: str, limit: int) -> list[Turn]:
        self._reading()
        return await self.inner.chat_turns(user_id, chat_id, limit)

    async def user_turns(self, user_id: str, limit: int) -> list[Turn]:
        self._reading()
        return await self.inner.user_turns(user_id, limit)


def tracked_handlers(progress: Progress) -> dict[str, Any]:
    """The Planner's default agents, wrapped so each call shows up as a step."""

    async def split(question: str) -> SplitDecision:
        progress.finish_kind("memory")
        step = progress.start("plan", "Planning the analysis")
        try:
            decision = await split_question(question)
        except Exception:
            progress.finish(step, "Could not interpret the request", "failed")
            raise
        parts = len(decision.parts)
        progress.finish(step, f"Split into {parts} questions" if parts > 1 else "One question")
        return decision

    async def route(question: str, **kwargs) -> RouteDecision:
        step = progress.start("route", "Routing", short(question))
        try:
            decision = await route_question(question, **kwargs)
        except Exception:
            progress.finish(step, "Routing failed", "failed")
            raise
        if decision.intent == "attribution" and decision.metric and decision.start and decision.end:
            detail = f"Root-cause analysis · {display_name(decision.metric)} · {period_text(decision.start, decision.end)}"
        else:
            detail = {"query": "Data query", "attribution": "Root-cause analysis",
                      "needs_clarification": "Needs more detail", "unsupported": "Outside supported scope"}[decision.intent]
        progress.finish(step, detail)
        return decision

    async def query(question: str) -> QueryResult:
        step = progress.start("query", "Query Agent · writing and running SQL", short(question))
        try:
            result = await run_query(question)
        except Exception:
            progress.finish(step, "Query failed", "failed")
            raise
        if result.status in ("ok", "partial"):
            rows = f"{result.row_count:,} row{'s' if result.row_count != 1 else ''}"
            progress.finish(step, rows + (" (truncated)" if result.truncated else ""))
        else:
            progress.finish(step, short(result.message or result.status), "failed" if result.status == "error" else "done")
        return result

    async def attribution(task: AttributionTask) -> AttributionResult:
        step = progress.start("attribution", "Attribution Agent · decomposing and drilling down",
                              f"{display_name(task.metric)} · {period_text(task.start, task.end)}")
        try:
            result = await run_attribution(task)
        except Exception:
            progress.finish(step, "Attribution failed", "failed")
            raise
        labels = {"ok": f"{len(result.root_causes)} driver(s) identified", "inconclusive": "No root cause confirmed",
                  "no_anomaly": "Change within threshold", "unsupported": "Not supported", "error": "Failed"}
        progress.finish(step, labels.get(result.status, result.status),
                        "failed" if result.status in ("error", "unsupported") else "done")
        return result

    async def report(payload: dict) -> dict:
        from agent.critic_agent import generate_checked_report

        step = progress.start("report", "Report Agent · drafting · Critic · verifying numbers and claims")
        try:
            output = await generate_checked_report(payload)
        except Exception:
            progress.finish(step, "Report could not be generated", "failed")
            raise
        critic = (output.get("quality") or {}).get("critic") or {}
        audit = critic.get("number_audit") or {}
        traced = audit.get("numbers", 0) - audit.get("not_found", 0)
        verdict = "Verified" if critic.get("verdict") == "pass" else "Partly verified"
        progress.finish(step, f"{verdict} · {traced}/{audit.get('numbers', 0)} numbers traced to source")
        return output

    return {"split": split, "route": route, "query": query, "attribution": attribution, "report": report}


# --------------------------------------------------------------------------- running a question

run_slots = asyncio.Semaphore(MAX_CONCURRENT_RUNS)


async def answer(question: str, chat_id: str, user_id: str, emit=lambda event: None) -> dict[str, Any]:
    """Run the Planner with progress reporting, store the result and return it for display."""
    progress = Progress(emit)
    started = time.time()
    if run_slots.locked():
        waiting = progress.start("queue", "Waiting for an available analysis slot")
    else:
        waiting = None
    async with run_slots:
        if waiting:
            progress.finish(waiting)
        handlers = tracked_handlers(progress)
        try:
            memory = TrackedMemory(default_store(), progress)
        except Exception:
            logger.warning("Memory store unavailable; answering without conversation memory", exc_info=True)
            memory = None
        try:
            result: PlannerResult = await asyncio.wait_for(
                run_planner(question, chat_id=chat_id if memory else None, user_id=user_id, memory=memory,
                            **handlers),
                timeout=RUN_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            progress.close_all("failed")
            result = PlannerResult(status="error", stage="router", question=question,
                                   message=f"The analysis did not finish within {RUN_TIMEOUT_SECONDS // 60} minutes. "
                                           "Try a narrower question or a shorter period.")
        progress.close_all("done")

    record = {"user_id": user_id, "chat_id": chat_id, "duration_ms": round((time.time() - started) * 1000),
              "result": result.model_dump(mode="json")}
    try:
        store.save(record)
    except Exception:
        logger.exception("Could not store result %s", result.request_id)
    usage = result.usage.get("total") or {}
    logger.info("request=%s user=%s chat=%s intent=%s status=%s stage=%s duration_ms=%s cost_usd=%s",
                result.request_id, user_id, chat_id, result.intent, result.status, result.stage,
                record["duration_ms"], usage.get("cost_usd"))
    return view(record)


def view(record: dict[str, Any]) -> dict[str, Any]:
    return {"chat_id": record["chat_id"], "duration_ms": record.get("duration_ms"),
            "result": present(json.loads(json.dumps(record["result"])))}


# --------------------------------------------------------------------------- app

app = FastAPI(title="DeltaLens", docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    return response


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    chat_id: str | None = Field(default=None, max_length=80, pattern=r"^[A-Za-z0-9_\-]+$")


def _clean(body: AskRequest) -> tuple[str, str]:
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Please enter a question.")
    return question, body.chat_id or "chat_" + uuid.uuid4().hex[:12]


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(INDEX_HTML, headers={"Cache-Control": "no-cache"})


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/meta")
def meta(request: Request):
    from datetime import date, timedelta

    registry = get_metric()
    end = date.fromisoformat(registry["analysis_end"])
    metrics = [{"name": m["name"], "label": display_name(m["name"]), "description": m["description"],
                "unit": METRIC_UNITS.get(m["name"], "number")} for m in registry["metrics"]]
    return {"user": current_user(request), "analysis_end": end.isoformat(),
            "last_day": (end - timedelta(days=1)).isoformat(), "model": VERTEX_MODEL,
            "metrics": metrics, "examples": EXAMPLES}


@app.post("/api/ask")
async def ask(body: AskRequest, request: Request):
    """Run one question and stream its progress as Server-Sent Events.

    Events: start {chat_id}, step {id, kind, label, detail, state}, result {chat_id, duration_ms, result},
    error {message}. A comment line is sent every few seconds so proxies keep the stream open.
    """
    question, chat_id = _clean(body)
    user_id = current_user(request)
    queue: asyncio.Queue = asyncio.Queue()

    async def work():
        try:
            queue.put_nowait({"type": "result", **await answer(question, chat_id, user_id, queue.put_nowait)})
        except Exception as exc:
            logger.exception("Run failed")
            queue.put_nowait({"type": "error", "message": f"The analysis failed unexpectedly ({type(exc).__name__})."})

    task = asyncio.create_task(work())

    async def events():
        try:
            yield f"data: {json.dumps({'type': 'start', 'chat_id': chat_id})}\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield f"data: {json.dumps(event, default=str, ensure_ascii=False)}\n\n"
                if event["type"] in ("result", "error"):
                    break
        finally:
            if not task.done():
                task.cancel()  # the browser stopped the run or went away

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/chat")
async def chat(body: AskRequest, request: Request):
    """Run one question and return the whole result as JSON."""
    question, chat_id = _clean(body)
    return await answer(question, chat_id, current_user(request))


@app.get("/api/chats")
def list_chats(request: Request):
    return {"chats": store.chats(current_user(request))}


@app.get("/api/chats/{chat_id}")
def get_chat(chat_id: str, request: Request):
    records = store.chat_results(current_user(request), chat_id)
    if not records:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {"chat_id": chat_id, "results": [view(r) for r in records]}


async def forget(user_id: str, chat_id: str | None) -> int:
    """Delete stored results and the matching conversation memory."""
    removed = store.delete(user_id, chat_id)
    try:
        await default_store().delete_turns(user_id, chat_id)
    except Exception:
        logger.warning("Could not delete conversation memory user=%s chat=%s", user_id, chat_id, exc_info=True)
    logger.info("deleted user=%s chat=%s results=%d", user_id, chat_id or "*", removed)
    return removed


@app.delete("/api/chats/{chat_id}")
async def delete_chat(chat_id: str, request: Request):
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,80}", chat_id):
        raise HTTPException(status_code=404, detail="Conversation not found.")
    removed = await forget(current_user(request), chat_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {"deleted": removed}


@app.delete("/api/chats")
async def delete_all_chats(request: Request):
    return {"deleted": await forget(current_user(request), None)}


@app.get("/api/results/{request_id}")
def get_result(request_id: str, request: Request):
    record = store.load(request_id, current_user(request))
    if record is None:
        raise HTTPException(status_code=404, detail="Result not found.")
    return view(record)


@app.get("/api/queries/{query_id}")
def get_query(query_id: str, request: Request):
    if not QUERY_ID.fullmatch(query_id):
        raise HTTPException(status_code=404, detail="Query not found.")
    user_id = current_user(request)
    if not store.owns_query(user_id, query_id):
        raise HTTPException(status_code=404, detail="Query not found.")
    record = find_query(query_id)
    if record is None:
        raise HTTPException(status_code=404, detail="The query log has no record of this query.")
    rows = record.get("rows") or []
    if rows and isinstance(rows[0], dict):
        columns = list(rows[0])
        rows = [[row.get(c) for c in columns] for row in rows]
    else:
        width = len(rows[0]) if rows else 0
        columns = store.query_columns(user_id, query_id)
        if len(columns) != width:
            columns = [f"column_{i}" for i in range(1, width + 1)]
    return {"query_id": query_id, "time": record.get("time"), "tool": record.get("tool"),
            "args": record.get("args"), "sql": record.get("sql"), "row_count": record.get("row_count"),
            "elapsed_ms": record.get("elapsed_ms"), "error": record.get("error"), "columns": columns,
            "rows": rows[:EVIDENCE_ROWS], "rows_shown": min(len(rows), EVIDENCE_ROWS)}


@app.get("/reports/{request_id}", response_class=HTMLResponse, include_in_schema=False)
def report_page(request_id: str, request: Request):
    record = store.load(request_id, current_user(request))
    report = (record or {}).get("result", {}).get("report")
    if not report:
        raise HTTPException(status_code=404, detail="Report not found.")
    return HTMLResponse(render_html(report))


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8000")))
