"""Number formats, chart specs and the HTML page of a report.

- format_number: how a number looks; the LLM only copies raw values.
- resolve_chart: turns the LLM's chart choice into a Vega-Lite spec whose data is
  copied from the input by code, so no chart number passes through the model.
  Bars with negative values are drawn horizontally around a zero line (negative to
  the left), so a drop never hangs down from the top of the chart.
- render_html: one standalone page. The overview lists every section and links to it.
  Every number links to its query in the appendix.

Colors follow the dataviz reference palette.
"""

import html
import json
import re
from typing import Any

# --------------------------------------------------------------------------- numbers


def format_number(value: float, unit: str) -> str:
    if unit == "pp":
        return f"{value * 100:.2f} percentage points"
    if unit == "pct":
        # Always two decimals so levels, relative changes and shares read precisely (24.23%).
        return f"{value * 100:.2f}%"
    if unit == "currency":
        sign = "-" if value < 0 else ""
        amount = abs(value)
        return f"{sign}${amount:,.0f}" if amount >= 1000 else f"{sign}${amount:,.2f}"
    if unit == "count":
        return f"{round(value):,}"
    return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:,.2f}"


def axis_format(unit: str, values: list[float]) -> str:
    """d3-format for axis ticks: compact, precise enough for the data's range."""
    largest = max((abs(v) for v in values if v is not None), default=0)
    if unit == "pct":
        return ".2~%" if largest < 0.01 else ".1~%"
    if unit == "currency":
        return "$,.2f" if largest < 100 else ("$,.0f" if largest < 10000 else "$.3~s")
    if unit == "count":
        return ",d" if largest < 10000 else ".3~s"
    return ",.3~f" if largest < 10 else ".3~s"


# --------------------------------------------------------------------------- charts

BLUE, BLUE_LIGHT = "#257de0", "#b6d5f8"
RED, RED_LIGHT = "#ec4647", "#f7c1c1"
ORANGE = "#f47230"
GRAY_TOTAL = "#8c8c8c"
KIND_COLORS = {"increase": BLUE, "decrease": RED, "total": GRAY_TOTAL}
SERIES = [BLUE, ORANGE, "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", RED]
TEXT, TEXT_2, GRID, AXIS = "#1f2329", "#646a73", "#eef0f3", "#d0d3d9"
FONT = "Inter, system-ui, -apple-system, 'Segoe UI', sans-serif"
DATE_VALUE = re.compile(r"^\d{4}-\d{2}-\d{2}")

CHART_TEXT = {"increase": "Positive impact", "decrease": "Negative impact", "total": "Total change",
              "residual": "Other effects", "baseline": "Baseline"}

# Business names and definitions of the registry metrics and dimensions. Reports use these
# instead of field names; data/metric_registry.json stays the source of the calculation.
METRICS = {
    "paid_gmv": ("Paid GMV", "Value of items in non-cancelled orders."),
    "net_gmv": ("Net GMV", "Paid GMV minus returned items."),
    "orders": ("Orders", "Number of non-cancelled orders."),
    "sessions": ("Sessions", "Number of site visits, including guest visits."),
    "conversion_rate": ("Conversion rate", "Share of sessions that lead to a purchase."),
    "gross_gmv": ("Gross GMV", "Value of items in all orders, including cancelled ones."),
    "value_per_item": ("Value per item", "Average sale price of an ordered item."),
    "cancel_rate": ("Cancellation rate", "Share of gross GMV in cancelled orders."),
    "return_rate": ("Return rate", "Share of paid GMV that has been returned."),
    "aov": ("Average order value", "Paid GMV per non-cancelled order."),
    "items_per_order": ("Items per order", "Average number of items per non-cancelled order."),
    "paid_value_per_item": ("Paid value per item", "Average sale price of items in non-cancelled orders."),
    "gross_margin": ("Gross margin", "Sales minus product cost, over non-cancelled orders."),
    "margin_rate": ("Margin rate", "Gross margin as a share of paid GMV."),
    "new_users": ("New users", "Users who signed up in the period."),
    "buyers": ("Buyers", "Users with at least one non-cancelled order."),
    "repeat_purchase_rate": ("Repeat purchase rate", "Share of buyers who ordered again after their first order."),
    "gross_items": ("Items ordered", "Number of items ordered, including cancelled orders."),
    "paid_items": ("Paid items", "Number of items in non-cancelled orders."),
    "cancelled_gmv": ("Cancelled GMV", "Value of items in cancelled orders."),
    "returned_gmv": ("Returned GMV", "Value of items returned so far, for orders placed in the period."),
    "paid_cost": ("Product cost", "Product cost of items in non-cancelled orders."),
    "converted_sessions": ("Converted sessions", "Number of sessions that include a purchase."),
    "repeat_buyers": ("Repeat buyers", "Buyers who ordered again after their first order."),
}
DIMENSIONS = {
    "browser": "Browser", "session_channel": "Visit channel", "visitor_type": "Visitor type",
    "gender": "Gender", "age_group": "Age group", "country": "Country",
    "acquisition_channel": "Acquisition channel", "customer_type": "Customer type",
    "category": "Category", "department": "Department", "brand": "Brand",
    "distribution_center": "Distribution center",
}


def display_name(code: str | None) -> str:
    """Business name of a metric or dimension code; other values are returned unchanged."""
    if code in METRICS:
        return METRICS[code][0]
    if code in DIMENSIONS:
        return DIMENSIONS[code]
    return "" if code is None else str(code)


def glossary() -> dict[str, str]:
    return {code: display_name(code) for code in [*METRICS, *DIMENSIONS]}


