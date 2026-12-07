"""Evaluation-only, scoped instrumentation; production files are unchanged.

Trials run sequentially in a dedicated CLI process. Context variables preserve
parentage across concurrently scheduled subquestions within one trial.
"""
import inspect
import json
import time
import traceback
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from unittest.mock import patch

from .common import plain
from .storage import sanitize

_parent = ContextVar('evaluation_parent', default=None)
_stage = ContextVar('evaluation_stage', default='planner')


def payload(value):
    structured = getattr(value, 'structured_content', None)
    if structured is not None:
        return plain(structured)
    if isinstance(value, dict):
        return plain(value)
    content = getattr(value, 'content', [])
    texts = [getattr(c, 'text', '') for c in content if getattr(c, 'type', None) == 'text']
    try:
        return json.loads('\n'.join(texts))
    except (ValueError, TypeError):
        return {'text': '\n'.join(texts)}


class Recorder:
    def __init__(self, journal=None):
        self.journal=journal
        self.events = []
        self.began = time.monotonic()
        self.coverage = {'agent_stages': False, 'semantic_actions': False,
                         'mcp_tools': False, 'model_requests': False}

    @contextmanager
    def span(self, kind, name, arguments=None, stage=None):
        event = {'call_id': f'call_{len(self.events)+1:06d}', 'parent_call_id': _parent.get(),
                 'kind': kind, 'name': name, 'agent': stage or _stage.get(),
                 'arguments': plain(arguments or {}), 'started': time.monotonic()-self.began,
                 'status': 'running'}
        self.events.append(event)
        if self.journal:self.journal.append('span_start',event=event)
        parent_token = _parent.set(event['call_id'])
        stage_token = _stage.set(event['agent'])
        try:
            yield event
            if event['status'] == 'running':
                event['status'] = 'ok'
        except BaseException as exc:
            event['status'] = 'cancelled' if type(exc).__name__ == 'CancelledError' else 'error'
            event['error_type'] = type(exc).__name__
            event['error_metadata']={key:plain(getattr(exc,key,None)) for key in ('status_code','code','request_id')}
            event['error_frames']=[{'file':f.filename,'function':f.name,'line':f.lineno} for f in traceback.extract_tb(exc.__traceback__)]
            if isinstance(exc,(TypeError,AttributeError)):
                event['error_detail']=str(exc)
            # Do not serialize provider exceptions: they can contain request credentials.
            raise
        finally:
            event['finished'] = time.monotonic()-self.began
            event['elapsed_seconds'] = event['finished']-event['started']
            if self.journal:self.journal.append('span_end',event=event)
            _stage.reset(stage_token)
            _parent.reset(parent_token)

    async def agent_call(self, name, fn, *args, **kwargs):
        with self.span('agent', name, {'input': plain(args), 'kwargs':plain(kwargs)}, stage=name) as event:
            value = await fn(*args, **kwargs)
            event['output'] = sanitize(value)
            return value

    @contextmanager
    def instrument(self):
        from agents import Runner
        from agents.extensions.models.litellm_model import LitellmModel
        from agents.mcp import MCPServerStdio
        from agent.attribution_agent.tools import Investigation
        original_run, original_model, original_tool = Runner.run, LitellmModel.get_response, MCPServerStdio.call_tool
        recorder = self

        async def run(starting_agent, *args, **kwargs):
            name = getattr(starting_agent, 'name', 'unknown')
            stage = {'planner_router': 'router', 'planner_splitter': 'splitter',
                     'planner_memory': 'memory'}.get(name, name)
            with recorder.span('sdk_run', name, {'input':args[0] if args else kwargs.get('input')}, stage=stage) as event:
                result=await original_run(starting_agent, *args, **kwargs)
                event['output']={key:sanitize(getattr(result,key,None)) for key in
                    ('final_output','new_items','raw_responses','input_guardrail_results','output_guardrail_results')}
                event['usage']=sanitize(getattr(getattr(result,'context_wrapper',None),'usage',None))
                return result

        async def model(instance, *args, **kwargs):
            bound=inspect.signature(original_model).bind_partial(instance,*args,**kwargs)
            request={k:v for k,v in bound.arguments.items() if k not in ('self','instance')}
            with recorder.span('model', 'get_response', sanitize({'model':getattr(instance,'model',None),**request})) as event:
                result = await original_model(instance, *args, **kwargs)
                event['usage'] = sanitize(getattr(result, 'usage', None))
                event['output'] = sanitize(result)
                return result

        async def tool(instance, tool_name, arguments=None, *args, **kwargs):
            with recorder.span('tool', tool_name, arguments) as event:
                result = await original_tool(instance, tool_name, arguments, *args, **kwargs)
                event['output'] = payload(result)
                if getattr(result, 'is_error', getattr(result, 'isError', False)) or (isinstance(event['output'],dict) and 'error' in event['output']):
                    event['status'] = 'error'
                return result

        def action_wrapper(fn):
            async def wrapped(instance, *args, **kwargs):
                bound = inspect.signature(fn).bind(instance, *args, **kwargs)
                bound.apply_defaults()
                arguments = {k: v for k, v in bound.arguments.items() if k != 'self'}
                with recorder.span('action', fn.__name__, arguments, stage='attribution') as event:
                    result = await fn(instance, *args, **kwargs)
                    event['output'] = plain(result)
                    return result
            return wrapped

        original_finish = Investigation.finish
        def finish(instance, selections):
            with recorder.span('action', 'finish', {'selections': selections}, stage='attribution') as event:
                value = original_finish(instance, selections)
                event['output'] = sanitize(value)
                return value

        with ExitStack() as stack:
            stack.enter_context(patch.object(Runner, 'run', staticmethod(run)))
            stack.enter_context(patch.object(LitellmModel, 'get_response', model))
            stack.enter_context(patch.object(MCPServerStdio, 'call_tool', tool))
            for name in ('check_anomaly', 'decompose', 'drilldown', 'events', 'verify_event'):
                stack.enter_context(patch.object(Investigation, name, action_wrapper(getattr(Investigation, name))))
            stack.enter_context(patch.object(Investigation, 'finish', finish))
            self.coverage = dict.fromkeys(self.coverage, True)
            yield self


def tool_log(trace):
    return [e for e in trace.get('events', []) if e['kind'] == 'tool']
