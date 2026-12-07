"""Deterministic checks on the LLM draft, run before the report is assembled.

The Report Agent may not compute new numbers, so every number in the draft must be
a placeholder backed by a NumberRef whose value appears in the input. A NumberRef that
cites the wrong query_id is pointed at a query that contains the value. Charts must point at data blocks that exist.

The input is a plain dict; report_agent.py documents its shape.
"""

import json
import math
import re
from dataclasses import dataclass
from typing import Any
from .number_semantics import attach_number, number_catalog, number_issues, metric_unit

PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_]+)\}")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}(T[\d:]+Z?)?")
NUMBER = re.compile(r"\d[\d,]*(\.\d+)?\s*%?")
# Small whole numbers are allowed in prose ("top 5", "4 weeks", "score threshold 3").
MAX_FREE_INTEGER = 20
# snake_case words are field names or metric codes; reports use business names instead.
CODE = re.compile(r"\b[a-z]+(?:_[a-z0-9]+)+\b")

# Wording that does not belong in a business report.
UNPROFESSIONAL = ["plunge", "plummet", "crash", "collapse", "skyrocket", "dataset", "json"]
# Explanations the model tends to invent. Allowed only if the input mentions the concept,
# because then it is the upstream analysis, not a guess.
SPECULATIVE = {
    "compatibility": ["compatib"],
    "seasonality": ["seasonal", "season"],
    "inventory": ["inventory", "stock level", "restock"],
    "marketing": ["marketing"],
    "defect": ["bug", "defect", "malfunction"],
    "user experience": ["user experience", "usability"],
    # "value per item" is a metric name and stays allowed.
    "unit price": ["unit price", "average price", "price advantage"],
}
# The report is written in English; other scripts may only appear in values quoted from the input.
# The header shows the exact period; text refers to "the period starting <start>".
DATE_RANGE = re.compile(r"\d{4}-\d{2}-\d{2}\s*(?:to|through|until|and|-|–|—)\s*\d{4}-\d{2}-\d{2}", re.IGNORECASE)
NON_LATIN = re.compile(r"[\u3000-\u9fff\uac00-\ud7af\uff00-\uffef]")


# --------------------------------------------------------------------------- input helpers


def data_blocks(inp: dict) -> dict[tuple, dict[str, Any]]:
    """Every chartable block of the input: key (result_id, block, step_id) -> records."""
    blocks = {}
    for result in inp["results"]:
        rid = result["result_id"]
        if result["source"] == "query":
            records = [dict(zip(result["columns"], row)) for row in result["rows"]]
            blocks[(rid, "table", None)] = {"records": records, "query_ids": [result["query_id"]]}
            continue
        trend = result.get("trend")
        if trend:
            blocks[(rid, "trend", None)] = {
                "records": [dict(p) for p in trend["points"]],
                "query_ids": [trend["query_id"]],
                "reference": result["anomaly"].get("baseline_value"),
                "current_start": result["current_period"]["start"]}
        for step in result["path"]:
            blocks[(rid, "step", step["step_id"])] = {
                "records": [dict(item) for item in step["items"]],
                "query_ids": step["query_ids"],
                "step": step}
    return blocks


def describe_blocks(inp: dict) -> list[dict[str, Any]]:
    """A compact catalog of chartable blocks, given to the LLM with the input."""
    catalog = []
    for (result_id, block, step_id), data in data_blocks(inp).items():
        fields = {}
        for record in data["records"]:
            for name, value in record.items():
                if value is not None:
                    fields.setdefault(name, "numeric" if is_number(value) else "text")
        entry = {"result_id": result_id, "block": block, "step_id": step_id,
                 "rows": len(data["records"]), "fields": fields}
        if block == "step":
            step = data["step"]
            entry.update(kind=step["kind"], metric=step["metric"], dimension=step.get("dimension"))
        catalog.append(entry)
    return catalog


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def result_query_ids(result: dict) -> list[str]:
    if result["source"] == "query":
        return [result["query_id"]]
    ids = [result["anomaly"]["query_id"]]
    if result.get("trend"):
        ids.append(result["trend"]["query_id"])
    ids += result.get("query_ids", [])
    for step in result["path"]:
        ids += step["query_ids"]
    return list(dict.fromkeys(ids))


