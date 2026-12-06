"""Token usage and cost accounting shared by the ChatBI agents."""

from typing import Any

# USD per token, used when LiteLLM's price table lacks the model (e.g. its bundled offline
# table, which the CLIs select with LITELLM_LOCAL_MODEL_COST_MAP=True).
DEFAULT_PRICES = {
    "vertex_ai/gemini-3.5-flash": {"input_cost_per_token": 1.5e-06, "output_cost_per_token": 9e-06,
                                   "cache_read_input_token_cost": 1.5e-07},
}
COUNTS = ("llm_calls", "input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens")


def price_of(model_name: str) -> dict | None:
    import litellm

    return litellm.model_cost.get(model_name) or DEFAULT_PRICES.get(model_name)


class UsageTotals:
    """Tokens and cost over every model call of one agent run."""

    def __init__(self, model_name: str):
        self.model_name = model_name
        self.requests = self.input_tokens = self.cached_tokens = self.output_tokens = 0
        self.reasoning_tokens = 0

    def add(self, usage) -> None:
        """Add an Agents SDK Usage object, e.g. result.context_wrapper.usage."""
        if usage is None:
            return
        self.requests += getattr(usage, "requests", 0) or 0
        self.input_tokens += getattr(usage, "input_tokens", 0) or 0
        self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        self.cached_tokens += getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", 0) or 0
        self.reasoning_tokens += getattr(getattr(usage, "output_tokens_details", None), "reasoning_tokens", 0) or 0

    def add_run(self, result) -> None:
        """Add the usage of an Agents SDK RunResult."""
        self.add(getattr(getattr(result, "context_wrapper", None), "usage", None))

    def cost_usd(self) -> float | None:
        price = price_of(self.model_name)
        if not price:
            return None
        cached_price = price.get("cache_read_input_token_cost") or price["input_cost_per_token"]
        return round(
            (self.input_tokens - self.cached_tokens) * price["input_cost_per_token"]
            + self.cached_tokens * cached_price
            + self.output_tokens * price["output_cost_per_token"],
            6,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model_name,
            "llm_calls": self.requests,
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "cost_usd": self.cost_usd(),
        }


def normalize_usage(usage: dict | None) -> dict[str, Any]:
    """Bring a usage dict with 'requests' instead of 'llm_calls' (Attribution) to the shared shape."""
    if not usage:
        return {}
    if "llm_calls" in usage:  # already in the shared shape, possibly merged ("models")
        return dict(usage)
    totals = UsageTotals(usage.get("model") or "")
    totals.requests = usage.get("requests") or 0
    totals.input_tokens = usage.get("input_tokens") or 0
    totals.output_tokens = usage.get("output_tokens") or 0
    return totals.as_dict()


def merge_usage(parts: list[dict]) -> dict[str, Any]:
    """Sum usage dicts. cost_usd is None when any part has an unknown price."""
    total: dict[str, Any] = {"models": sorted({m for p in parts for m in p.get("models", [p.get("model")]) if m})}
    for key in COUNTS:
        total[key] = sum(p.get(key) or 0 for p in parts)
    costs = [p.get("cost_usd") for p in parts]
    total["cost_usd"] = round(sum(costs), 6) if all(c is not None for c in costs) else None
    return total
