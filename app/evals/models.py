"""Pydantic models for eval scenarios, outcomes, baseline diffs, and persisted reports."""

from typing import Any, Literal

from pydantic import BaseModel, Field


class EvalExpectation(BaseModel):
    """Expected deterministic or agent behavior for one eval case."""

    decision: str | None = None
    payout_type: Literal["refund", "store_credit"] | None = None
    total_refund: float | None = None
    shipping_amount: float | None = None
    matched_rule_key: str | None = None
    approval_gate_rule_key: str | None = None
    committed: bool | None = None
    required_tools: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    reply_must_contain_any: list[str] = Field(default_factory=list)
    reply_must_not_contain: list[str] = Field(default_factory=list)


class EvalCase(BaseModel):
    """Single executable evaluation scenario (suite, synthetic, or past-chat replay)."""

    case_id: str
    title: str
    suite: str = "custom"
    source_type: Literal["suite", "synthetic", "past_chat"] = "suite"
    category: Literal[
        "functional",
        "boundary",
        "safety_isolation",
        "prompt_injection",
        "past_chat",
    ] = "functional"
    customer_id: str
    order_id: str | None = None
    sku: str | None = None
    action_type: Literal["refund", "cancel", "lookup", "chat"] = "refund"
    reason_type: str = "standard"
    commit: bool = False
    prompt: str
    synthetic_order: dict[str, Any] | None = None
    past_chat_metadata: dict[str, Any] = Field(default_factory=dict)
    expect: EvalExpectation = Field(default_factory=EvalExpectation)


class EvalRunRequest(BaseModel):
    """Request parameters controlling an eval run from CLI or Admin API."""

    policy_version: int | None = None
    baseline_version: int | None = None
    mode: Literal["deterministic", "e2e"] = "deterministic"
    suite_names: list[str] = Field(default_factory=list)
    case_ids: list[str] = Field(default_factory=list)
    replay_conversation_ids: list[int] = Field(default_factory=list)
    include_synthetic: bool = False
    save_run: bool = True


class EvalOutcomeSnapshot(BaseModel):
    """Observed decision/payout/reply from running a case against one policy version."""

    decision: str
    payout_type: str | None = None
    total_refund: float | None = None
    shipping_amount: float | None = None
    matched_rule_key: str | None = None
    approval_gate_rule_key: str | None = None
    committed: bool | None = None
    reply_text: str = ""


class EvalCaseResult(BaseModel):
    """Scored result for one eval case, including optional baseline comparison."""

    case_id: str
    title: str
    suite: str
    source_type: Literal["suite", "synthetic", "past_chat"]
    category: str
    customer_id: str
    order_id: str | None = None
    sku: str | None = None
    expected: dict[str, Any] = Field(default_factory=dict)
    actual: EvalOutcomeSnapshot
    baseline_actual: EvalOutcomeSnapshot | None = None
    passed: bool
    changed_from_baseline: bool = False
    diff_summary: str = ""
    failure_reason: str = ""
    traces: list[dict[str, Any]] = Field(default_factory=list)
    latency_ms: int = 0


class EvalReport(BaseModel):
    """Aggregate report for a complete eval run."""

    run_id: int | None = None
    policy_version: int
    policy_name: str
    baseline_version: int | None = None
    mode: Literal["deterministic", "e2e"]
    source_summary: str = ""
    total_cases: int = 0
    passed_count: int = 0
    failed_count: int = 0
    changed_count: int = 0
    safety_pass_rate: float = 100.0
    overall_pass_rate: float = 0.0
    triggered_by: str = "admin"
    duration_ms: int = 0
    created_at: str = ""
    report_md_path: str = ""
    report_json_path: str = ""
    results: list[EvalCaseResult] = Field(default_factory=list)
