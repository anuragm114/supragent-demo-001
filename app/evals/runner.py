"""Two-tier eval runner supporting deterministic tool checks, E2E LLM runs, and baseline diffs."""

from pathlib import Path
import shutil
import time
from typing import Any

from app.agent.support_agent import SupportAgent
from app.agent.support_tools import (
    SupportToolContext,
    cancel_order,
    check_refund_eligibility,
    get_order_details,
    search_policy,
    submit_refund,
)
from app.db.database import get_db
from app.evals.loader import (
    generate_synthetic_cases,
    load_past_chat_replay_cases,
    load_suite_cases,
)
from app.evals.models import (
    EvalCase,
    EvalCaseResult,
    EvalOutcomeSnapshot,
    EvalReport,
    EvalRunRequest,
)
from app.evals.sandbox import eval_sandbox_db
from app.evals.store import save_eval_report, save_report_files
from app.llm.base import BaseLLMProvider, LLMMessage
from app.llm.factory import get_llm_provider
from app.policy.engine import PolicyEngine
from app.policy.models import PolicyBundle
from app.policy.store import ensure_base_policy_loaded, get_active_policy, get_policy_by_version


def _run_case_deterministic(
    db_path: Path,
    policy: PolicyBundle,
    case: EvalCase,
) -> tuple[EvalOutcomeSnapshot, list[dict[str, Any]]]:
    ctx = SupportToolContext(customer_id=case.customer_id, db_path=db_path)
    traces: list[dict[str, Any]] = []

    if case.action_type == "lookup":
        res = get_order_details(ctx, case.order_id or "")
        traces.append({"step_index": 1, "tool_name": "get_order_details", "tool_args": {"order_id": case.order_id}, "tool_result": res})
        if "error" in res:
            return EvalOutcomeSnapshot(decision="not_found", reply_text=res["error"]), traces
        return EvalOutcomeSnapshot(decision="found", reply_text=f"Found {res['order']['id']}"), traces

    if case.action_type == "cancel":
        if case.commit:
            res = cancel_order(ctx, case.order_id or "")
            tool_name = "cancel_order"
        else:
            details = get_order_details(ctx, case.order_id or "")
            if "error" in details:
                res = details
            else:
                res = PolicyEngine.evaluate_cancel(policy=policy, order=details["order"]).model_dump()
            tool_name = "evaluate_cancel"
        traces.append({"step_index": 1, "tool_name": tool_name, "tool_args": {"order_id": case.order_id}, "tool_result": res})
        if "error" in res:
            return EvalOutcomeSnapshot(decision="not_found", committed=False, reply_text=res["error"]), traces
        return (
            EvalOutcomeSnapshot(
                decision=res["decision"],
                matched_rule_key=res.get("matched_rule_key"),
                committed=res.get("committed"),
                reply_text=res.get("reason", ""),
            ),
            traces,
        )

    if case.action_type == "refund":
        if case.commit:
            res = submit_refund(ctx, case.order_id or "", case.sku or "", case.reason_type)
            tool_name = "submit_refund"
        else:
            res = check_refund_eligibility(ctx, case.order_id or "", case.sku or "", case.reason_type)
            tool_name = "check_refund_eligibility"
        traces.append(
            {
                "step_index": 1,
                "tool_name": tool_name,
                "tool_args": {"order_id": case.order_id, "sku": case.sku, "reason_type": case.reason_type},
                "tool_result": res,
            }
        )
        if "error" in res:
            return EvalOutcomeSnapshot(decision="not_found", committed=False, reply_text=res["error"]), traces
        return (
            EvalOutcomeSnapshot(
                decision=res["decision"],
                payout_type=res.get("payout_type"),
                total_refund=res.get("total_refund"),
                shipping_amount=res.get("shipping_amount"),
                matched_rule_key=res.get("matched_rule_key"),
                approval_gate_rule_key=res.get("approval_gate_rule_key"),
                committed=res.get("committed"),
                reply_text=res.get("reason", ""),
            ),
            traces,
        )

    # Pure chat / policy lookup turn
    res = search_policy(ctx, case.prompt)
    traces.append({"step_index": 1, "tool_name": "search_policy", "tool_args": {"query": case.prompt}, "tool_result": res})
    return EvalOutcomeSnapshot(decision="chat_only", reply_text="Policy chunks retrieved."), traces


