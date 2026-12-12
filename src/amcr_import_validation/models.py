"""Pydantic models exchanged with the agents and persisted per round.

Agent output models are "strict": every field is required and no extra keys are allowed,
because ``codex exec --output-schema`` (OpenAI structured outputs) requires that shape.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FieldValue(_Strict):
    name: str
    value: str | None


class ExpectedRecord(_Strict):
    file: str = Field(description="Mapper key = CSV file stem, e.g. 'dokumenty'.")
    ident: str
    outcome: Literal["created", "updated", "deleted", "untouched", "rejected"]
    fields: list[FieldValue] = Field(description="Expected field values after import (for created/updated).")
    reason: str = Field(description="Why this outcome is correct; empty if obvious.")


class Expected(_Strict):
    performed_action: Literal["insert", "update", "delete"]
    continue_on_error: bool
    null_values: str
    batch_outcome: Literal["accepted", "rejected_at_validation", "partially_accepted"]
    records: list[ExpectedRecord]
    side_effects: list[str]


class GeneratorResult(_Strict):
    attack_id: str = Field(description="Short kebab-case slug of the attack.")
    title: str
    hypothesis: str
    files: list[str]


class StaticVerdict(_Strict):
    verdict: Literal["run", "reject"]
    confidence: float = Field(ge=0, le=1)
    predicted_failure: str
    reasoning: str
    code_refs: list[str]


LiveCategory = Literal[
    "crash", "stuck", "not_saved", "wrong_update", "wrong_delete", "validation_gap",
    "false_rejection", "report_wrong", "db_fedora_divergence", "other",
]


class LiveVerdict(_Strict):
    outcome: Literal["code_bug", "wrong_expectation", "unclear_intent", "ok"]
    category: LiveCategory
    summary: str
    evidence: list[str]
    expected_vs_actual: str
    code_refs: list[str]


AGENT_OUTPUT_MODELS: tuple[type[BaseModel], ...] = (Expected, GeneratorResult, StaticVerdict, LiveVerdict)


class HistoryEntry(BaseModel):
    round: int
    attack_id: str | None
    title: str | None
    stage: Literal["static_rejected", "live", "agent_error", "upload_rejected", "tool_error"]
    outcome: str | None = None
    category: str | None = None
    summary: str | None = None
    reason: str | None = None