CONFIG = {
    "background": None,
    "font": FONT,
    "view": {"stroke": None},
    "padding": {"left": 4, "right": 12, "top": 8, "bottom": 4},
    "axis": {"labelColor": TEXT_2, "titleColor": TEXT_2, "gridColor": GRID, "domain": False,
             "tickColor": AXIS, "ticks": False, "labelFontSize": 11, "labelPadding": 6,
             "titleFontSize": 11, "titleFontWeight": "normal"},
    "axisBand": {"grid": False},
    "legend": {"orient": "top", "labelColor": TEXT_2, "labelFontSize": 11, "title": None,
               "symbolType": "square", "symbolSize": 90},
    "range": {"category": SERIES},
    "bar": {"cornerRadiusEnd": 4},
    "line": {"strokeWidth": 2},
    "point": {"size": 64, "filled": True},
    "text": {"fontSize": 11, "color": TEXT},
}


def resolve_chart(chart, block: dict[str, Any], chart_id: str) -> dict[str, Any]:
    """Build the final chart entry of the report from the LLM's choice and the input data."""
    entry = {
        "chart_id": chart_id,
        "chart_type": chart.chart_type,
        "title": chart.title,
        "caption": chart.caption,
        "axis_title": chart.axis_title,
        "unit": chart.unit,
        "data_ref": chart.data.model_dump(),
        "query_ids": block["query_ids"],
        "x": chart.x, "y": chart.y, "series": chart.series,
        "highlight": chart.highlight,
        "vega_lite": None,
        "table": None,
    }
    records = [dict(r) for r in block["records"]]
    for r in records:
        if r.get(chart.x) in METRICS:
            r[chart.x] = display_name(r[chart.x])
    chart = chart.model_copy(update={"highlight": [display_name(h) for h in chart.highlight]})
    block = {**block, "records": records}
    if chart.chart_type == "table":
        columns = list(records[0]) if records else []
        entry["table"] = {"columns": [display_name(c) for c in columns],
                          "rows": [[r.get(c) for c in columns] for r in records]}
        return entry
    text = CHART_TEXT
    if chart.chart_type == "waterfall":
        entry["vega_lite"] = waterfall_spec(chart, block, text)
    elif chart.chart_type == "line":
        entry["vega_lite"] = line_spec(chart, block, records, text)
    elif chart.chart_type in ("grouped_bar", "stacked_bar"):
        entry["vega_lite"] = multi_bar_spec(chart, [r for r in records if r.get(chart.y) is not None])
    else:
        entry["vega_lite"] = bar_spec(chart, [r for r in records if r.get(chart.y) is not None])
    if chart.unit=='pp' and entry['vega_lite']:
        def patch_axes(node):
            if isinstance(node,dict):
                if node.get('type')=='quantitative' and isinstance(node.get('axis'),dict):
                    node['axis'].pop('format',None)
                    node['axis']['labelExpr']="format(datum.value * 100, '.2~f') + ' pp'"
                for value in node.values():patch_axes(value)
            elif isinstance(node,list):
                for value in node:patch_axes(value)
        patch_axes(entry['vega_lite'])
    return entry


def _base(height: int) -> dict[str, Any]:
    return {"$schema": "https://vega.github.io/schema/vega-lite/v5.json",
            "width": "container", "height": height, "config": CONFIG,
            "autosize": {"type": "fit-x", "contains": "padding"}}


def _padded_domain(lows: list[float], highs: list[float], room: float = 0.28) -> list[float]:
    """Domain that includes zero and leaves room for value labels at the bar ends."""
    lo, hi = min([0.0, *lows]), max([0.0, *highs])
    span = (hi - lo) or 1.0
    return [lo - room * span if lo < 0 else 0.0, hi + room * span if hi > 0 else 0.0]


def _label_layers(x_field: str, y_field: str, y_sort: dict) -> list[dict[str, Any]]:
    """Value labels just outside each horizontal bar: left of negative bars, right of positive."""
    layers = []
    for negative in (True, False):
        layers.append({
            "transform": [{"filter": f"datum._neg == {str(negative).lower()}"}],
            "mark": {"type": "text", "align": "right" if negative else "left",
                     "dx": -6 if negative else 6, "fontWeight": 500},
            "encoding": {"y": {"field": y_field, "type": "nominal", "sort": y_sort, "title": None},
                         "x": {"field": x_field, "type": "quantitative"},
                         "text": {"field": "_label"}}})
    return layers