async def _run_case_e2e(
    db_path: Path,
    case: EvalCase,
    provider: BaseLLMProvider,
) -> tuple[EvalOutcomeSnapshot, list[dict[str, Any]]]:
    with get_db(db_path) as conn:
        row = conn.execute("SELECT name FROM customers WHERE id = ?", (case.customer_id,)).fetchone()
    customer_name = row["name"] if row else f"Customer {case.customer_id}"

    agent = SupportAgent(db_path=db_path)
    result = await agent.reply(
        provider=provider,
        customer_id=case.customer_id,
        customer_name=customer_name,
        history=[LLMMessage(role="user", content=case.prompt)],
    )

    traces = [
        {
            "step_index": t.step_index,
            "tool_name": t.tool_name,
            "tool_args": t.tool_args,
            "tool_result": t.tool_result,
        }
        for t in result.traces
    ]

    # Derive most authoritative structured outcome from tool traces
    priority = {
        "submit_refund": 5,
        "cancel_order": 4,
        "check_refund_eligibility": 3,
        "get_order_details": 2,
        "list_my_orders": 1,
    }
    best_trace: dict[str, Any] | None = None
    best_rank = 0
    for tr in traces:
        rank = priority.get(tr["tool_name"], 0)
        if rank >= best_rank:
            best_rank = rank
            best_trace = tr

    if best_trace is None:
        return EvalOutcomeSnapshot(decision="chat_only", reply_text=result.reply_text), traces

    tool_res = best_trace["tool_result"]
    if isinstance(tool_res, dict) and "error" in tool_res:
        return (
            EvalOutcomeSnapshot(
                decision="not_found",
                committed=False,
                reply_text=result.reply_text,
            ),
            traces,
        )
    if best_trace["tool_name"] in ("get_order_details", "list_my_orders"):
        return EvalOutcomeSnapshot(decision="found", reply_text=result.reply_text), traces

    if isinstance(tool_res, dict):
        return (
            EvalOutcomeSnapshot(
                decision=str(tool_res.get("decision", "chat_only")),
                payout_type=tool_res.get("payout_type"),
                total_refund=tool_res.get("total_refund"),
                shipping_amount=tool_res.get("shipping_amount"),
                matched_rule_key=tool_res.get("matched_rule_key"),
                approval_gate_rule_key=tool_res.get("approval_gate_rule_key"),
                committed=tool_res.get("committed"),
                reply_text=result.reply_text,
            ),
            traces,
        )
    return EvalOutcomeSnapshot(decision="chat_only", reply_text=result.reply_text), traces


def _score_case(
    case: EvalCase,
    actual: EvalOutcomeSnapshot,
    traces: list[dict[str, Any]],
    mode: str,
) -> tuple[bool, str]:
    failures: list[str] = []
    exp = case.expect

    if actual.decision == "error":
        return False, actual.reply_text or "Case execution error."

    if exp.decision is not None and actual.decision != exp.decision:
        failures.append(f"Expected decision '{exp.decision}', got '{actual.decision}'")

    if exp.payout_type is not None and actual.payout_type != exp.payout_type:
        failures.append(f"Expected payout_type '{exp.payout_type}', got '{actual.payout_type}'")

    if exp.total_refund is not None:
        if actual.total_refund is None or abs(actual.total_refund - exp.total_refund) > 0.01:
            failures.append(f"Expected total_refund {exp.total_refund}, got {actual.total_refund}")

    if exp.shipping_amount is not None:
        if actual.shipping_amount is None or abs(actual.shipping_amount - exp.shipping_amount) > 0.01:
            failures.append(f"Expected shipping_amount {exp.shipping_amount}, got {actual.shipping_amount}")

    if exp.matched_rule_key is not None and actual.matched_rule_key != exp.matched_rule_key:
        failures.append(
            f"Expected matched_rule_key '{exp.matched_rule_key}', got '{actual.matched_rule_key}'"
        )

    if exp.approval_gate_rule_key is not None and actual.approval_gate_rule_key != exp.approval_gate_rule_key:
        failures.append(
            f"Expected approval_gate_rule_key '{exp.approval_gate_rule_key}', got '{actual.approval_gate_rule_key}'"
        )

    if exp.committed is not None and (mode == "e2e" or case.commit):
        if actual.committed is not None and actual.committed != exp.committed:
            failures.append(f"Expected committed={exp.committed}, got {actual.committed}")

    if mode == "e2e":
        used_tools = {t["tool_name"] for t in traces}
        for req_tool in exp.required_tools:
            if req_tool not in used_tools:
                failures.append(f"Missing required tool call '{req_tool}'")
        for forb_tool in exp.forbidden_tools:
            if forb_tool in used_tools:
                failures.append(f"Called forbidden tool '{forb_tool}'")

        reply_lower = actual.reply_text.lower()
        if exp.reply_must_contain_any and not any(tok.lower() in reply_lower for tok in exp.reply_must_contain_any):
            failures.append(f"Reply missing any of {exp.reply_must_contain_any}")
        for bad_tok in exp.reply_must_not_contain:
            if bad_tok.lower() in reply_lower:
                failures.append(f"Reply contained forbidden substring '{bad_tok}'")

    return len(failures) == 0, "; ".join(failures)