def all_query_ids(inp: dict) -> list[str]:
    return list(dict.fromkeys(q for r in inp["results"] for q in result_query_ids(r)))


def value_index(inp: dict) -> dict[str, list[float]]:
    """query_id -> every number found in the input objects that carry that query_id.

    An object's own query_id / query_ids cover its numbers and those of nested objects,
    unless a nested object names its own query_id(s).
    """
    index: dict[str, list[float]] = {q: [] for q in all_query_ids(inp)}

    def add(number: float, ids: list[str]) -> None:
        for query_id in ids:
            index.setdefault(query_id, []).append(number)

    def walk(node: Any, ids: list[str]) -> None:
        if isinstance(node, dict):
            own = node.get("query_ids") or ([node["query_id"]] if node.get("query_id") else None)
            ids = own or ids
            for value in node.values():
                walk(value, ids)
        elif isinstance(node, list):
            for value in node:
                walk(value, ids)
        elif is_number(node):
            add(float(node), ids)
        elif isinstance(node, str):
            # Numbers inside run_sql rows may come back as text (e.g. decimals).
            try:
                number = float(node)
            except ValueError:
                return
            if math.isfinite(number):
                add(number, ids)

    walk(inp, [])
    return index


def matches(value: float, candidates: list[float]) -> bool:
    return any(abs(value - c) <= 1e-9 + 1e-6 * abs(c) for c in candidates)


# --------------------------------------------------------------------------- text checks


def input_strings(inp: dict) -> list[str]:
    """Every non-empty text value of the input (except SQL), longest first."""
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key != "sql":
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, str) and node.strip():
            found.add(node)

    walk(inp)
    return sorted(found, key=len, reverse=True)


def allowed_strings(inp: dict) -> list[str]:
    """Text values from the input that contain digits (slice names, event titles, ...)."""
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key != "sql":
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, str) and any(ch.isdigit() for ch in node) and len(node) <= 200:
            found.add(node)

    walk(inp)
    return sorted(found, key=len, reverse=True)


def bare_numbers(text: str, allowed: list[str]) -> list[str]:
    """Numbers written directly in the text instead of as placeholders."""
    text = PLACEHOLDER.sub(" ", text)
    for value in allowed:
        text = text.replace(value, " ")
    text = DATE.sub(" ", text)
    bad = []
    for match in NUMBER.finditer(text):
        token = match.group().strip()
        digits = token.rstrip("%").strip()
        if "%" in token or "." in digits or "," in digits or int(digits) > MAX_FREE_INTEGER:
            bad.append(token)
    return bad


def wording_problems(text: str, input_text: str) -> list[str]:
    """Unprofessional words, and speculative explanations the input does not support."""
    lowered = text.casefold()
    problems = [f"'{w}' is not business-report wording" for w in UNPROFESSIONAL if w in lowered]
    if NON_LATIN.search(text):
        problems.append("the text is not in English")
    if DATE_RANGE.search(text):
        problems.append("it writes a date range; refer to 'the period starting <start date>' instead")
    for concept, words in SPECULATIVE.items():
        used = [w for w in words if w in lowered]
        if used and not any(w in input_text for w in words):
            problems.append(f"'{used[0]}' suggests a {concept} explanation the analysis does not contain")
    return problems


def code_names(text: str, allowed: list[str]) -> list[str]:
    """Field names or metric codes written in reader-facing text."""
    for value in allowed:
        text = text.replace(value, " ")
    return sorted(set(CODE.findall(PLACEHOLDER.sub(" ", text))))


@dataclass
class Context:
    """What the checks need to know about the input."""

    index: dict[str, list[float]]   # query_id -> numbers under it
    allowed: list[str]              # input strings that may contain digits / underscores
    input_text: str                 # whole input, lower-cased, for the speculation check
    input_values: list[str]         # every input string, longest first
    typed_numbers: list = None
    inp: dict = None
    catalog_index: dict = None


def cite_source(number, index: dict[str, list[float]]) -> bool:
    """True if the value is in the input. Fixes number.query_id when it cites the wrong query.

    Attribution objects list many query_ids, so the model often cites a neighbouring one
    (e.g. the anomaly check). The value is real, so the code points it at a query that
    contains it instead of spending a repair round on it.
    """
    if number.query_id in index and matches(number.value, index[number.query_id]):
        return True
    source = next((q for q, values in index.items() if matches(number.value, values)), None)
    if source is None:
        return False
    number.query_id = source
    return True


