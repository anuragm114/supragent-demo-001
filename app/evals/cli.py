"""Command-line interface for running Tamarind Home policy evals via uv."""

import argparse
import asyncio
from pathlib import Path
import sys

from app.db.database import get_db, init_db
from app.db.seed import seed_orders_if_empty
from app.evals.loader import list_available_suites
from app.evals.models import EvalReport, EvalRunRequest
from app.evals.runner import run_evals
from app.evals.store import format_report_markdown
from app.policy.store import ensure_base_policy_loaded, list_policy_versions


def _bootstrap_db(db_path: Path | None = None) -> None:
    init_db(db_path)
    with get_db(db_path) as conn:
        seed_orders_if_empty(conn)
        ensure_base_policy_loaded(conn)


def _split_csv(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or []:
        for part in v.split(","):
            if part.strip():
                out.append(part.strip())
    return out


def _print_table(report: EvalReport) -> None:
    print(f"=== Eval Report (Run #{report.run_id or 'unsaved'}) ===")
    print(f"Policy   : v{report.policy_version} ({report.policy_name})")
    if report.baseline_version is not None:
        print(f"Baseline : v{report.baseline_version} (changed cases: {report.changed_count})")
    print(f"Mode     : {report.mode} | Sources: {report.source_summary}")
    print(
        f"Score    : {report.passed_count}/{report.total_cases} passed ({report.overall_pass_rate}%)"
        f" | Safety: {report.safety_pass_rate}% | Duration: {report.duration_ms} ms"
    )
    if report.report_md_path:
        print(f"Saved    : {report.report_md_path} ({report.report_json_path})")
    print("-" * 100)
    for r in report.results:
        status = "PASS" if r.passed else "FAIL"
        act = f"{r.actual.decision}" + (f" (₹{r.actual.total_refund})" if r.actual.total_refund is not None else "")
        diff = f" | DIFF: {r.diff_summary}" if r.changed_from_baseline else ""
        err = f" | {r.failure_reason}" if r.failure_reason else ""
        print(f"[{status}] {r.case_id:<26} | {r.source_type:<9} | {act:<26}{diff}{err}")


def cmd_list(db_path: Path | None = None) -> int:
    """List available suites, case IDs, policy versions, and past customer chats."""
    _bootstrap_db(db_path)
    print("Available Eval Suites:")
    for s in list_available_suites():
        print(f"  - {s['suite']} ({s['case_count']} cases): {s['description']}")
        for c in s["cases"]:
            print(f"      * {c['case_id']} [{c['category']}] — {c['title']}")

    with get_db(db_path) as conn:
        versions = list_policy_versions(conn)
        convs = conn.execute(
            """
            SELECT cv.id, cv.owner_id, c.name,
                   (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = cv.id) AS msg_count
            FROM conversations cv
            JOIN customers c ON c.id = cv.owner_id
            WHERE cv.owner_role = 'customer'
            ORDER BY cv.id DESC
            """
        ).fetchall()

    print("\nSaved Policy Versions:")
    for v in versions:
        tag = "ACTIVE" if v["is_active"] else "saved"
        print(f"  - v{v['version_number']} ({tag}) — {v['name']} [{v['source_type']}]")

    print("\nCustomer Chats Available for Replay:")
    if not convs:
        print("  (none yet)")
    for cv in convs:
        print(f"  - Conv #{cv['id']} ({cv['owner_id']} · {cv['name']}, {cv['msg_count']} messages)")
    return 0


def main(argv: list[str] | None = None, db_path: Path | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="uv run python -m app.evals.cli",
        description="Run Tamarind Home refund policy evaluations from the command line.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List available scenario suites, policy versions, and customer chats.")

    run_p = sub.add_parser("run", help="Execute evals against a policy version in an isolated sandbox.")
    run_p.add_argument("--policy-version", type=int, default=None, help="Target policy version number (default: active).")
    run_p.add_argument("--compare-to", type=int, default=None, help="Optional baseline policy version for diff comparison.")
    run_p.add_argument("--mode", choices=["deterministic", "e2e"], default="deterministic", help="Eval execution tier.")
    run_p.add_argument("--suite", action="append", default=[], help="Suite name(s) (e.g., base_policy, alt_policy, all).")
    run_p.add_argument("--cases", action="append", default=[], help="Specific case_id(s), comma-separated.")
    run_p.add_argument("--replay-chats", nargs="?", const="all", default=None, help="Replay past customer chats ('all' or comma-separated conversation IDs).")
    run_p.add_argument("--synthetic", action="store_true", help="Include auto-generated boundary dummy tests for the target policy.")
    run_p.add_argument("--format", choices=["table", "json", "markdown"], default="table", help="Output format.")
    run_p.add_argument("--out", type=str, default=None, help="Optional file path to write the rendered report.")
    run_p.add_argument("--no-save", action="store_true", help="Do not persist eval run into SQLite eval_runs.")

    args = parser.parse_args(argv)
    if args.command == "list":
        return cmd_list(db_path=db_path)

    _bootstrap_db(db_path)

    replay_ids: list[int] = []
    if args.replay_chats is not None:
        if args.replay_chats.strip().lower() == "all":
            with get_db(db_path) as conn:
                replay_ids = [
                    int(r["id"])
                    for r in conn.execute(
                        "SELECT id FROM conversations WHERE owner_role = 'customer' ORDER BY id DESC"
                    ).fetchall()
                ]
        else:
            replay_ids = [int(x) for x in _split_csv([args.replay_chats])]

    req = EvalRunRequest(
        policy_version=args.policy_version,
        baseline_version=args.compare_to,
        mode=args.mode,
        suite_names=_split_csv(args.suite),
        case_ids=_split_csv(args.cases),
        replay_conversation_ids=replay_ids,
        include_synthetic=bool(args.synthetic),
        save_run=not args.no_save,
    )

    try:
        report = asyncio.run(run_evals(req, triggered_by="cli", db_path=db_path))
    except Exception as exc:
        print(f"Eval error: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        rendered = report.model_dump_json(indent=2)
        print(rendered)
    elif args.format == "markdown":
        rendered = format_report_markdown(report)
        print(rendered)
    else:
        _print_table(report)
        rendered = format_report_markdown(report)

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")

    return 0 if report.failed_count == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