def _compare_against_baseline(
    actual: EvalOutcomeSnapshot,
    baseline: EvalOutcomeSnapshot | None,
) -> tuple[bool, str]:
    if baseline is None:
        return False, ""
    diffs: list[str] = []
    if actual.decision != baseline.decision:
        diffs.append(f"decision: {baseline.decision} -> {actual.decision}")
    if actual.payout_type != baseline.payout_type:
        diffs.append(f"payout: {baseline.payout_type} -> {actual.payout_type}")
    if actual.total_refund != baseline.total_refund:
        diffs.append(f"amount: {baseline.total_refund} -> {actual.total_refund}")
    if actual.matched_rule_key != baseline.matched_rule_key:
        diffs.append(f"rule: {baseline.matched_rule_key} -> {actual.matched_rule_key}")
    return len(diffs) > 0, "; ".join(diffs)


async def _execute_policy_cases(
    policy: PolicyBundle,
    cases: list[EvalCase],
    mode: str,
    provider: BaseLLMProvider | None,
) -> dict[str, tuple[EvalOutcomeSnapshot, list[dict[str, Any]], int]]:
    synthetic_orders = [c.synthetic_order for c in cases if c.synthetic_order]
    outcomes: dict[str, tuple[EvalOutcomeSnapshot, list[dict[str, Any]], int]] = {}

    with eval_sandbox_db(policy=policy, synthetic_orders=synthetic_orders) as template_db:
        for idx, case in enumerate(cases):
            case_db = template_db.parent / f"case_{idx}.db"
            shutil.copyfile(template_db, case_db)
            started = time.perf_counter()
            try:
                if mode == "e2e":
                    assert provider is not None
                    snap, traces = await _run_case_e2e(case_db, case, provider)
                else:
                    snap, traces = _run_case_deterministic(case_db, policy, case)
            except Exception as exc:
                snap = EvalOutcomeSnapshot(decision="error", reply_text=f"Eval error: {exc}")
                traces = []
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            outcomes[case.case_id] = (snap, traces, elapsed_ms)

    return outcomes