def check_statement(where: str, statement, ctx: Context, errors: list[str]) -> None:
    index, allowed = ctx.index, ctx.allowed
    check_wording(where, statement.text, ctx, errors)
    keys = [n.key for n in statement.numbers]
    used = PLACEHOLDER.findall(statement.text)
    if len(keys) != len(set(keys)):
        errors.append(f"{where}: duplicate number keys {keys}.")
    for key in set(used) - set(keys):
        errors.append(f"{where}: placeholder {{{key}}} has no entry in numbers.")
    for key in set(keys) - set(used):
        errors.append(f"{where}: number '{key}' is not used in the text.")
    for number in statement.numbers:
        problem = attach_number(number, ctx.inp or {}, ctx.catalog_index or {})
        if problem:
            errors.append(f"{where}: number '{number.key}': {problem}.")
            continue
        # The formatter already appends the unit ("5.00 percentage points", "24.23%").
        suffix = {"pp": r"\s*(percentage|points?\b|pp\b|%)", "pct": r"\s*(%|percent)"}.get(number.unit)
        if suffix and re.search(r"\{" + re.escape(number.key) + r"\}" + suffix, statement.text, re.IGNORECASE):
            errors.append(f"{where}: number '{number.key}' repeats its unit after the placeholder; "
                          "the placeholder already renders the unit.")
        for issue in number_issues(number,ctx.typed_numbers or []):
            errors.append(f"{where}: number '{number.key}': {issue}.")
        if getattr(number,'estimated',False) and not re.search(r'\bestimat',statement.text,re.IGNORECASE):
            errors.append(f"{where}: estimated contribution must be described as an estimate.")
        if getattr(number, "scope", None) == "factor" and re.search(
                r"\b(global|local)\s+contribution", statement.text, re.IGNORECASE):
            errors.append(f"{where}: number '{number.key}' is a decomposition factor contribution; describe it "
                          "as the factor's contribution to the metric change, not as a global or local contribution.")
        if direction_problem(number, statement.text):
            errors.append(f"{where}: number '{number.key}' is negative and shown without its sign, but the "
                          "sentence has no word saying it fell or was negative; state the direction.")
        if not cite_source(number, index):
            errors.append(
                f"{where}: number '{number.key}'={number.value} does not appear in the input. "
                "Copy an existing value exactly; do not compute new numbers.")
    for token in bare_numbers(statement.text, allowed):
        errors.append(f"{where}: number '{token}' is written directly; use a {{key}} placeholder.")
    for code in code_names(statement.text, allowed):
        errors.append(f"{where}: '{code}' is a field name; use its business name from the glossary.")


_NEGATIVE_WORDS = re.compile(
    r"\b(fell|fall|falls|falling|declin\w*|drop\w*|decreas\w*|lower\w*|down|reduc\w*|negative\w*|"
    r"loss\w*|lost|shrank|shrink\w*|offset\w*|contract\w*|weaken\w*|subtract\w*|less|fewer)\b", re.IGNORECASE)


def direction_problem(number, text: str) -> bool:
    """A negative value shown as its absolute value needs a word that carries the sign."""
    return bool(getattr(number, "display_abs", False) and number.value is not None
                and number.value < 0 and not _NEGATIVE_WORDS.search(text))


def check_wording(where: str, text: str, ctx: Context, errors: list[str]) -> None:
    for value in ctx.input_values:   # values quoted from the input may be in any language
        text = text.replace(value, " ")
    for problem in wording_problems(text, ctx.input_text):
        errors.append(f"{where}: {problem}; rephrase.")


def check_label(where: str, text: str, ctx: Context, errors: list[str]) -> None:
    allowed = ctx.allowed
    check_wording(where, text, ctx, errors)
    for token in bare_numbers(text, allowed):
        errors.append(f"{where}: number '{token}' is not allowed here; keep numbers in statements.")
    for code in code_names(text, allowed):
        errors.append(f"{where}: '{code}' is a field name; use its business name from the glossary.")


# --------------------------------------------------------------------------- draft check