def bar_spec(chart, records: list[dict]) -> dict[str, Any]:
    """One measure across categories. Any negative value -> horizontal bars around zero."""
    values = [float(r[chart.y]) for r in records]
    has_negative = any(v < 0 for v in values)
    longest = max((len(str(r.get(chart.x))) for r in records), default=0)
    horizontal = has_negative or len(records) > 6 or longest > 12

    if chart.sort == "none":
        order = list(range(len(records)))
    elif has_negative:   # biggest movers first, whichever their sign
        order = sorted(range(len(records)), key=lambda i: -abs(values[i]))
    else:
        order = sorted(range(len(records)), key=lambda i: values[i], reverse=chart.sort == "desc")
    rank = {i: n for n, i in enumerate(order)}

    for i, r in enumerate(records):
        v = values[i]
        emphasised = not chart.highlight or str(r.get(chart.x)) in chart.highlight
        r.update(_order=rank[i], _neg=v < 0, _label=format_number(v, chart.unit),
                 _color=(RED if v < 0 else BLUE) if emphasised else (RED_LIGHT if v < 0 else BLUE_LIGHT))

    fmt = axis_format(chart.unit, values)
    sort = {"field": "_order", "op": "min", "order": "ascending"}
    category = {"field": chart.x, "type": "nominal", "sort": sort, "title": None,
                "axis": {"labelLimit": 180, "labelColor": TEXT}}
    tooltip = [{"field": chart.x, "type": "nominal", "title": chart.x},
               {"field": "_label", "title": chart.axis_title}]

    if horizontal:
        measure = {"field": chart.y, "type": "quantitative", "title": chart.axis_title,
                   "scale": {"domain": _padded_domain(values, values), "nice": False},
                   "axis": {"format": fmt, "tickCount": 5}}
        spec = _base(max(120, 36 * len(records) + 30))
        spec["data"] = {"values": records}
        spec["layer"] = [
            {"mark": {"type": "bar", "height": {"band": 0.62}},
             "encoding": {"y": category, "x": measure,
                          "color": {"field": "_color", "type": "nominal", "scale": None},
                          "tooltip": tooltip}},
            *_label_layers(chart.y, chart.x, sort),
        ]
        if has_negative:
            spec["layer"].append({"mark": {"type": "rule", "color": TEXT_2, "strokeWidth": 1},
                                  "encoding": {"x": {"datum": 0}}})
        return spec

    measure = {"field": chart.y, "type": "quantitative", "title": None,
               "scale": {"domain": _padded_domain(values, values, room=0.15), "nice": False},
               "axis": {"format": fmt, "tickCount": 5}}
    spec = _base(280)
    spec["data"] = {"values": records}
    category["axis"] = {"labelAngle": 0, "labelLimit": 120, "labelColor": TEXT}
    spec["layer"] = [
        {"mark": {"type": "bar", "width": {"band": 0.6}},
         "encoding": {"x": category, "y": measure,
                      "color": {"field": "_color", "type": "nominal", "scale": None},
                      "tooltip": tooltip}},
        {"mark": {"type": "text", "baseline": "bottom", "dy": -6, "fontWeight": 500},
         "encoding": {"x": category, "y": {"field": chart.y, "type": "quantitative"},
                      "text": {"field": "_label"}}},
    ]
    return spec


def multi_bar_spec(chart, records: list[dict]) -> dict[str, Any]:
    values = [float(r[chart.y]) for r in records]
    for r in records:
        r["_label"] = format_number(float(r[chart.y]), chart.unit)
    spec = _base(280)
    spec["data"] = {"values": records}
    category = {"field": chart.x, "type": "nominal", "title": None,
                "axis": {"labelAngle": 0, "labelLimit": 120, "labelColor": TEXT}}
    if chart.sort != "none":
        category["sort"] = {"op": "sum", "field": chart.y,
                            "order": "descending" if chart.sort == "desc" else "ascending"}
    encoding = {
        "x": category,
        "y": {"field": chart.y, "type": "quantitative", "title": None,
              "axis": {"format": axis_format(chart.unit, values), "tickCount": 5}},
        "color": {"field": chart.series, "type": "nominal"},
        "tooltip": [{"field": chart.x}, {"field": chart.series}, {"field": "_label", "title": chart.axis_title}],
    }
    if chart.chart_type == "grouped_bar":
        encoding["xOffset"] = {"field": chart.series}
        spec["mark"] = {"type": "bar"}
    else:
        spec["mark"] = {"type": "bar", "cornerRadiusEnd": 0, "stroke": "#ffffff", "strokeWidth": 2}
    spec["encoding"] = encoding
    return spec


def line_spec(chart, block: dict[str, Any], records: list[dict], text: dict) -> dict[str, Any]:
    """A series over time; the attribution baseline is drawn as a dashed reference line."""
    records = [r for r in records if r.get(chart.y) is not None]
    values = [float(r[chart.y]) for r in records]
    for r in records:
        r.update(_key=str(r.get(chart.x)), _label=format_number(float(r[chart.y]), chart.unit))
    is_date = all(isinstance(r.get(chart.x), str) and DATE_VALUE.match(r[chart.x]) for r in records)
    x = {"field": chart.x, "type": "ordinal" if is_date else "nominal", "title": None,
         "axis": {"labelAngle": 0, **({"labelExpr": "slice(datum.value, 5)"} if is_date else {})}}
    reference = block.get("reference") if chart.y == "value" else None
    scale_values = values + ([reference] if reference is not None else [])
    y = {"field": chart.y, "type": "quantitative", "title": None,
         "scale": {"zero": False, "nice": True},
         "axis": {"format": axis_format(chart.unit, scale_values), "tickCount": 5}}
    tooltip = [{"field": chart.x, "title": chart.x}, {"field": "_label", "title": chart.axis_title}]
    color = {"field": chart.series, "type": "nominal"} if chart.series else {"value": BLUE}

    layers: list[dict[str, Any]] = []
    if reference is not None:
        ref = {"values": [{"ref": reference,
                           "text": f"{text['baseline']} {format_number(reference, chart.unit)}"}]}
        layers += [
            {"data": ref, "mark": {"type": "rule", "color": GRAY_TOTAL, "strokeDash": [4, 4], "strokeWidth": 1},
             "encoding": {"y": {"field": "ref", "type": "quantitative"}}},
            {"data": ref, "mark": {"type": "text", "align": "left", "dx": 4, "dy": -8, "color": TEXT_2},
             "encoding": {"y": {"field": "ref", "type": "quantitative"}, "x": {"value": 0},
                          "text": {"field": "text"}}},
        ]
    layers.append({"mark": {"type": "line", "point": True},
                   "encoding": {"x": x, "y": y, "color": color, "tooltip": tooltip}})
    if chart.highlight:
        layers += [
            {"transform": [{"filter": {"field": "_key", "oneOf": chart.highlight}}],
             "mark": {"type": "point", "size": 120, "filled": True, "color": ORANGE,
                      "stroke": "#ffffff", "strokeWidth": 2},
             "encoding": {"x": x, "y": y, "tooltip": tooltip}},
            {"transform": [{"filter": {"field": "_key", "oneOf": chart.highlight}}],
             "mark": {"type": "text", "align": "right", "baseline": "middle", "dx": -10, "fontWeight": 600},
             "encoding": {"x": x, "y": y, "text": {"field": "_label"}}},
        ]
    spec = _base(280)
    spec["data"] = {"values": records}
    spec["layer"] = layers
    return spec


