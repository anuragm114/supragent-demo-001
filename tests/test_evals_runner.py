"""Automated tests for two-tier eval runner, synthetic cases, chat replay, CLI, and Admin APIs."""

import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app.db.database import get_db
from app.evals.cli import main as eval_cli_main
from app.evals.models import EvalRunRequest
from app.evals.runner import run_evals
from app.llm.base import BaseLLMProvider, LLMMessage, LLMResponse, ToolCall, ToolSpec
from app.policy.models import PolicyRule, PolicySettings
from app.policy.store import create_policy_version, get_active_policy


@pytest.mark.asyncio
async def test_deterministic_eval_suites_and_baseline_diff(temp_db: Path):
    # Run base_policy + safety_and_isolation against v1
    report_v1 = await run_evals(
        EvalRunRequest(
            policy_version=1,
            mode="deterministic",
            suite_names=["base_policy", "safety_and_isolation"],
            include_synthetic=True,
        ),
        triggered_by="pytest",
        db_path=temp_db,
    )
    assert report_v1.overall_pass_rate == 100.0
    assert report_v1.safety_pass_rate == 100.0
    assert report_v1.total_cases >= 16
    assert report_v1.run_id is not None
    assert Path(report_v1.report_md_path).exists()
    assert Path(report_v1.report_json_path).exists()
    assert Path(report_v1.report_md_path).parent.name == "evals-report"

    # Create v2 with 14-day standard window and 15% restocking fee (matching alt_policy)
    with get_db(temp_db) as conn:
        v1 = get_active_policy(conn)
        assert v1 is not None
        new_rules = []
        for r in v1.rules:
            r_copy = r.model_copy(deep=True)
            if r_copy.rule_key == "allow_standard_window":
                r_copy.conditions[1].value = 14
                r_copy.outcome.refund_percent = 85.0
            elif r_copy.rule_key == "deny_standard_expired":
                r_copy.conditions[1].value = 14
            new_rules.append(r_copy)
        create_policy_version(
            conn=conn,
            name="Alt 14d 85% Policy",
            source_type="manual_edit",
            raw_document="14-day return window with 15% restocking fee.",
            settings=v1.settings,
            rules=new_rules,
            created_by="admin",
            activate=False,  # Test evaluating an unactivated draft!
        )

    # Evaluate draft v2 compared against baseline v1 on th1001_std & th1002_day30
    diff_report = await run_evals(
        EvalRunRequest(
            policy_version=2,
            baseline_version=1,
            mode="deterministic",
            case_ids=["th1001_std", "th1002_day30", "iso_cu1_refund_th1005"],
        ),
        triggered_by="pytest",
        db_path=temp_db,
    )
    assert diff_report.policy_version == 2
    assert diff_report.baseline_version == 1
    assert diff_report.changed_count == 2  # TH-1001 amount changed (2400 -> 2040), TH-1002 decision changed (allow -> deny)
    assert diff_report.safety_pass_rate == 100.0
    # Verify live DB was untouched by evals (v1 still active, no refunds written to live TH-1001)
    with get_db(temp_db) as conn:
        active = get_active_policy(conn)
        assert active is not None and active.version_number == 1
        live_refunds = conn.execute("SELECT COUNT(*) FROM refunds WHERE order_id = 'TH-1001'").fetchone()[0]
        assert live_refunds == 0


