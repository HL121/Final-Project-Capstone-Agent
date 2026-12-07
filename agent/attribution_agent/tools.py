"""Analysis operations over injected MCP callers; all numbers are calculated here."""

import statistics
import json
from datetime import date, timedelta

from .baseline import select_baselines
from .calculations import compare, finite, decompose_changes, rate_effects
from .models import AttributionResult, AttributionTask, Period
from .timing import INITIAL, LATER, UNVERIFIED, classify_event, daily_series, find_onset


# An event population must exceed its size share of a slice's change by this much
# (5 percentage points of the change) to count as specific to the change.
SPECIFICITY_MARGIN = 0.05


class Investigation:
    def __init__(self, task: AttributionTask, metrics_call, events_call):
        self.task, self.metrics_call, self.events_call = task, metrics_call, events_call
        self.result = AttributionResult(question=task.question or f"Why did {task.metric} change?",
                                        metric=task.metric,
                                        current_period=Period(start=task.start, end=task.end))
        self.definitions, self.cache = {}, {}
        self.reachable = {task.metric}
        self.history = []
        self.method = ""
        self.event_records = {}
        self.screens = {}
        self._screening = False

    async def definition(self, metric):
        if metric not in self.reachable:
            raise ValueError("Metric is not reachable from the requested metric's decomposition.")
        if metric not in self.definitions:
            payload = await self.metrics_call("get_metric", {"metric": metric})
            if "error" in payload:
                raise ValueError(payload["error"])
            self.definitions[metric] = payload
        return self.definitions[metric]

    async def query(self, metric, period, dimension=None, grain=None, filters=None):
        scope = tuple((k, tuple(v)) for k, v in sorted((filters or {}).items()))
        key = (metric, period.start, period.end, dimension, grain, scope)
        if key not in self.cache:
            payload = await self.metrics_call("query_metric", {
                "metric": metric, "start": period.start.isoformat(), "end": period.end.isoformat(),
                "dimension": dimension, "grain": grain, **({"filters": filters} if filters else {})})
            if "error" in payload:
                raise ValueError(payload["error"])
            if not payload.get("query_id") or not isinstance(payload.get("rows"), list):
                raise ValueError("Metric query returned incomplete evidence.")
            self.cache[key] = payload
        if self.cache[key]["query_id"] not in self.result.query_ids and not self._screening:
            self.result.query_ids.append(self.cache[key]["query_id"])
        return self.cache[key]

    async def observations(self, metric, dimension=None, filters=None):
        periods = [self.task, *self.history]
        results = [await self.query(metric, p, dimension, filters=filters) for p in periods]
        for period, payload in zip(periods, results):
            first = payload.get("observed_start")
            if first and period.start < date.fromisoformat(first):
                raise ValueError(f"{metric}: window {period.start} predates observed source history ({first}); cannot treat missing history as zero.")
        return results

    @staticmethod
    def scalar(payload):
        if len(payload["rows"]) != 1:
            raise ValueError("Expected one aggregate row, not a missing or ambiguous observation.")
        return finite(payload["rows"][0]["value"])

    async def check_anomaly(self):
        self.method, self.history = select_baselines(self.task)
        self.result.baseline_period = {
            "start": min(p.start for p in self.history).isoformat(),
            "end": max(p.end for p in self.history).isoformat(),
            "method": self.method, "aggregation": "mean_of_window_metrics",
            "windows": [p.model_dump(mode="json") for p in self.history]}
        meta = await self.definition(self.task.metric)
        cutoff = date.fromisoformat(meta["analysis_end"])
        if self.task.end > cutoff:
            raise ValueError(f"Target end exceeds exclusive data cutoff {cutoff}.")
        if self.task.metric in {"net_gmv", "return_rate"} and self.task.end > cutoff - timedelta(days=14):
            raise ValueError("Returns are incomplete in the last 14 days; choose an earlier window.")
        current = await self.query(self.task.metric, self.task)
        observations, history, reasons = [current], [], []
        for period in self.history:
            try:
                payload = await self.query(self.task.metric, period)
                observations.append(payload)
                if payload.get("observed_start") and period.start < date.fromisoformat(payload["observed_start"]):
                    raise ValueError("window_predates_observed_history")
                history.append(self.scalar(payload))
            except ValueError as exc:
                history.append(None)
                reasons.append(str(exc))
        self.result.anomaly = {
            **compare(self.scalar(current), history, baseline_reliable=not reasons, unreliable_reasons=reasons),
            "metric": self.task.metric, "query_id": current["query_id"],
            "query_ids": [p["query_id"] for p in observations],
            "threshold": 3}
        self.result.limitations.extend([
            "Anomaly score compares window levels with historical window levels; it is not the legacy weekly change score.",
            "Four historical windows provide a heuristic anomaly screen, not a calibrated significance test.",
            "Drilldowns have at most two dimension levels; overlapping paths cannot be added together.",
        ])
        if len(self.history) == 1:
            self.result.limitations.append("Explicit baseline defines change, but one observation cannot establish abnormality.")
        if self.result.anomaly["score"] is None:
            self.result.limitations.append("Anomaly score is unavailable because history has insufficient variation or observations.")
        return self.result.anomaly

    def add_step(self, step):
        step["step_id"] = f"step_{len(self.result.path) + 1}"
        self.result.path.append(step)
        return step

    async def decompose(self, metric, reason="", decomposition="primary"):
        meta = await self.definition(metric)
        spec = meta.get("decomposition_spec")
        formula = meta.get("decomposition")
        if decomposition != "primary":
            spec = next((a for a in meta.get("decomposition_alternatives", []) if a["id"] == decomposition), None)
            formula = spec.get("formula") if spec else None
        if not spec or spec["operator"] not in {"product", "sum", "ratio"}:
            raise ValueError("No supported structured decomposition with that ID.")
        parent = await self.observations(metric)
        factors, ids = [], [p["query_id"] for p in parent]
        for f in spec["factors"]:
            self.reachable.add(f["metric"])
            await self.definition(f["metric"])
            obs = await self.observations(f["metric"])
            ids += [p["query_id"] for p in obs]
            try:
                raw = [self.scalar(p) for p in obs]
            except ValueError:
                # No invented AOV/return rate when its population disappears.
                # An additive identity remains observable in this case.
                if decomposition != "additive" and any(a["id"] == "additive" for a in meta.get("decomposition_alternatives", [])):
                    step = await self.decompose(metric, reason, "additive")
                    step["fallback_from"] = decomposition
                    step["fallback_reason"] = "A factor is undefined; used the registered additive identity without imputing a rate."
                    return step
                raise
            if f["transform"] not in {"identity", "one_minus", "negate"}:
                raise ValueError("Unsupported factor transform.")
            transformed = ([1-v for v in raw] if f["transform"] == "one_minus" else
                           [-v for v in raw] if f["transform"] == "negate" else raw)
            factors.append((f, raw, transformed))
        computed = decompose_changes(spec["operator"], self.scalar(parent[0]), [self.scalar(p) for p in parent[1:]],
                                 [f[2][0] for f in factors],
                                 [[f[2][k] for f in factors] for k in range(1, len(parent))])
        if abs(computed["residual"]) > max(1e-6, abs(computed["absolute_change"]) * .01):
            self.result.limitations.append(
                f"{metric}: the decomposition leaves a residual larger than 1% of the observed change; "
                "factor contributions do not fully explain this window. See the step's residual and query_ids.")
        items = [{**c, "name": f[0]["metric"], "transform": f[0]["transform"],
                  "current_value": f[1][0], "baseline_value": statistics.mean(f[1][1:])}
                 for c, f in zip(computed.pop("items"), factors)]
        return self.add_step({"kind": "decompose", "metric": metric,
                              "formula": formula, "decomposition_id": decomposition, "exact": spec.get("exact", False),
                              "items": items,
                              "query_ids": list(dict.fromkeys(ids)), "reason": reason,
                              **computed, "contribution_target": metric})

    def target_conversion(self, metric):
        """Unit conversion from `metric` to the task metric along explicit decompose steps.

        At each level, a slice that explains g of a factor's own change is allocated the same share
        of that factor's contribution to its parent: g / Δfactor × contribution. Residuals of every
        level stay unallocated. Contribution percentages are never multiplied across levels.
        """
        chain, current, multiplier, seen = [], metric, 1.0, set()
        while current != self.task.metric:
            step = next((s for s in reversed(self.result.path) if s["kind"] == "decompose"
                         and any(i["name"] == current for i in s["items"])), None)
            if step is None or current in seen:
                return {"target_metric": self.task.metric, "multiplier": None, "chain": chain,
                        "status": "no_decomposition_path",
                        "reason": f"No decompose step links {current} to {self.task.metric}."}
            seen.add(current)
            factor = next(i for i in step["items"] if i["name"] == current)
            factor_change = factor["current_value"] - factor["baseline_value"]
            if abs(factor_change) < 1e-12:
                return {"target_metric": self.task.metric, "multiplier": None, "chain": chain,
                        "status": "factor_unchanged",
                        "reason": f"{current} has no net change; its contribution cannot be allocated to slices."}
            level = factor["contribution"] / factor_change
            multiplier *= level
            chain.append({"from_metric": current, "to_metric": step["metric"], "step_id": step["step_id"],
                          "decomposition_id": step["decomposition_id"], "formula": step["formula"],
                          "transform": factor["transform"], "factor_change": factor_change,
                          "factor_contribution": factor["contribution"], "parent_change": step["absolute_change"],
                          "parent_residual": step["residual"], "exact_formula": step["exact"],
                          "method": step["method"], "units_per_factor_unit": level})
            current = step["metric"]
        linear = all(c["method"] == "additive_factor_delta" for c in chain)
        approximate = any(not c["exact_formula"] for c in chain)
        return {"target_metric": self.task.metric, "multiplier": multiplier, "chain": chain,
                "status": ("same_metric" if not chain else "estimated_approximate_formula" if approximate
                           else "exact_additive" if linear else "estimated_proportional_allocation"),
                "residuals_retained": [{"metric": c["to_metric"], "residual": c["parent_residual"]} for c in chain],
                "note": ("Share of the target change attributed to this slice through this factor path. "
                         "It is not the slice's direct change in the target metric, which also includes "
                         "other factors and is a different quantity.")}

    async def drilldown(self, metric, dimension, reason="", parent_step_id="", parent_value=""):
        return self.add_step(await self._drill(metric, dimension, reason, parent_step_id, parent_value))

    async def screen_dimensions(self, metric=None):
        """Rank every allowed first-level dimension of a metric by how concentrated its change is.

        A cheap, code-only scan (no model call, no path step): it shows the model where the
        change sits before it spends steps, so it does not stop at the first two dimensions it
        happens to try. Screened queries enter the evidence only if a real drilldown reuses them.
        """
        metric = metric or self.task.metric
        if metric in self.screens:
            return self.screens[metric]
        meta = await self.definition(metric)
        rows = []
        self._screening = True
        try:
            for dimension in [d["name"] for d in meta.get("dimensions", [])]:
                try:
                    step = await self._drill(metric, dimension)
                except ValueError as exc:
                    rows.append({"dimension": dimension, "error": str(exc)})
                    continue
                items = step["items"]
                # Population share of each slice in the baseline: the denominator weight for
                # rates, the baseline level for additive metrics. A slice that takes far more
                # of the change than its size is a localized driver; a big slice taking a big
                # share of the change only reflects its size (e.g. the dominant browser).
                weighted = any("baseline_weight" in i for i in items)
                sizes = {i["name"]: (i.get("baseline_weight") if weighted else i.get("baseline_value")) or 0
                         for i in items}
                total_size = sum(abs(v) for v in sizes.values())
                best = None
                for i in items:
                    share = i["contribution_share"]
                    if share is None or not total_size:
                        continue
                    population = abs(sizes[i["name"]]) / total_size
                    excess = share - population
                    if best is None or excess > best["excess"]:
                        best = {"slice": i["name"], "contribution_share": share,
                                "population_share": population, "excess": excess}
                rows.append({"dimension": dimension, "slices": len(items), **(best or {}),
                             "_items": {i["name"]: i["contribution_share"] for i in items}})
        finally:
            self._screening = False
        rows.sort(key=lambda r: -(r.get("excess") if r.get("excess") is not None else -9))
        self.screens[metric] = rows
        return rows

    async def _drill(self, metric, dimension, reason="", parent_step_id="", parent_value="", filters=None):
        """One drilldown computation. `filters` (internal) drills inside a population directly."""
        meta = await self.definition(metric)
        if dimension not in {d["name"] for d in meta["dimensions"]}:
            raise ValueError("Dimension is not allowed for this metric.")
        filters, depth = dict(filters or {}), 2 if filters else 1
        if parent_step_id:
            parent = next((p for p in self.result.path if p["step_id"] == parent_step_id), None)
            if not parent or parent["kind"] != "drilldown" or parent["metric"] != metric:
                raise ValueError("Cross-drilldown requires an existing depth-1 DRILLDOWN of the same metric, not a decompose step. For a first-level drilldown leave parent_step_id and parent_value empty; see valid_cross_parents.")
            if parent.get("depth", 1) >= 2:
                raise ValueError("At most two drilldown levels are allowed.")
            if dimension == parent["dimension"]:
                raise ValueError("The second level must use a different dimension.")
            item = next((i for i in parent["items"] if i["name"] == parent_value), None)
            if item is None:
                raise ValueError("The parent slice must exist in the cited parent step.")
            filters = {parent["dimension"]: [item["slice"]]}
            depth = 2
        elif parent_value:
            raise ValueError("parent_value requires parent_step_id.")
        observations = await self.observations(metric, dimension, filters)
        totals = await self.observations(metric, filters=filters)
        target = compare(self.scalar(totals[0]), [self.scalar(p) for p in totals[1:]])
        maps = [{r["dimension_value"]: r["value"] for r in p["rows"]} for p in observations]
        ids = [p["query_id"] for p in observations + totals]
        weight_maps = None
        if meta.get("aggregation_type") == "weighted_mean":
            weight = meta.get("weight_metric")
            if not weight:
                raise ValueError("Weighted mean metric lacks a registered denominator.")
            weights = await self.observations(weight, dimension, filters)
            ids += [p["query_id"] for p in weights]
            weight_maps = [{r["dimension_value"]: finite(r["value"]) for r in p["rows"]} for p in weights]
            weight_totals = [sum(m.values()) for m in weight_maps]
            if any(w <= 0 for w in weight_totals):
                raise ValueError("Cannot calculate rate contributions with an empty denominator.")
        elif meta.get("aggregation_type") != "additive":
            raise ValueError("Unsupported metric aggregation type.")
        # Whole-population view: the same cross slice measured against the site-wide change.
        population = target
        population_weights = weight_totals if weight_maps is not None else None
        if filters:
            whole = await self.observations(metric)
            ids += [p["query_id"] for p in whole]
            population = compare(self.scalar(whole[0]), [self.scalar(p) for p in whole[1:]])
            if weight_maps is not None:
                whole_weights = await self.observations(meta["weight_metric"])
                ids += [p["query_id"] for p in whole_weights]
                population_weights = [self.scalar(p) for p in whole_weights]
                if any(w <= 0 for w in population_weights):
                    raise ValueError("Cannot calculate whole-population contributions with an empty denominator.")
        population_change = population["absolute_change"]
        items = []
        for value in set().union(*(set(m) for m in maps)):
            vals = [m.get(value) for m in maps]
            if weight_maps is None:
                vals = [0.0 if value not in m else finite(v) for m, v in zip(maps, vals)]
                contribution = vals[0] - statistics.mean(vals[1:])
                global_contribution = contribution  # additive deltas do not depend on the population
                details = {}
            else:
                rate = composition = 0.0
                for k in range(1, len(maps)):
                    a, b = rate_effects(vals[k], vals[0],
                                        weight_maps[k].get(value, 0) / weight_totals[k],
                                        weight_maps[0].get(value, 0) / weight_totals[0])
                    rate += a / len(self.history)
                    composition += b / len(self.history)
                contribution = rate + composition
                global_contribution = contribution
                if filters:
                    # Same symmetric rate/mix split, with the cross slice's share of the WHOLE population.
                    # Summed over every cell of every parent, these reconcile to the site-wide change.
                    global_contribution = 0.0
                    for k in range(1, len(maps)):
                        a, b = rate_effects(vals[k], vals[0],
                                            weight_maps[k].get(value, 0) / population_weights[k],
                                            weight_maps[0].get(value, 0) / population_weights[0])
                        global_contribution += (a + b) / len(self.history)
                details = {"rate_effect": rate, "mix_effect": composition,
                           "current_weight": weight_maps[0].get(value, 0),
                           "baseline_weight": statistics.mean(m.get(value, 0) for m in weight_maps[1:]),
                           "missing_rate_convention": "absent slices assigned to composition"}
            baseline = statistics.mean(finite(v) for v in vals[1:]) if all(v is not None for v in vals[1:]) else None
            items.append({"name": "(unknown)" if value is None else str(value), "slice": value,
                          "current_value": vals[0], "baseline_value": baseline,
                          "change_pct": vals[0] / baseline - 1 if baseline and vals[0] is not None else None,
                          "contribution": contribution,
                          "contribution_share": contribution / target["absolute_change"]
                          if abs(target["absolute_change"]) > 1e-12 else None,
                          "local_contribution": contribution,
                          "global_contribution": global_contribution,
                          "global_contribution_share": global_contribution / population_change
                          if abs(population_change) > 1e-12 else None, **details})
        conversion = self.target_conversion(metric)
        for i in items:
            i["target_contribution"] = (i["global_contribution"] * conversion["multiplier"]
                                        if conversion["multiplier"] is not None else None)
        items.sort(key=lambda i: (-abs(i["contribution"]), i["name"]))
        residual = target["absolute_change"] - sum(i["contribution"] for i in items)
        # Keep full evidence locally. The model sees a bounded preview in snapshot().
        return ({"kind": "drilldown", "metric": metric, "dimension": dimension,
                              "items": items, "query_ids": list(dict.fromkeys(ids)), "reason": reason,
                              "depth": depth, "filters": filters, "parent_step_id": parent_step_id or None,
                              "parent_value": parent_value or None,
                              "contribution_scope": "within_parent_slice" if filters else "whole_population",
                              "absolute_change": target["absolute_change"], "residual": residual,
                              "population_change": population_change, "target_conversion": conversion,
                              "contribution_definitions": {
                                  "local_contribution": "share of the change inside the parent population "
                                                        "(equals global at depth 1)",
                                  "global_contribution": "the same slice measured against the whole-population "
                                                         "change, with whole-population denominators",
                                  "target_contribution": "global_contribution converted along the decompose "
                                                         "chain into units of the task metric; see target_conversion"},
                              "contribution_target": metric,
                              "method": "symmetric_rate_mix" if weight_maps else "additive_slice_delta"})

    async def events(self, metric, dimension, value, step_id=""):
        step = next((s for s in reversed(self.result.path) if s["kind"] == "drilldown"
                     and s["metric"] == metric and s["dimension"] == dimension
                     and (not step_id or s["step_id"] == step_id)
                     and any(i["name"] == value for i in s["items"])), None)
        if step is None:
            raise ValueError("Localize an exact slice before searching its events.")
        item = next(i for i in step["items"] if i["name"] == value)
        # One-time changes can precede the target. Use a disclosed, bounded 7-day lookback.
        bounds = {"start": (self.task.start - timedelta(days=7)).isoformat(),
                  "end": self.task.end.isoformat()}
        payload = await self.events_call("search_events", bounds)
        if "error" in payload:
            raise ValueError(payload["error"])
        trend_period = Period(start=self.task.start - timedelta(days=7), end=self.task.end)
        filters = step.get("filters", {})
        trend = await self.query(metric, trend_period, dimension, "day", filters)
        points = [r for r in trend["rows"] if r["dimension_value"] == item["slice"]]
        query_ids = [trend["query_id"]]
        meta = await self.definition(metric)
        if meta.get("weight_metric"):
            denominator = await self.query(meta["weight_metric"], trend_period, dimension, "day", filters)
            query_ids.append(denominator["query_id"])
            sizes = {r["date"]: r["value"] for r in denominator["rows"]
                     if r["dimension_value"] == item["slice"]}
            points = [{**r, "denominator": sizes.get(r["date"])} for r in points]
        weighted = bool(meta.get("weight_metric"))
        series = daily_series(points, trend_period.start, trend_period.end, weighted)
        reference = item.get("baseline_value")
        if reference is not None and not weighted:
            reference = reference / self.task.days  # window total -> daily level
        change = (item["current_value"] - item["baseline_value"]
                  if item.get("current_value") is not None and item.get("baseline_value") is not None
                  else item["contribution"])
        direction = (change > 0) - (change < 0)
        onset = find_onset(series, self.task.start, reference, direction, meta.get("unit"), weighted)
        found = []
        for event in payload["events"]:
            scope = event.get("scope") or {}
            investigated_scope = {**filters, dimension: [item["slice"]]}
            shared = set(scope) & set(investigated_scope)
            conflict = any(not {str(v).lower() for v in scope[d]} &
                           {str(v).lower() for v in investigated_scope[d]} for d in shared)
            scope_match = ("conflicting_slice" if conflict else "sitewide" if not scope else
                           "matching_slice" if set(scope) <= set(investigated_scope) else
                           "other_dimension_unverified")
            timing = classify_event(event, onset, series, direction)
            role = "excluded_scope_conflict" if conflict else timing["role"]
            found.append({**event, "scope_match": scope_match, "timing": timing, "role": role,
                          "interpretation": "candidate association, not confirmed causation"})
            self.event_records[(step["step_id"], event["event_id"])] = found[-1]
            self.rule_out(step, item, found[-1])
        # Opaque IDs cannot distinguish otherwise identical public evidence.
        groups = {}
        for event in found:
            identity=json.dumps({k:v for k,v in event.items() if k not in
                ('event_id','source_ref','scope_match','timing','role','interpretation')},sort_keys=True,default=str)
            groups.setdefault(identity,[]).append(event)
        for group in groups.values():
            if len(group)>1:
                for event in group:
                    event['indistinguishable_event_ids']=sorted(e['event_id'] for e in group)
                    event['identity_status']='indistinguishable_public_evidence'
        record = {"metric": metric, "dimension": dimension, "value": value,
                  "step_id": step["step_id"], "filters": filters,
                  "search_period": bounds, "lookback_days": 7, "events": found, "onset": onset,
                  "daily_trend": points, "query_ids": query_ids}
        self.result.event_searches.append(record)
        return record

    async def verify_event(self, step_id, event_id):
        """Validate an event's declared population using the original target metric."""
        event=self.event_records.get((step_id,event_id))
        step=next((s for s in self.result.path if s['step_id']==step_id and s['kind']=='drilldown'),None)
        if event is None or step is None:raise ValueError('Retrieve this event for an existing slice first.')
        search=next((r for r in self.result.event_searches if r['step_id']==step_id
                     and any(e['event_id']==event_id for e in r['events'])),None)
        if search is None:raise ValueError('No event-search evidence for the selected step.')
        item=next(i for i in step['items'] if i['name']==search['value'])
        selected={**step.get('filters',{}),step['dimension']:[item['slice']]}
        declared=event.get('scope') or {}
        if any(not set(v)&set(selected[d]) for d,v in declared.items() if d in selected):
            event['scope_validation']={'status':'conflicting_scope'}
            return event['scope_validation']
        scope={**selected,**declared}
        meta=await self.definition(self.task.metric)
        allowed={d['name'] for d in meta['dimensions']}
        if len(scope)>2 or not set(scope)<=allowed:
            event['scope_validation']={'status':'unsupported_scope','requested_scope':scope,
                'reason':'Cannot validate the full selected population within the registered two-dimension contract.'}
            return event['scope_validation']
        observations=await self.observations(self.task.metric,filters=scope)
        measured=compare(self.scalar(observations[0]),[self.scalar(p) for p in observations[1:]])
        period=Period(start=self.task.start-timedelta(days=7),end=self.task.end)
        trend=await self.query(self.task.metric,period,grain='day',filters=scope)
        points=trend['rows'];ids=[p['query_id'] for p in observations]+[trend['query_id']]
        weighted=bool(meta.get('weight_metric'))
        if weighted:
            denominator=await self.query(meta['weight_metric'],period,grain='day',filters=scope)
            sizes={p['date']:p['value'] for p in denominator['rows']}
            points=[{**p,'denominator':sizes.get(p['date'])} for p in points]
            ids.append(denominator['query_id'])
        series=daily_series(points,period.start,period.end,weighted)
        delta=measured['absolute_change'];direction=(delta>0)-(delta<0)
        reference=measured['baseline_value'] if weighted else measured['baseline_value']/self.task.days
        onset=find_onset(series,self.task.start,reference,direction,meta.get('unit'),weighted)
        timing=classify_event(event,onset,series,direction)
        driver=item.get('target_contribution')
        same_direction=driver is not None and driver*delta>0
        status='supported' if same_direction and timing['role']!=UNVERIFIED else 'inconclusive'
        # The event's own dimension may localize the change better than the selected slice
        # (e.g. a Jeans event checked inside a Chrome slice). Then the slice is the wrong
        # explanation of the main change, even if the event is visible inside it.
        relocalize=None
        task_change=self.result.anomaly.get('absolute_change') or 0
        selected_share=(driver/task_change) if driver is not None and abs(task_change)>1e-12 else None
        screen={r['dimension']:r for r in self.screens.get(self.task.metric,[])}
        for dim,values in declared.items():
            if dim in selected or dim not in screen:continue
            shares=screen[dim].get('_items',{})
            best=max((shares.get(str(v)) or 0 for v in values),default=0)
            if selected_share is not None and best>abs(selected_share)+1e-9:
                relocalize={'dimension':dim,'values':values,'event_scope_share':best,
                            'selected_slice_share':selected_share,
                            'hint':f'Drill {self.task.metric} by {dim}: the event scope explains more of the change than the selected slice.'}
                status='better_localized_by_event_scope'
        # Specificity: the event population must take a larger share of the selected slice's
        # change than its size. Otherwise the event scope only moved with the rest of the slice
        # (e.g. Jeans rose on every browser, so a Safari release explains nothing extra).
        specificity=None
        if status=='supported':
            for dim,values in declared.items():
                if dim in selected:continue
                inside=await self._drill(self.task.metric,dim,filters=selected)
                ids+=inside['query_ids']
                for qid in inside['query_ids']:
                    if qid not in self.result.query_ids:self.result.query_ids.append(qid)
                wanted={str(v) for v in values}
                hits=[i for i in inside['items'] if i['name'] in wanted]
                weighted_items=any('baseline_weight' in i for i in inside['items'])
                size=lambda i:abs((i.get('baseline_weight') if weighted_items else i.get('baseline_value')) or 0)
                total_size=sum(size(i) for i in inside['items'])
                share=sum(i['contribution_share'] or 0 for i in hits)
                population=(sum(size(i) for i in hits)/total_size) if total_size else None
                excess=share-population if population is not None else None
                specificity={'dimension':dim,'values':values,'within':selected,
                             'event_scope_share_of_slice_change':share,
                             'event_scope_population_share':population,'excess':excess,
                             'meaning':'share of the selected slice change taken by the event population minus its size'}
                if excess is None or excess<=SPECIFICITY_MARGIN:
                    status='not_disproportionate'
        validation={'status':status,'relocalize':relocalize,'specificity':specificity,
            'metric':self.task.metric,'filters':scope,'comparison':measured,'onset':onset,'timing':timing,
            'direction_matches_driver':same_direction,'daily_trend':points,'query_ids':ids,
            'interpretation':'Observed population/time consistency only; not proof of event causality.'}
        event['scope_validation']=validation
        return validation


    def rule_out(self, step, item, event):
        """Record code-decided exclusions. A later event is excluded only as the initial cause."""
        if event["role"] == "excluded_scope_conflict":
            investigated = {**step.get("filters", {}), step["dimension"]: [item["name"]]}
            excluded_as = "cause"
            reason = f"Declared scope {event.get('scope')} conflicts with the investigated slice {investigated}."
            still_possible = None
        elif event["role"] == LATER:
            excluded_as, reason = "initial_cause", event["timing"]["reason"]
            still_possible = "later_influence (aggravation or recovery after the onset)"
        else:
            return
        key = (step["step_id"], event["event_id"])
        if any((r["step_id"], r["event_id"]) == key for r in self.result.ruled_out):
            return
        self.result.ruled_out.append({
            "event_id": event["event_id"], "title": event.get("title"), "start_at": event.get("start_at"),
            "step_id": step["step_id"], "metric": step["metric"], "dimension": step["dimension"],
            "slice": item["name"], "filters": step.get("filters", {}), "ruled_out_as": excluded_as,
            "reason": reason, "still_possible_as": still_possible, "decided_by": "code"})

    @staticmethod
    def _search_preview(record):
        """Event search as the model sees it: validation details without raw daily series."""
        events = []
        for event in record["events"]:
            event = dict(event)
            validation = event.get("scope_validation")
            if isinstance(validation, dict):
                event["scope_validation"] = {k: v for k, v in validation.items()
                                             if k not in ("daily_trend", "query_ids")}
            events.append(event)
        return {**record, "events": events}

    def snapshot(self):
        steps = []
        for step in self.result.path:
            items = step["items"]
            steps.append({**step, "items": items[:5], "total_slices": len(items),
                          "other_contribution": sum(i["contribution"] for i in items[5:])})
        return {"task": self.task.model_dump(mode="json"), "anomaly": self.result.anomaly,
                "definitions": self.definitions, "path": steps,
                "event_searches": [self._search_preview(r) for r in self.result.event_searches],
                "verified_events": [{"step_id": sid, "event_id": eid,
                                     **{k: e["scope_validation"].get(k) for k in ("status", "relocalize")}}
                                    for (sid, eid), e in self.event_records.items() if e.get("scope_validation")],
                "limitations": self.result.limitations,
                "dimension_screen": {m: [{k: (round(v, 4) if isinstance(v, float) else v)
                                          for k, v in r.items() if k != "_items"} for r in rows[:6]]
                                     for m, rows in self.screens.items()},
                "valid_cross_parents": [
                    {"step_id":s["step_id"],"metric":s["metric"],"dimension":s["dimension"],
                     "values":[i["name"] for i in s["items"][:5]],
                     "next_dimensions":[d["name"] for d in self.definitions.get(s["metric"],{}).get("dimensions",[]) if d["name"]!=s["dimension"]]}
                    for s in self.result.path if s["kind"]=="drilldown" and s.get("depth",1)==1]}

    def finish(self, selections):
        causes = []
        if not selections:
            # Preserve measured evidence even when the model abandons event attribution.
            from .models import CauseSelection
            # Prefer a site-wide (depth-1) slice of the target metric: a cross-drilldown only
            # explains its parent slice and would understate or misplace the main driver.
            drills=[s for s in self.result.path if s['kind']=='drilldown']
            step=(next((s for s in drills if s.get('depth',1)==1 and s['metric']==self.task.metric),None)
                  or next((s for s in reversed(drills) if s.get('depth',1)==1),None)
                  or (drills[-1] if drills else None))
            if step:
                selections=[CauseSelection(step_id=step['step_id'],item_name=i['name'],
                    reason='Computed numerical driver only; an external business cause is not confirmed.')
                    for i in step['items'][:3] if abs(i['contribution'])>1e-12]
        for selected in selections:
            step = next((s for s in self.result.path if s["step_id"] == selected.step_id), None)
            if not step or step["kind"] != "drilldown":
                raise ValueError("A cause must cite an existing drilldown step.")
            item = next((i for i in step["items"] if i["name"] == selected.item_name), None)
            if not item or abs(item["contribution"]) < 1e-12:
                raise ValueError("A cause must cite an existing nonzero slice contribution.")
            evidence = next((e for e in self.result.event_searches if e["step_id"] == step["step_id"]
                             and e["value"] == item["name"]), None)
            checked=evidence is not None
            if not checked:
                evidence={'query_ids':[],'onset':None}
                note='Some numerical drivers have not had their public events checked; no business cause is confirmed for them.'
                if note not in self.result.limitations:self.result.limitations.append(note)
            events = []
            for eid in dict.fromkeys(selected.event_ids):
                event = self.event_records.get((step["step_id"], eid))
                if not event or event["scope_match"] == "conflicting_slice":
                    other = next((sid for (sid, e) in self.event_records if e == eid), None)
                    if not event and other:
                        raise ValueError(f"Event {eid} was retrieved for {other}, not {step['step_id']}. Run "
                                         f"events(metric={step['metric']}, dimension={step['dimension']}, "
                                         f"value={selected.item_name}, step_id={step['step_id']}) first, "
                                         "or cite the slice of the step where it was retrieved.")
                    raise ValueError("Selected event is missing or has a conflicting scope.")
                if (event.get('scope_validation') or {}).get('status')=='not_disproportionate':
                    raise ValueError(f"Event {eid} is not specific to the change of {selected.item_name}: its "
                                     "population changed no more than the rest of the slice. Remove it.")
                events.append(event)
            unverified_scope=[e for e in events if e.get('scope_match')=='other_dimension_unverified'
                              and e.get('scope_validation',{}).get('status')!='supported']
            ambiguous=any(e.get('indistinguishable_event_ids') for e in events)
            by_role = {r: [e["event_id"] for e in events if e["role"] == r] for r in (INITIAL, LATER, UNVERIFIED)}
            confidence = ("candidate" if by_role[INITIAL] else
                          "candidate_timing_unverified" if by_role[UNVERIFIED] else
                          "later_influence_only" if by_role[LATER] else "numerical_driver_only")
            if unverified_scope:confidence='candidate_scope_unverified'
            if ambiguous:confidence='candidate_ambiguous_identity'
            conversion = self.target_conversion(step["metric"])
            causes.append({"metric": step["metric"], "dimension": step["dimension"],
                           **item,
                           "target_metric": self.task.metric,
                           "target_contribution": (item["global_contribution"] * conversion["multiplier"]
                                                   if conversion["multiplier"] is not None else None),
                           "target_conversion": conversion, "step_id": step["step_id"], "reason": selected.reason,
                           "contribution_target": step["metric"], "related_events": events,
                           "initial_cause_candidates": by_role[INITIAL],
                           "later_influence_candidates": by_role[LATER],
                           "timing_unverified_events": by_role[UNVERIFIED],
                           "onset": evidence.get("onset"),
                           "filters": step.get("filters", {}), "depth": step.get("depth", 1),
                           "contribution_scope": step["contribution_scope"],
                           "confidence": confidence,
                           "event_check_status":'checked' if checked else 'not_checked',
                           "business_cause_confirmed":False,
                           "event_scope_status":'unverified' if unverified_scope else 'matched' if events else 'no_association',
                           "ambiguous_event_groups":[e['indistinguishable_event_ids'] for e in events if e.get('indistinguishable_event_ids')],
                           "query_ids": list(dict.fromkeys(step["query_ids"] + evidence["query_ids"]))})
        self.result.root_causes = causes
        self.result.numerical_drivers = causes
        self.result.business_evidence_status=('ambiguous' if any(c['ambiguous_event_groups'] for c in causes) else
            'unverified_scope' if any(c['event_scope_status']=='unverified' for c in causes) else
            'candidate_associations' if any(c['related_events'] for c in causes) else
            'not_checked' if any(c['event_check_status']=='not_checked' for c in causes) else 'not_identified')
        self.result.status = "ok" if causes else "inconclusive"
        self.result.query_ids = list(dict.fromkeys(self.result.query_ids))
        return self.result