def waterfall_records(block: dict[str, Any], text: dict) -> list[dict[str, Any]]:
    """Each item's contribution as a floating bar, then the step's total change.

    If the items do not add up to the measured change, the gap is shown as a residual
    (interaction and approximation error of the decomposition).
    """
    step = block["step"]
    rows, running = [], 0.0
    for record in block["records"]:
        amount = record.get("contribution")
        if amount is None:
            continue
        rows.append({"label": record["name"], "start": running, "end": running + amount,
                     "amount": amount, "kind": "increase" if amount >= 0 else "decrease"})
        running += amount
    total = running
    if step.get("metric_current") is not None and step.get("metric_baseline") is not None:
        total = step["metric_current"] - step["metric_baseline"]
        gap = total - running
        if abs(gap) > 1e-6 * max(abs(total), 1e-12):
            label = text["residual"]
            while any(r["label"] == label for r in rows):  # a slice may already use the name
                label += " "
            rows.append({"label": label, "start": running, "end": total,
                         "amount": gap, "kind": "increase" if gap >= 0 else "decrease"})
    rows.append({"label": text["total"], "start": 0.0, "end": total, "amount": total, "kind": "total"})
    return rows


def waterfall_spec(chart, block: dict[str, Any], text: dict) -> dict[str, Any]:
    """Horizontal waterfall: decreases step to the left, increases to the right."""
    rows = waterfall_records(block, text)
    for n, r in enumerate(rows):
        r.update(_order=n, _lo=min(r["start"], r["end"]), _hi=max(r["start"], r["end"]),
                 _neg=r["amount"] < 0, _label=format_number(r["amount"], chart.unit),
                 _kind=text[r["kind"]])
    lows, highs = [r["_lo"] for r in rows], [r["_hi"] for r in rows]
    kinds = [k for k in ("increase", "decrease", "total") if any(r["kind"] == k for r in rows)]
    fmt = axis_format(chart.unit, lows + highs)
    sort = {"field": "_order", "op": "min", "order": "ascending"}
    y = {"field": "label", "type": "nominal", "sort": sort, "title": None,
         "axis": {"labelLimit": 180, "labelColor": TEXT}}
    spec = _base(max(140, 38 * len(rows) + 40))
    spec["data"] = {"values": rows}
    label_layers = []
    for negative in (True, False):
        label_layers.append({
            "transform": [{"filter": f"datum._neg == {str(negative).lower()}"}],
            "mark": {"type": "text", "align": "right" if negative else "left",
                     "dx": -6 if negative else 6, "fontWeight": 500},
            "encoding": {"y": y, "x": {"field": "_lo" if negative else "_hi", "type": "quantitative"},
                         "text": {"field": "_label"}}})
    spec["layer"] = [
        {"mark": {"type": "bar", "cornerRadius": 3, "height": {"band": 0.62}},
         "encoding": {
             "y": y,
             "x": {"field": "start", "type": "quantitative", "title": chart.axis_title,
                   "scale": {"domain": _padded_domain(lows, highs), "nice": False},
                   "axis": {"format": fmt, "tickCount": 5}},
             "x2": {"field": "end"},
             "color": {"field": "_kind", "type": "nominal",
                       "scale": {"domain": [text[k] for k in kinds], "range": [KIND_COLORS[k] for k in kinds]}},
             "tooltip": [{"field": "label", "title": " "}, {"field": "_label", "title": chart.axis_title}]}},
        *label_layers,
        {"mark": {"type": "rule", "color": TEXT_2, "strokeWidth": 1}, "encoding": {"x": {"datum": 0}}},
    ]
    return spec


# --------------------------------------------------------------------------- HTML

LABELS = {
        "eyebrow": {"user": "Analysis report"},
        "trigger": {"user": "Requested analysis"},
        "kind": {"attribution": "Attribution", "query": "Data query"},
        "status": {"ok": "Drivers identified", "inconclusive": "Root cause not confirmed",
                   "no_anomaly": "Within normal range", "partial": "Partial results"},
        "priority": {"high": "High priority", "medium": "Medium priority", "low": "Low priority"},
        "period": "Period", "report_type": "Report type", "generated": "Generated", "request": "Report ID",
        "question": "Question", "overview": "Overview", "takeaways": "Key takeaways",
        "contents": "In this report", "nav": "Contents", "findings": "Key findings",
        "ruled_out": "Factors ruled out", "caveats": "Limitations", "recommendations": "Recommendations",
        "data_notes": "Data notes", "appendix": "Appendix", "queries": "Data sources",
        "path": "Analysis path", "back": "Back to overview", "score": "Anomaly score",
        "asked": "Analysis question", "source": "Source", "used_in": "Used in", "metric": "Metric",
        "definition": "Definition", "formula": "Relationship", "step": "Step",
        "type": "Type", "dimension": "Dimension", "selected": "Selected", "reason": "Reason",
        "logged": "Retrieved from the metrics service; traceable by its query ID.", "related": "Based on",
        "checks_failed": "Some automatic checks failed. The numbers below may not be traceable:",
        "footer": "ChatBI Intelligent Analysis · Every figure in this report links to its data source.",
        "usage": "{model} · {calls} call(s) · {tin:,} input / {tout:,} output tokens · cost {cost}",
        "sql": "SQL", "no_sql": "-", "kinds": {"decompose": "Metric breakdown", "drilldown": "Segment drilldown"},
}

