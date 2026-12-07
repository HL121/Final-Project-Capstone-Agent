"""Bounded attribution investigation, using Vertex AI and local MCP servers."""

import argparse
import asyncio
import json
import logging
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path

from .models import AttributionTask, Decision
from .prompts import INSTRUCTIONS
from .tools import Investigation

ROOT = Path(__file__).resolve().parents[2]
logger = logging.getLogger(__name__)


async def investigate(task, metrics_call, events_call, decide):
    """Inject callers/decision function for offline tests without credentials or files."""
    inv = Investigation(task, metrics_call, events_call)
    try:
        await inv.check_anomaly()
        if task.trigger == "patrol" and inv.result.anomaly["state"] != "ANOMALOUS":
            inv.result.status = "no_anomaly" if inv.result.anomaly["state"] == "NORMAL" else "inconclusive"
            return inv.result
        try:
            await inv.screen_dimensions()  # code-only scan; never fatal
        except Exception:  # noqa: BLE001 - the model can still drill manually
            logger.exception("Dimension screen failed")
        feedback, seen = [], set()
        for _ in range(task.max_steps):
            decision = await decide({**inv.snapshot(), "feedback": feedback[-3:]})
            inv.result.decision_trace.append(decision.model_dump())
            if decision.action == "finish":
                try:
                    return inv.finish(decision.causes)
                except ValueError as exc:
                    feedback.append(str(exc))
                    continue
            # Normalize away fields an action ignores, so a reworded repeat is still a repeat.
            if decision.action == "verify_event":
                key = (decision.action, decision.step_id, decision.event_id)
            elif decision.action == "events":
                key = (decision.action, decision.metric, decision.dimension, decision.value, decision.step_id)
            else:
                key = (decision.action, decision.metric, decision.dimension, decision.value,
                       decision.decomposition, decision.parent_step_id, decision.parent_value)
            if key in seen:
                done = inv.event_records.get((decision.step_id, decision.event_id), {}).get("scope_validation")
                feedback.append("This action was already attempted" +
                                (f" (verify_event result: {done.get('status')}; see verified_events)" if done else "")
                                + "; do not repeat it. Choose another action or finish.")
                continue
            seen.add(key)
            try:
                if decision.action == "decompose":
                    await inv.decompose(decision.metric, decision.reason, decision.decomposition)
                elif decision.action in ('drilldown','cross_drilldown'):
                    parent,value=decision.parent_step_id,decision.parent_value
                    step=next((s for s in inv.result.path if s['step_id']==parent),None)
                    if decision.action=='cross_drilldown' and not parent:
                        raise ValueError('cross_drilldown requires a parent from valid_cross_parents.')
                    if decision.action=='drilldown' and step and step['kind']=='decompose' and value in ('',decision.metric):
                        # A decomposition identifies a metric, not a population filter.
                        # The common legacy spelling therefore unambiguously means first-level.
                        parent,value='',''
                        inv.result.decision_trace[-1]['normalization']='Removed decomposition reference; executed an unfiltered first-level drilldown.'
                    await inv.drilldown(decision.metric, decision.dimension, decision.reason,parent,value)
                elif decision.action=='verify_event':
                    await inv.verify_event(decision.step_id,decision.event_id)
                elif decision.action == "events":
                    await inv.events(decision.metric, decision.dimension, decision.value, decision.step_id)
            except ValueError as exc:
                feedback.append(str(exc))
                inv.result.limitations.append(str(exc))
        inv.result.limitations.append("Investigation reached the step budget without a valid final selection.")
    except NotImplementedError as exc:
        inv.result.status = "unsupported"
        inv.result.limitations.append(str(exc))
    except ValueError as exc:
        inv.result.status = "error" if not inv.result.anomaly else "inconclusive"
        inv.result.limitations.append(str(exc))
    except Exception:
        logger.exception("Attribution investigation failed")
        inv.result.status = "error" if not inv.result.anomaly else "inconclusive"
        inv.result.limitations.append("Investigation interrupted by a model or MCP failure; collected evidence is preserved.")
    if not inv.result.numerical_drivers and any(s['kind']=='drilldown' for s in inv.result.path):
        status=inv.result.status
        inv.finish([])
        inv.result.status=status  # Preserve the interruption/budget signal, not a false success.
    inv.result.query_ids = list(dict.fromkeys(inv.result.query_ids))
    return inv.result


