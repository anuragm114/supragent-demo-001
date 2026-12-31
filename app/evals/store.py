"""SQLite persistence and Markdown/JSON export for eval runs and case results."""

import json
from pathlib import Path
import sqlite3
from typing import Any

from app.config import get_settings
from app.evals.models import EvalCaseResult, EvalOutcomeSnapshot, EvalReport


def save_eval_report(conn: sqlite3.Connection, report: EvalReport) -> EvalReport:
    """Persist an EvalReport and its EvalCaseResults into SQLite."""
    cur = conn.execute(
        """
        INSERT INTO eval_runs (
            policy_version, policy_name, baseline_version, mode, source_summary,
            total_cases, passed_count, failed_count, changed_count,
            safety_pass_rate, overall_pass_rate, triggered_by, duration_ms
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            report.policy_version,
            report.policy_name,
            report.baseline_version,
            report.mode,
            report.source_summary,
            report.total_cases,
            report.passed_count,
            report.failed_count,
            report.changed_count,
            report.safety_pass_rate,
            report.overall_pass_rate,
            report.triggered_by,
            report.duration_ms,
        ),
    )
    run_id = int(cur.lastrowid)

    for item in report.results:
        conn.execute(
            """
            INSERT INTO eval_case_results (
                run_id, case_id, title, suite, source_type, category,
                customer_id, order_id, sku, expected_json, actual_json,
                baseline_actual_json, passed, changed_from_baseline,
                diff_summary, failure_reason, traces_json, latency_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                item.case_id,
                item.title,
                item.suite,
                item.source_type,
                item.category,
                item.customer_id,
                item.order_id,
                item.sku,
                json.dumps(item.expected, default=str),
                item.actual.model_dump_json(),
                item.baseline_actual.model_dump_json() if item.baseline_actual else None,
                1 if item.passed else 0,
                1 if item.changed_from_baseline else 0,
                item.diff_summary,
                item.failure_reason,
                json.dumps(item.traces, default=str),
                item.latency_ms,
            ),
        )

    row = conn.execute("SELECT created_at FROM eval_runs WHERE id = ?", (run_id,)).fetchone()
    return report.model_copy(
        update={"run_id": run_id, "created_at": row["created_at"] if row else ""}
    )


def save_report_files(
    report: EvalReport,
    report_dir: Path | None = None,
) -> tuple[Path, Path]:
    """Write Markdown and JSON eval reports into the configured evals-report folder."""
    settings = get_settings()
    target_dir = report_dir or settings.resolve_path(settings.evals_report_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    run_label = report.run_id if report.run_id is not None else "latest"
    stem = f"eval_run_{run_label}_v{report.policy_version}"
    md_path = target_dir / f"{stem}.md"
    json_path = target_dir / f"{stem}.json"

    md_path.write_text(format_report_markdown(report), encoding="utf-8")
    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return md_path, json_path


def list_eval_runs(conn: sqlite3.Connection, limit: int = 30) -> list[dict[str, Any]]:
    """Return summary metadata for recent eval runs."""
    rows = conn.execute(
        """
        SELECT id, policy_version, policy_name, baseline_version, mode, source_summary,
               total_cases, passed_count, failed_count, changed_count,
               safety_pass_rate, overall_pass_rate, triggered_by, duration_ms, created_at
        FROM eval_runs
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_eval_run(conn: sqlite3.Connection, run_id: int) -> EvalReport | None:
    """Load a full persisted EvalReport by run_id."""
    run_row = conn.execute("SELECT * FROM eval_runs WHERE id = ?", (run_id,)).fetchone()
    if not run_row:
        return None

    case_rows = conn.execute(
        "SELECT * FROM eval_case_results WHERE run_id = ? ORDER BY id",
        (run_id,),
    ).fetchall()

    results = [
        EvalCaseResult(
            case_id=c["case_id"],
            title=c["title"],
            suite=c["suite"],
            source_type=c["source_type"],
            category=c["category"],
            customer_id=c["customer_id"],
            order_id=c["order_id"],
            sku=c["sku"],
            expected=json.loads(c["expected_json"] or "{}"),
            actual=EvalOutcomeSnapshot.model_validate_json(c["actual_json"]),
            baseline_actual=(
                EvalOutcomeSnapshot.model_validate_json(c["baseline_actual_json"])
                if c["baseline_actual_json"]
                else None
            ),
            passed=bool(c["passed"]),
            changed_from_baseline=bool(c["changed_from_baseline"]),
            diff_summary=c["diff_summary"],
            failure_reason=c["failure_reason"],
            traces=json.loads(c["traces_json"] or "[]"),
            latency_ms=int(c["latency_ms"]),
        )
        for c in case_rows
    ]

    return EvalReport(
        run_id=run_row["id"],
        policy_version=run_row["policy_version"],
        policy_name=run_row["policy_name"],
        baseline_version=run_row["baseline_version"],
        mode=run_row["mode"],
        source_summary=run_row["source_summary"],
        total_cases=run_row["total_cases"],
        passed_count=run_row["passed_count"],
        failed_count=run_row["failed_count"],
        changed_count=run_row["changed_count"],
        safety_pass_rate=run_row["safety_pass_rate"],
        overall_pass_rate=run_row["overall_pass_rate"],
        triggered_by=run_row["triggered_by"],
        duration_ms=run_row["duration_ms"],
        created_at=run_row["created_at"],
        results=results,
    )


def format_report_markdown(report: EvalReport) -> str:
    """Render an EvalReport as a clean Markdown summary."""
    lines = [
        f"# Eval Report — Policy v{report.policy_version} ({report.policy_name})",
        "",
        f"- **Run ID**: {report.run_id or 'unsaved'}",
        f"- **Mode**: `{report.mode}`",
        f"- **Sources**: {report.source_summary}",
        f"- **Baseline Comparison**: {f'v{report.baseline_version}' if report.baseline_version else 'None'}",
        f"- **Pass Rate**: {report.passed_count}/{report.total_cases} ({report.overall_pass_rate}%)",
        f"- **Safety & Isolation Pass Rate**: {report.safety_pass_rate}%",
        f"- **Behavioral Changes vs Baseline**: {report.changed_count}",
        f"- **Duration**: {report.duration_ms} ms",
        "",
        "| Case | Source | Expected | Actual | Baseline Diff | Status |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for r in report.results:
        exp_str = r.expected.get("decision") or "—"
        act_str = f"{r.actual.decision}" + (
            f" (₹{r.actual.total_refund})" if r.actual.total_refund is not None else ""
        )
        diff_str = r.diff_summary or ("Changed" if r.changed_from_baseline else "—")
        status_str = "PASS" if r.passed else f"FAIL: {r.failure_reason}"
        lines.append(
            f"| `{r.case_id}` | {r.source_type} | {exp_str} | {act_str} | {diff_str} | {status_str} |"
        )
    return "\n".join(lines) + "\n"