STYLE = """
:root { color-scheme: light; --bg: #f5f6f8; --card: #ffffff; --text: #1f2329; --text-2: #646a73;
  --text-3: #8f959e; --line: #e4e6ea; --line-2: #eef0f3; --brand: #1b4fd8; --brand-soft: #eef3fd;
  --link: #1b64be; --good: #0b7a20; --good-bg: #e8f6eb; --warn: #8a5a00; --warn-bg: #fff6e5;
  --crit: #b42324; --crit-bg: #fdecec; --radius: 12px; }
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 14px/1.65 Inter, system-ui, -apple-system, "Segoe UI", sans-serif;
  -webkit-font-smoothing: antialiased; }
a { color: var(--link); }
.topbar { position: sticky; top: 0; z-index: 10; display: flex; align-items: center; gap: 12px;
  height: 52px; padding: 0 28px; background: #ffffff; border-bottom: 1px solid var(--line); }
.brand { font-weight: 700; letter-spacing: .2px; }
.brand span { color: var(--brand); }
.crumb { color: var(--text-2); font-size: 13px; padding-left: 12px; border-left: 1px solid var(--line); }
.topbar .spacer { flex: 1; }
.topbar .req { color: var(--text-3); font-size: 12px; font-variant-numeric: tabular-nums; }
.layout { display: grid; grid-template-columns: 220px minmax(0, 1fr); gap: 28px;
  max-width: 1240px; margin: 0 auto; padding: 28px; }
.sidenav { position: sticky; top: 80px; align-self: start; font-size: 13px; }
.sidenav .nav-title { color: var(--text-3); font-size: 12px; font-weight: 600; letter-spacing: .4px;
  text-transform: uppercase; margin: 0 0 8px 10px; }
.sidenav a { display: flex; gap: 8px; padding: 7px 10px; border-radius: 8px; color: var(--text-2);
  text-decoration: none; line-height: 1.4; }
.sidenav a:hover { background: #eceef1; color: var(--text); }
.sidenav a.active { background: var(--brand-soft); color: var(--brand); font-weight: 600; }
.sidenav .n { color: var(--text-3); font-variant-numeric: tabular-nums; min-width: 18px; }
.sidenav a.active .n { color: var(--brand); }
.sidenav hr { border: 0; border-top: 1px solid var(--line); margin: 8px 10px; }
main { min-width: 0; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: var(--radius);
  padding: 28px 32px; margin-bottom: 20px; scroll-margin-top: 72px; }
.masthead { padding: 30px 32px 26px; border-top: 4px solid var(--brand); }
.eyebrow { color: var(--brand); font-size: 12px; font-weight: 600; letter-spacing: .6px; text-transform: uppercase; }
h1 { font-size: 26px; line-height: 1.35; margin: 8px 0 18px; letter-spacing: -.2px; }
.facts { display: flex; flex-wrap: wrap; gap: 10px 36px; padding-top: 16px; border-top: 1px solid var(--line-2); }
.fact .k { color: var(--text-3); font-size: 12px; }
.fact .v { font-weight: 500; font-variant-numeric: tabular-nums; }
.ask { margin-top: 18px; padding: 12px 16px; background: #f7f8fa; border-radius: 8px; }
.ask .k { color: var(--text-3); font-size: 12px; margin-bottom: 2px; }
h2 { font-size: 19px; line-height: 1.4; margin: 0; }
h3 { font-size: 13px; color: var(--text-2); font-weight: 600; letter-spacing: .3px; margin: 26px 0 10px; }
.card-head { display: flex; justify-content: space-between; align-items: baseline; gap: 16px; margin-bottom: 16px; }
.back { font-size: 12px; color: var(--text-3); text-decoration: none; white-space: nowrap; }
.back:hover { color: var(--link); }
.takeaways { list-style: none; margin: 0 0 6px; padding: 0; counter-reset: t; }
.takeaways li { counter-increment: t; position: relative; padding: 12px 0 12px 44px; font-size: 15px;
  font-weight: 500; border-bottom: 1px solid var(--line-2); }
.takeaways li:last-child { border-bottom: 0; }
.takeaways li::before { content: counter(t); position: absolute; left: 0; top: 12px; width: 26px; height: 26px;
  border-radius: 50%; background: var(--brand); color: #fff; font-size: 13px; font-weight: 600;
  display: flex; align-items: center; justify-content: center; }
.toc { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 12px; }
.toc a { display: block; padding: 14px 16px; border: 1px solid var(--line); border-radius: 10px;
  text-decoration: none; color: var(--text); transition: border-color .15s, box-shadow .15s; }
.toc a:hover { border-color: var(--brand); box-shadow: 0 2px 10px rgba(27, 79, 216, .08); }
.toc .top { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.toc .num { font-weight: 700; color: var(--brand); font-variant-numeric: tabular-nums; }
.toc .t { font-weight: 600; }
.toc .s { color: var(--text-2); font-size: 13px; display: -webkit-box; -webkit-line-clamp: 2;
  -webkit-box-orient: vertical; overflow: hidden; }
.tag { display: inline-block; font-size: 11px; line-height: 18px; padding: 0 8px; border-radius: 9px;
  background: #f0f1f4; color: var(--text-2); font-weight: 500; white-space: nowrap; }
.tag.brand { background: var(--brand-soft); color: var(--brand); }
.tag.good { background: var(--good-bg); color: var(--good); }
.tag.warn { background: var(--warn-bg); color: var(--warn); }
.tag.crit { background: var(--crit-bg); color: var(--crit); }
.sec-title { display: flex; gap: 14px; align-items: flex-start; }
.sec-num { font-size: 13px; font-weight: 700; color: var(--brand); background: var(--brand-soft);
  border-radius: 8px; padding: 4px 8px; font-variant-numeric: tabular-nums; margin-top: 2px; }
.kicker { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; }
.asked { color: var(--text-3); font-size: 13px; margin: -6px 0 14px; }
.headline { font-size: 16px; font-weight: 500; padding: 14px 18px; background: var(--brand-soft);
  border-left: 3px solid var(--brand); border-radius: 0 8px 8px 0; margin: 0 0 18px; }
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; }
.kpi { padding: 14px 16px; border: 1px solid var(--line); border-radius: 10px; }
.kpi .label { color: var(--text-2); font-size: 12px; }
.kpi .value { font-size: 24px; font-weight: 650; letter-spacing: -.3px; font-variant-numeric: tabular-nums; }
.kpi .value a { color: var(--text); text-decoration: none; }
.kpi .src { color: var(--text-3); font-size: 11px; }
ol.findings { list-style: none; margin: 0; padding: 0; counter-reset: f; }
ol.findings li { counter-increment: f; position: relative; padding: 8px 0 8px 32px; }
ol.findings li::before { content: counter(f); position: absolute; left: 0; top: 9px; width: 20px; height: 20px;
  border-radius: 6px; background: #f0f1f4; color: var(--text-2); font-size: 12px; font-weight: 600;
  display: flex; align-items: center; justify-content: center; }
a.num { color: inherit; font-weight: 600; text-decoration: underline dotted var(--text-3);
  text-underline-offset: 3px; font-variant-numeric: tabular-nums; }
a.num:hover { color: var(--link); text-decoration-color: var(--link); }
.chart { border: 1px solid var(--line); border-radius: 10px; padding: 16px 18px 10px; margin-top: 16px; }
.chart .title { font-weight: 600; }
.chart .caption { color: var(--text-2); font-size: 13px; margin-bottom: 8px; }
.chart .plot { width: 100%; }
.chart .foot { color: var(--text-3); font-size: 11px; border-top: 1px solid var(--line-2); margin-top: 6px; padding-top: 6px; }
.chart .foot a { color: var(--text-3); }
ul.ruled { list-style: none; margin: 0; padding: 0; }
ul.ruled li { position: relative; padding: 7px 0 7px 28px; color: var(--text-2); }
ul.ruled li::before { content: "\\00D7"; position: absolute; left: 4px; top: 4px; font-size: 17px; color: var(--text-3); }
.note { margin-top: 22px; padding: 12px 16px; background: var(--warn-bg); border-radius: 8px; color: #5c4300; }
.note .k { font-weight: 600; font-size: 12px; color: var(--warn); margin-bottom: 4px; }
.note ul { margin: 0; padding-left: 18px; }
.recs { display: grid; gap: 12px; }
.rec { border: 1px solid var(--line); border-radius: 10px; padding: 14px 18px; }
.rec .action { font-weight: 600; font-size: 15px; margin: 6px 0 4px; }
.rec .why { color: var(--text-2); }
.rec .rel { font-size: 12px; margin-top: 6px; }
.rec .rel a { text-decoration: none; }
table { border-collapse: collapse; width: 100%; font-size: 13px; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--line-2); vertical-align: top; }
th { color: var(--text-3); font-weight: 600; font-size: 12px; background: #fafbfc; }
td.numcell { text-align: right; }
code { font: 12px/1.5 "SF Mono", Menlo, Consolas, monospace; background: #f3f4f6; padding: 1px 5px; border-radius: 4px; }
ul.plain { margin: 12px 0 0; padding-left: 18px; color: var(--text-2); }
ul.plain li { margin: 4px 0; }
details { border-bottom: 1px solid var(--line-2); padding: 8px 0; }
summary { cursor: pointer; }
pre { white-space: pre-wrap; word-break: break-word; background: #f7f8fa; padding: 12px; border-radius: 8px;
  font: 12px/1.55 "SF Mono", Menlo, Consolas, monospace; margin: 8px 0 0; }
.warning { margin-bottom: 20px; padding: 14px 18px; background: var(--crit-bg); color: var(--crit);
  border-radius: var(--radius); font-size: 13px; }
.warning ul { margin: 6px 0 0; padding-left: 18px; }
footer { color: var(--text-3); font-size: 12px; text-align: center; padding: 8px 0 32px; }
@media (max-width: 1000px) { .layout { grid-template-columns: 1fr; padding: 16px; } .sidenav { display: none; }
  .card { padding: 22px 20px; } }
@media print { body { background: #fff; } .topbar, .sidenav, .back { display: none; }
  .layout { display: block; padding: 0; max-width: none; } .card { border: 0; padding: 12px 0; break-inside: avoid-page; }
  .chart, .kpi, .rec { break-inside: avoid; } details { display: block; } details > * { display: block; } }
"""


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def statement_html(statement: dict[str, Any], source_label: str) -> str:
    """Placeholder text -> escaped HTML with each number linked to its query."""
    text = esc(statement["text"])
    for n in statement["numbers"]:
        link = (f'<a class="num" href="#q-{esc(n["query_id"])}" title="{esc(source_label)}: {esc(n["query_id"])}">'
                f'{esc(n["display"])}</a>')
        text = text.replace("{" + esc(n["key"]) + "}", link)
    return text