async def run_attribution(task: AttributionTask | dict):
    task = AttributionTask.model_validate(task)
    # Validate unsupported/default and explicit windows before starting external services.
    from .baseline import select_baselines
    from .models import AttributionResult, Period
    try:
        select_baselines(task)
    except (ValueError, NotImplementedError) as exc:
        return AttributionResult(question=task.question or f"Why did {task.metric} change?",
                                 metric=task.metric, status="unsupported",
                                 current_period=Period(start=task.start, end=task.end),
                                 limitations=[str(exc)])

    from agents import Agent, ModelSettings, Runner, RunConfig
    from agents.extensions.models.litellm_model import LitellmModel
    from agents.mcp import MCPServerStdio, create_static_tool_filter
    from agent.query_agent.query import _tool_payload

    env = {"METRICS_DATA_DIR": os.environ.get("METRICS_DATA_DIR", "data/business-records/generated"),
           "METRICS_ANALYSIS_ONLY": "1"}
    for name in ("METRIC_REGISTRY_PATH", "EVENTS_PATH"):
        if name in os.environ:
            env[name] = os.environ[name]
    model_args = {"vertex_location": os.environ.get("VERTEXAI_LOCATION", "global"), "timeout": 60}
    project = os.environ.get("VERTEXAI_PROJECT") or os.environ.get("GOOGLE_CLOUD_PROJECT")
    if project:
        model_args["vertex_project"] = project
    agent = Agent(name="attribution", instructions=INSTRUCTIONS,
                  model=LitellmModel(model=os.environ.get("ATTRIBUTION_MODEL", "vertex_ai/gemini-3.5-flash")),
                  model_settings=ModelSettings(extra_args=model_args), output_type=Decision)
    try:
        async with AsyncExitStack() as stack:
            servers = []
            for module, allowed in [("MCP.metrics.server", ["get_metric", "query_metric"]),
                                    ("MCP.events.server", ["search_events"])]:
                server = MCPServerStdio(
                    name=module.split(".")[1],
                    params={"command": sys.executable, "args": ["-m", module],
                            "cwd": str(ROOT), "env": env},
                    tool_filter=create_static_tool_filter(allowed_tool_names=allowed),
                    cache_tools_list=True, client_session_timeout_seconds=60,
                    use_structured_content=True)
                servers.append(await stack.enter_async_context(server))

            async def metrics_call(name, args):
                return _tool_payload(await servers[0].call_tool(name, args))

            async def events_call(name, args):
                return _tool_payload(await servers[1].call_tool(name, args))

            usage = {"model": agent.model.model, "requests": 0, "input_tokens": 0, "output_tokens": 0}

            async def decide(snapshot):
                result = await Runner.run(agent, json.dumps(snapshot, ensure_ascii=False),
                                          max_turns=2, run_config=RunConfig(tracing_disabled=True))
                stats = getattr(getattr(result, "context_wrapper", None), "usage", None)
                for key in ("requests", "input_tokens", "output_tokens"):
                    usage[key] += getattr(stats, key, 0)
                return result.final_output_as(Decision, raise_if_incorrect_type=True)

            result = await investigate(task, metrics_call, events_call, decide)
            result.usage = usage
            return result
    except Exception:
        logger.exception("Could not initialize Attribution Agent")
        return AttributionResult(question=task.question or f"Why did {task.metric} change?",
                                 metric=task.metric, status="error",
                                 current_period=Period(start=task.start, end=task.end),
                                 limitations=["Could not initialize model/MCP sessions. Check local configuration."])


def main():
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metric")
    parser.add_argument("start", help="Inclusive UTC date")
    parser.add_argument("end", help="Exclusive UTC date")
    parser.add_argument("--baseline-start")
    parser.add_argument("--baseline-end")
    parser.add_argument("--trigger", choices=["user", "patrol"], default="user")
    parser.add_argument("--max-steps", type=int, default=12)
    args = parser.parse_args()
    if bool(args.baseline_start) != bool(args.baseline_end):
        parser.error("Supply both baseline bounds.")
    baseline = {"start": args.baseline_start, "end": args.baseline_end} if args.baseline_start else None
    task = AttributionTask(metric=args.metric, start=args.start, end=args.end, baseline=baseline,
                           trigger=args.trigger, max_steps=args.max_steps)
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    result = asyncio.run(run_attribution(task))
    print(result.model_dump_json(indent=2))
    return int(result.status == "error")


if __name__ == "__main__":
    raise SystemExit(main())
