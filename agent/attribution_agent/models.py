"""Contracts shared by the Attribution Agent, Planner and Report Agent."""

from datetime import date
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Period(BaseModel):
    start: date
    end: date

    @model_validator(mode="after")
    def ordered(self):
        if self.start >= self.end:
            raise ValueError("Periods use [start, end), with start before end.")
        return self

    @property
    def days(self) -> int:
        return (self.end - self.start).days


class AttributionTask(Period):
    metric: str
    baseline: Period | None = None
    trigger: Literal["user", "patrol"] = "user"
    question: str = ""
    max_steps: int = Field(default=12, ge=1, le=30)

    @field_validator("metric")
    @classmethod
    def canonical_metric(cls, value):
        value = value.strip().lower()
        if not value:
            raise ValueError("A metric name is required.")
        return value


class CauseSelection(BaseModel):
    """The model selects evidence; it never supplies numeric results."""

    step_id: str
    item_name: str
    event_ids: list[str] = Field(default_factory=list)
    reason: str


class Decision(BaseModel):
    action: Literal["decompose", "drilldown", "cross_drilldown", "events", "verify_event", "finish"]
    metric: str = ""
    dimension: str = ""
    value: str = ""
    event_id: str = ""
    reason: str = ""
    decomposition: str = "primary"
    parent_step_id: str = ""
    parent_value: str = ""
    step_id: str = ""
    causes: list[CauseSelection] = Field(default_factory=list)


class AttributionResult(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    source: Literal["attribution"] = "attribution"
    result_id: str = Field(default_factory=lambda: "attr_" + uuid4().hex[:12])
    question: str
    metric: str
    status: Literal["ok", "inconclusive", "no_anomaly", "unsupported", "error"] = "inconclusive"
    current_period: Period
    # start/end enclose the historical windows; windows specifies the actual disjoint data used.
    baseline_period: dict[str, Any] = Field(default_factory=dict)
    anomaly: dict[str, Any] = Field(default_factory=dict)
    path: list[dict[str, Any]] = Field(default_factory=list)
    root_causes: list[dict[str, Any]] = Field(default_factory=list)
    numerical_drivers: list[dict[str, Any]] = Field(default_factory=list)
    business_evidence_status: str = "not_checked"
    ruled_out: list[dict[str, Any]] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    event_searches: list[dict[str, Any]] = Field(default_factory=list)
    query_ids: list[str] = Field(default_factory=list)
    decision_trace: list[dict[str, Any]] = Field(default_factory=list)
    usage: dict[str, Any] = Field(default_factory=dict)