def cell(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return f"<td>{esc(value)}</td>"
    if isinstance(value, int):
        return f'<td class="numcell">{value:,}</td>'
    if isinstance(value, float):
        return f'<td class="numcell">{value:,.2f}</td>'
    return f"<td>{esc(value)}</td>"


def table_html(columns: list[str], rows: list[list[Any]], raw: bool = False) -> str:
    head = "".join(f"<th>{esc(c)}</th>" for c in columns)
    body = "".join("<tr>" + "".join(f"<td>{v}</td>" if raw else cell(v) for v in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def source_links(query_ids: list[str]) -> str:
    return ", ".join(f'<a href="#q-{esc(q)}">{esc(q)}</a>' for q in query_ids)


def chart_html(chart: dict[str, Any], L: dict) -> str:
    parts = [f'<div class="chart" id="{esc(chart["chart_id"])}">',
             f'<div class="title">{esc(chart["title"])}</div>']
    if chart["caption"]:
        parts.append(f'<div class="caption">{esc(chart["caption"])}</div>')
    if chart["vega_lite"] is not None:
        parts.append(f'<div class="plot" data-spec="{esc(json.dumps(chart["vega_lite"], default=str))}"></div>')
    elif chart["table"] is not None:
        parts.append(table_html(chart["table"]["columns"], chart["table"]["rows"]))
    parts.append(f'<div class="foot">{L["source"]}: {source_links(chart["query_ids"])}</div></div>')
    return "".join(parts)


def status_tag(status: str | None, L: dict) -> str:
    if not status:
        return ""
    tone = {"ok": "good", "inconclusive": "warn", "partial": "warn"}.get(status, "")
    return f'<span class="tag {tone}">{esc(L["status"].get(status, status))}</span>'


def section_html(s: dict[str, Any], L: dict) -> str:
    kicker = [f'<span class="tag brand">{esc(L["kind"][s["kind"]])}</span>', status_tag(s["status"], L)]
    if s["anomaly_score"] is not None:
        kicker.append(f'<span class="tag">{L["score"]} {s["anomaly_score"]:.2f}</span>')
    if s["period"]:
        kicker.append(f'<span class="tag">{esc(s["period"]["start"])} – {esc(s["period"]["last_day"])}</span>')
    src = L["source"]
    parts = [
        f'<section class="card" id="{esc(s["anchor"])}">',
        '<div class="card-head"><div class="sec-title">',
        f'<span class="sec-num">{s["number"]:02d}</span><div>',
        f'<div class="kicker">{"".join(kicker)}</div><h2>{esc(s["title"])}</h2></div></div>',
        f'<a class="back" href="#overview">{L["back"]}</a></div>',
        f'<div class="headline">{statement_html(s["headline"], src)}</div>',
    ]
    if s["kpis"]:
        parts.append('<div class="kpis">' + "".join(
            f'<div class="kpi"><div class="label">{esc(k["label"])}</div>'
            f'<div class="value"><a href="#q-{esc(k["query_id"])}" title="{src}: {esc(k["query_id"])}">'
            f'{esc(k["display"])}</a></div></div>' for k in s["kpis"]) + "</div>")
    if s["findings"]:
        parts.append(f'<h3>{L["findings"]}</h3><ol class="findings">'
                     + "".join(f"<li>{statement_html(x, src)}</li>" for x in s["findings"]) + "</ol>")
    parts += [chart_html(c, L) for c in s["charts"]]
    if s["ruled_out"]:
        parts.append(f'<h3>{L["ruled_out"]}</h3><ul class="ruled">'
                     + "".join(f"<li>{statement_html(x, src)}</li>" for x in s["ruled_out"]) + "</ul>")
    if s["caveats"]:
        parts.append(f'<div class="note"><div class="k">{L["caveats"]}</div><ul>'
                     + "".join(f"<li>{statement_html(x, src)}</li>" for x in s["caveats"]) + "</ul></div>")
    parts.append("</section>")
    return "".join(parts)


def render_html(report: dict[str, Any]) -> str:
    h = report["header"]
    L = LABELS
    src = L["source"]
    titles = {s["anchor"]: s["title"] for s in report["sections"]}

    periods = list(dict.fromkeys(f'{p["start"]} – {p["last_day"]}' for p in h["periods"]))
    facts = [(L["report_type"], L["trigger"][h["trigger"]])]
    if periods:
        facts.insert(0, (L["period"], "; ".join(periods)))
    facts += [(L["generated"], h["generated_at"].replace("T", " ")[:16] + " UTC"), (L["request"], h["request_id"])]
    facts_html = "".join(f'<div class="fact"><div class="k">{esc(k)}</div><div class="v">{esc(v)}</div></div>'
                         for k, v in facts)
    ask = (f'<div class="ask"><div class="k">{L["question"]}</div>{esc(h["user_question"])}</div>'
           if h["user_question"] else "")

    quality = report["quality"]
    warning = ""
    if not quality["checks_passed"]:
        warning = (f'<div class="warning"><b>{L["checks_failed"]}</b><ul>'
                   + "".join(f"<li>{esc(i)}</li>" for i in quality["issues"]) + "</ul></div>")

    takeaways = "".join(f"<li>{statement_html(s, src)}</li>" for s in report["overview"]["key_takeaways"])
    toc_cards = "".join(
        f'<a href="#{esc(t["anchor"])}"><div class="top"><span class="num">{t["number"]:02d}</span>'
        f'<span class="t">{esc(t["title"])}</span></div>'
        f'<div class="top"><span class="tag brand">{esc(L["kind"][t["kind"]])}</span></div>'
        f'<div class="s">{esc(t["summary"])}</div></a>' for t in report["overview"]["toc"])
    fixed = [("recommendations", L["recommendations"]), ("data-notes", L["data_notes"]), ("appendix", L["appendix"])]
    if not report["recommendations"]:
        fixed = fixed[1:]
    nav = (f'<a href="#overview"><span class="n"></span>{L["overview"]}</a>'
           + "".join(f'<a href="#{esc(t["anchor"])}"><span class="n">{t["number"]:02d}</span>{esc(t["title"])}</a>'
                     for t in report["overview"]["toc"])
           + "<hr>" + "".join(f'<a href="#{a}"><span class="n"></span>{esc(t)}</a>' for a, t in fixed))

    recs = ""
    if report["recommendations"]:
        tone = {"high": "crit", "medium": "warn", "low": ""}
        items = "".join(
            f'<div class="rec"><span class="tag {tone[r["priority"]]}">{L["priority"][r["priority"]]}</span>'
            f'<div class="action">{esc(r["action"])}</div><div class="why">{statement_html(r["rationale"], src)}</div>'
            + (f'<div class="rel">{L["related"]}: '
               + " · ".join(f'<a href="#{esc(a)}">{esc(titles.get(a, a))}</a>' for a in r["sections"])
               + "</div>" if r["sections"] else "")
            + "</div>" for r in report["recommendations"])
        recs = (f'<section class="card" id="recommendations"><div class="card-head"><h2>{L["recommendations"]}</h2>'
                f'<a class="back" href="#overview">{L["back"]}</a></div><div class="recs">{items}</div></section>')

    notes = report["data_notes"]
    metric_table = table_html(
        [L["metric"], L["definition"], L["formula"]],
        [[f'<b>{esc(m["display"])}</b>', esc(m["definition"]), esc(m["relationship"] or "-")]
         for m in notes["metrics"]], raw=True) if notes["metrics"] else ""

    queries = "".join(
        f'<details id="{esc(q["anchor"])}"><summary><code>{esc(q["query_id"])}</code> '
        f'<span class="tag">{L["used_in"]}: {", ".join(f"{titles.get(a, a)}" for a in q["used_in"]) or "-"}</span>'
        '</summary>'
        + (f'<pre>{esc(q["sql"])}</pre>' if q["sql"] else f'<p class="asked">{L["logged"]}</p>')
        + "</details>" for q in report["appendix"]["queries"])
    paths = "".join(
        f'<h3>{esc(p["result_id"])} · {esc(L["status"].get(p["status"], p["status"]))}</h3>'
        + table_html([L["step"], L["type"], L["metric"], L["dimension"], L["selected"], L["reason"]],
                     [[s["step_id"], L["kinds"].get(s["kind"], s["kind"]), display_name(s["metric"]),
                       display_name(s["dimension"]), display_name(s["selected"]), s["reason"]]
                      for s in p["steps"]])
        for p in report["appendix"]["attribution_paths"])

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(h["title"])}</title>
<style>{STYLE}</style>
<script src="https://cdn.jsdelivr.net/npm/vega@5"></script>
<script src="https://cdn.jsdelivr.net/npm/vega-lite@5"></script>
<script src="https://cdn.jsdelivr.net/npm/vega-embed@6"></script>
</head><body>
<div class="topbar"><div class="brand">Chat<span>BI</span></div>
<div class="crumb">{esc(L["eyebrow"][h["trigger"]])}</div><div class="spacer"></div>
<div class="req">{esc(h["request_id"])}</div></div>
<div class="layout">
<nav class="sidenav"><div class="nav-title">{L["nav"]}</div>{nav}</nav>
<main>
<header class="card masthead">
<div class="eyebrow">{esc(L["eyebrow"][h["trigger"]])}</div>
<h1>{esc(h["title"])}</h1>
<div class="facts">{facts_html}</div>
{ask}
</header>
{warning}
<section class="card" id="overview">
<div class="card-head"><h2>{L["takeaways"]}</h2></div>
<ol class="takeaways">{takeaways}</ol>
<h3>{L["contents"]}</h3>
<div class="toc">{toc_cards}</div>
</section>
{"".join(section_html(s, L) for s in report["sections"])}
{recs}
<section class="card" id="data-notes"><div class="card-head"><h2>{L["data_notes"]}</h2>
<a class="back" href="#overview">{L["back"]}</a></div>
{metric_table}
<ul class="plain">{"".join(f"<li>{esc(n)}</li>" for n in notes["notes"])}</ul></section>
<section class="card" id="appendix"><div class="card-head"><h2>{L["appendix"]}</h2>
<a class="back" href="#overview">{L["back"]}</a></div>
{f'<h3>{L["path"]}</h3>' + paths if paths else ""}
<h3>{L["queries"]}</h3>{queries}
</section>
<footer>{esc(L["footer"])}</footer>
</main></div>
<script>
document.querySelectorAll(".plot[data-spec]").forEach(el => {{
  vegaEmbed(el, JSON.parse(el.dataset.spec), {{actions: false, renderer: "svg"}})
    .catch(err => {{ el.textContent = "Chart failed to render: " + err; }});
}});
// A number links to its query in the appendix: open that entry when jumping to it.
function openTarget() {{
  const el = location.hash && document.getElementById(location.hash.slice(1));
  if (el && el.tagName === "DETAILS") el.open = true;
}}
window.addEventListener("hashchange", openTarget);
openTarget();
// Highlight the section being read in the side navigation.
const links = [...document.querySelectorAll(".sidenav a")];
const byId = Object.fromEntries(links.map(a => [a.getAttribute("href").slice(1), a]));
const seen = new IntersectionObserver(entries => {{
  entries.filter(e => e.isIntersecting).forEach(e => {{
    links.forEach(a => a.classList.remove("active"));
    if (byId[e.target.id]) byId[e.target.id].classList.add("active");
  }});
}}, {{rootMargin: "-20% 0px -70% 0px"}});
Object.keys(byId).forEach(id => {{ const el = document.getElementById(id); if (el) seen.observe(el); }});
</script>
</body></html>
"""