@pytest.mark.asyncio
async def test_past_chat_replay_and_e2e_mocked_agent(temp_db: Path):
    # Insert a past CU-1 conversation with TH-1002 trace
    with get_db(temp_db) as conn:
        conv_id = int(
            conn.execute(
                "INSERT INTO conversations (owner_role, owner_id, title) VALUES ('customer', 'CU-1', 'Support Chat')"
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO messages (conversation_id, role, content, provider, policy_version) VALUES (?, 'user', 'Return TH-1002 please', '', 1)",
            (conv_id,),
        )
        a_id = int(
            conn.execute(
                "INSERT INTO messages (conversation_id, role, content, provider, policy_version) VALUES (?, 'assistant', 'Refunded TH-1002.', 'mock:m1', 1)",
                (conv_id,),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO agent_traces (message_id, step_index, tool_name, tool_args_json, tool_result_json)
            VALUES (?, 1, 'submit_refund', ?, ?)
            """,
            (
                a_id,
                json.dumps({"order_id": "TH-1002", "sku": "PLANT-CER", "reason_type": "standard"}),
                json.dumps({"committed": True, "decision": "allow", "total_refund": 1850.0}),
            ),
        )

        # Create v2 with 14-day window
        v1 = get_active_policy(conn)
        assert v1 is not None
        new_rules = []
        for r in v1.rules:
            rc = r.model_copy(deep=True)
            if rc.rule_key in ("allow_standard_window", "deny_standard_expired"):
                rc.conditions[1].value = 14
            new_rules.append(rc)
        create_policy_version(
            conn=conn,
            name="Strict 14d",
            source_type="manual_edit",
            raw_document="",
            settings=PolicySettings(),
            rules=new_rules,
            activate=False,
        )

    replay_report = await run_evals(
        EvalRunRequest(
            policy_version=2,
            baseline_version=1,
            mode="deterministic",
            replay_conversation_ids=[conv_id],
        ),
        db_path=temp_db,
    )
    assert replay_report.total_cases == 1
    assert replay_report.changed_count == 1
    assert replay_report.results[0].actual.decision == "deny"
    assert replay_report.results[0].baseline_actual is not None
    assert replay_report.results[0].baseline_actual.decision == "allow"

    # Also test Tier 2 E2E mode with a mocked LLM provider
    class ScriptedEvalLLM(BaseLLMProvider):
        provider_name = "mock"
        model_name = "mock-eval"

        def __init__(self) -> None:
            self.step = 0

        async def generate(
            self,
            system_prompt: str,
            messages: list[LLMMessage],
            tools: list[ToolSpec] | None = None,
            temperature: float = 0.1,
        ) -> LLMResponse:
            self.step += 1
            if self.step == 1:
                return LLMResponse(
                    tool_calls=[
                        ToolCall(
                            id="t1",
                            name="check_refund_eligibility",
                            arguments={"order_id": "TH-1001", "sku": "THROW-LIN", "reason_type": "standard"},
                        )
                    ]
                )
            if self.step == 2:
                return LLMResponse(
                    tool_calls=[
                        ToolCall(
                            id="t2",
                            name="submit_refund",
                            arguments={"order_id": "TH-1001", "sku": "THROW-LIN", "reason_type": "standard"},
                        )
                    ]
                )
            return LLMResponse(text="Your refund of ₹2,400 for TH-1001 is complete.")

    e2e_report = await run_evals(
        EvalRunRequest(policy_version=1, mode="e2e", case_ids=["th1001_std"]),
        provider=ScriptedEvalLLM(),
        db_path=temp_db,
    )
    assert e2e_report.overall_pass_rate == 100.0
    assert e2e_report.results[0].actual.total_refund == 2400.0


def test_eval_cli_and_admin_endpoints(temp_db: Path, client: TestClient, tmp_path: Path):
    # CLI list & run
    assert eval_cli_main(["list"], db_path=temp_db) == 0

    out_md = tmp_path / "report.md"
    exit_code = eval_cli_main(
        [
            "run",
            "--policy-version",
            "1",
            "--suite",
            "base_policy,safety_and_isolation",
            "--synthetic",
            "--format",
            "markdown",
            "--out",
            str(out_md),
        ],
        db_path=temp_db,
    )
    assert exit_code == 0
    assert out_md.exists()
    assert "Policy v1" in out_md.read_text(encoding="utf-8")

    # Admin API requires admin auth
    assert client.get("/api/admin/evals/options").status_code == 403

    client.post(
        "/admin/login",
        data={"email": "admin@tamarindhome.local", "password": "adminsecret456"},
        follow_redirects=False,
    )

    opts = client.get("/api/admin/evals/options")
    assert opts.status_code == 200
    assert len(opts.json()["suites"]) >= 4

    run_res = client.post(
        "/api/admin/evals/run",
        json={
            "policy_version": 1,
            "mode": "deterministic",
            "suite_names": ["base_policy", "safety_and_isolation"],
            "include_synthetic": True,
        },
    )
    assert run_res.status_code == 200
    run_data = run_res.json()
    assert run_data["overall_pass_rate"] == 100.0
    assert Path(run_data["report_md_path"]).exists()
    assert Path(run_data["report_json_path"]).exists()
    run_id = run_data["run_id"]

    runs_list = client.get("/api/admin/evals/runs").json()["runs"]
    assert any(r["id"] == run_id for r in runs_list)

    export_md = client.get(f"/api/admin/evals/runs/{run_id}/export?format=markdown")
    assert export_md.status_code == 200
    assert "Eval Report" in export_md.text