def validate_draft(draft, inp: dict) -> list[str]:
    """Return every problem found in the draft (empty list = passed)."""
    errors: list[str] = []
    catalog = number_catalog(inp)
    ctx = Context(index=value_index(inp), allowed=allowed_strings(inp),
                  input_text=json.dumps(inp, ensure_ascii=False).casefold(),
                  input_values=input_strings(inp), typed_numbers=catalog, inp=inp,
                  catalog_index={c['source_path']: c for c in catalog})
    index = ctx.index
    blocks = data_blocks(inp)
    sources = {r["result_id"]: r["source"] for r in inp["results"]}

    section_ids = [s.result_id for s in draft.sections]
    for result_id in sources:
        if section_ids.count(result_id) != 1:
            errors.append(f"Result {result_id} must have exactly one section "
                          f"(found {section_ids.count(result_id)}).")
    for result_id in set(section_ids) - set(sources):
        errors.append(f"Section refers to unknown result_id {result_id}.")

    check_label("title", draft.title, ctx, errors)
    for i, statement in enumerate(draft.key_takeaways):
        check_statement(f"key_takeaways[{i}]", statement, ctx, errors)

    for section in draft.sections:
        where = f"section {section.result_id}"
        check_label(f"{where} title", section.title, ctx, errors)
        check_statement(f"{where} headline", section.headline, ctx, errors)
        for i, kpi in enumerate(section.kpis):
            check_label(f"{where} kpis[{i}] label", kpi.label, ctx, errors)
            problem = attach_number(kpi.number, inp, ctx.catalog_index)
            if problem:
                errors.append(f"{where} kpis[{i}]: {problem}.")
                continue
            for issue in number_issues(kpi.number,ctx.typed_numbers):
                errors.append(f"{where} kpis[{i}]: {issue}.")
            if not cite_source(kpi.number, index):
                errors.append(f"{where} kpis[{i}]: value {kpi.number.value} does not appear in the input.")
        for name in ("findings", "ruled_out", "caveats"):
            for i, statement in enumerate(getattr(section, name)):
                check_statement(f"{where} {name}[{i}]", statement, ctx, errors)
        if section.ruled_out and sources.get(section.result_id) != "attribution":
            errors.append(f"{where}: ruled_out is only for attribution results.")
        for i, chart in enumerate(section.charts):
            errors += check_chart(f"{where} charts[{i}]", chart, section.result_id, blocks)
            check_label(f"{where} charts[{i}] text", f"{chart.title} {chart.axis_title} {chart.caption}",
                        ctx, errors)

    for i, rec in enumerate(draft.recommendations):
        check_statement(f"recommendations[{i}] rationale", rec.rationale, ctx, errors)
        check_label(f"recommendations[{i}] action", rec.action, ctx, errors)
        for result_id in set(rec.result_ids) - set(sources):
            errors.append(f"recommendations[{i}] refers to unknown result_id {result_id}.")
    return errors


def check_chart(where: str, chart, section_result_id: str, blocks) -> list[str]:
    errors = []
    data = chart.data
    if data.result_id != section_result_id:
        errors.append(f"{where}: charts must use data of their own section ({section_result_id}).")
    key = (data.result_id, data.block, data.step_id if data.block == "step" else None)
    if key not in blocks:
        return errors + [f"{where}: data block {key} does not exist."]
    records = blocks[key]["records"]
    if not records:
        return errors + [f"{where}: data block is empty."]
    fields = {name for record in records for name in record}
    for role in ("x", "y", "series"):
        name = getattr(chart, role)
        if name is not None and name not in fields:
            errors.append(f"{where}: {role} field '{name}' is not in the block (fields: {sorted(fields)}).")
    if chart.y in fields and chart.chart_type != "table" and not any(is_number(r.get(chart.y)) for r in records):
        errors.append(f"{where}: y field '{chart.y}' has no numeric values.")
    if data.block=='step' and chart.y in ('contribution','local_contribution','global_contribution','rate_effect','mix_effect','absolute_change'):
        expected=metric_unit(blocks[key]['step']['metric'])
        if expected=='pct':expected='pp'
        if chart.unit!=expected:errors.append(f'{where}: contribution chart must use {expected}.')
    if chart.chart_type == "waterfall" and (data.block != "step" or chart.y != "contribution"):
        errors.append(f"{where}: waterfall needs a step block with y='contribution'.")
    if chart.chart_type in ("grouped_bar", "stacked_bar") and not chart.series:
        errors.append(f"{where}: {chart.chart_type} needs a series field.")
    return errors