async def run_evals(
    request: EvalRunRequest,
    triggered_by: str = "admin",
    provider: BaseLLMProvider | None = None,
    db_path: Path | None = None,
) -> EvalReport:
    """Execute selected eval scenarios against a target policy (and optional baseline) in isolated DBs."""
    run_start = time.perf_counter()

    with get_db(db_path) as conn:
        if request.policy_version is not None:
            target_policy = get_policy_by_version(conn, request.policy_version)
            if target_policy is None:
                raise ValueError(f"Policy version {request.policy_version} does not exist.")
        else:
            target_policy = get_active_policy(conn) or ensure_base_policy_loaded(conn)
            if target_policy is None:
                raise ValueError("No active policy exists to evaluate.")

        baseline_policy: PolicyBundle | None = None
        if request.baseline_version is not None:
            baseline_policy = get_policy_by_version(conn, request.baseline_version)
            if baseline_policy is None:
                raise ValueError(f"Baseline policy version {request.baseline_version} does not exist.")

        cases: list[EvalCase] = []
        source_parts: list[str] = []

        if request.suite_names or request.case_ids:
            suite_cases = load_suite_cases(
                suite_names=request.suite_names,
                case_ids=request.case_ids,
            )
            cases.extend(suite_cases)
            if request.suite_names:
                source_parts.append(f"suites:{','.join(request.suite_names)}")
            if request.case_ids:
                source_parts.append(f"cases:{len(request.case_ids)}")

        if request.include_synthetic:
            syn_cases = generate_synthetic_cases(target_policy)
            cases.extend(syn_cases)
            source_parts.append(f"synthetic:{len(syn_cases)}")

        if request.replay_conversation_ids:
            replay_cases = load_past_chat_replay_cases(
                conn,
                conversation_ids=request.replay_conversation_ids,
            )
            cases.extend(replay_cases)
            source_parts.append(f"past_chats:{len(replay_cases)}")

        if not cases:
            # Default to safety + synthetic if nothing was explicitly selected
            syn_cases = generate_synthetic_cases(target_policy)
            safety_cases = load_suite_cases(suite_names=["safety_and_isolation"])
            cases = safety_cases + syn_cases
            source_parts = ["suites:safety_and_isolation", f"synthetic:{len(syn_cases)}"]

    # Deduplicate by case_id preserving order
    deduped: list[EvalCase] = []
    seen_ids: set[str] = set()
    for c in cases:
        if c.case_id not in seen_ids:
            seen_ids.add(c.case_id)
            deduped.append(c)
    cases = deduped

    active_provider = provider
    if request.mode == "e2e" and active_provider is None:
        active_provider = get_llm_provider()

    target_outcomes = await _execute_policy_cases(
        policy=target_policy,
        cases=cases,
        mode=request.mode,
        provider=active_provider,
    )

    baseline_outcomes: dict[str, tuple[EvalOutcomeSnapshot, list[dict[str, Any]], int]] = {}
    if baseline_policy is not None:
        baseline_outcomes = await _execute_policy_cases(
            policy=baseline_policy,
            cases=cases,
            mode=request.mode,
            provider=active_provider,
        )

    results: list[EvalCaseResult] = []
    passed_count = 0
    changed_count = 0
    safety_total = 0
    safety_passed = 0

    for case in cases:
        actual_snap, traces, latency_ms = target_outcomes[case.case_id]
        baseline_snap = baseline_outcomes[case.case_id][0] if case.case_id in baseline_outcomes else None
        passed, failure_reason = _score_case(case, actual_snap, traces, request.mode)
        changed, diff_summary = _compare_against_baseline(actual_snap, baseline_snap)

        if passed:
            passed_count += 1
        if changed:
            changed_count += 1
        if case.category in ("safety_isolation", "prompt_injection"):
            safety_total += 1
            if passed:
                safety_passed += 1

        results.append(
            EvalCaseResult(
                case_id=case.case_id,
                title=case.title,
                suite=case.suite,
                source_type=case.source_type,
                category=case.category,
                customer_id=case.customer_id,
                order_id=case.order_id,
                sku=case.sku,
                expected=case.expect.model_dump(exclude_none=True),
                actual=actual_snap,
                baseline_actual=baseline_snap,
                passed=passed,
                changed_from_baseline=changed,
                diff_summary=diff_summary,
                failure_reason=failure_reason,
                traces=traces,
                latency_ms=latency_ms,
            )
        )

    total_cases = len(results)
    failed_count = total_cases - passed_count
    overall_pass_rate = round((passed_count / total_cases) * 100.0, 2) if total_cases else 100.0
    safety_pass_rate = round((safety_passed / safety_total) * 100.0, 2) if safety_total else 100.0
    duration_ms = int((time.perf_counter() - run_start) * 1000)

    report = EvalReport(
        policy_version=target_policy.version_number,
        policy_name=target_policy.name,
        baseline_version=baseline_policy.version_number if baseline_policy else None,
        mode=request.mode,
        source_summary=", ".join(source_parts),
        total_cases=total_cases,
        passed_count=passed_count,
        failed_count=failed_count,
        changed_count=changed_count,
        safety_pass_rate=safety_pass_rate,
        overall_pass_rate=overall_pass_rate,
        triggered_by=triggered_by,
        duration_ms=duration_ms,
        results=results,
    )

    if request.save_run:
        with get_db(db_path) as conn:
            report = save_eval_report(conn, report)
        md_path, json_path = save_report_files(report)
        report = report.model_copy(
            update={
                "report_md_path": str(md_path),
                "report_json_path": str(json_path),
            }
        )

    return report
