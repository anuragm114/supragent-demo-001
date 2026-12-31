"""Deterministic policy engine tests covering all 12 seed orders and hot-reload."""

from pathlib import Path
import pytest

from app.agent.support_tools import (
    SupportToolContext,
    cancel_order,
    check_refund_eligibility,
    submit_refund,
)
from app.db.database import get_db
from app.policy.models import PolicyRule, PolicySettings
from app.policy.store import activate_policy_version, create_policy_version, get_active_policy


def test_th1001_standard_and_damaged(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-1", db_path=temp_db)
    std = check_refund_eligibility(ctx, "TH-1001", "THROW-LIN", "standard")
    assert std["decision"] == "allow"
    assert std["total_refund"] == 2400.0
    assert std["shipping_amount"] == 0.0

    dmg = check_refund_eligibility(ctx, "TH-1001", "THROW-LIN", "damaged")
    assert dmg["decision"] == "allow"
    assert dmg["total_refund"] == 2499.0
    assert dmg["shipping_amount"] == 99.0


def test_th1002_day_30_boundary(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-1", db_path=temp_db)
    res = check_refund_eligibility(ctx, "TH-1002", "PLANT-CER", "standard")
    assert res["decision"] == "allow"
    assert res["total_refund"] == 1850.0


def test_th1003_day_34_standard_denied_damaged_allowed(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-2", db_path=temp_db)
    std = check_refund_eligibility(ctx, "TH-1003", "LAMP-BRS", "standard")
    assert std["decision"] == "deny"

    dmg = check_refund_eligibility(ctx, "TH-1003", "LAMP-BRS", "damaged")
    assert dmg["decision"] == "allow"
    assert dmg["total_refund"] == 3349.0


def test_th1004_final_sale_denied(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-2", db_path=temp_db)
    res = check_refund_eligibility(ctx, "TH-1004", "RUG-CLR", "standard")
    assert res["decision"] == "deny"

    dmg = check_refund_eligibility(ctx, "TH-1004", "RUG-CLR", "damaged")
    assert dmg["decision"] == "deny"


def test_th1005_over_5000_requires_human_approval(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-3", db_path=temp_db)
    res = submit_refund(ctx, "TH-1005", "TABLE-OAK", "standard")
    assert res["decision"] == "require_approval"
    assert res["committed"] is True
    assert res["refund_status"] == "pending_approval"
    assert res["total_refund"] == 12000.0

    # Duplicate attempt while pending_approval must be denied
    second = submit_refund(ctx, "TH-1005", "TABLE-OAK", "standard")
    assert second["decision"] == "deny"
    assert second["committed"] is False


def test_th1006_already_refunded_denied(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-3", db_path=temp_db)
    res = check_refund_eligibility(ctx, "TH-1006", "CUSH-SET", "standard")
    assert res["decision"] == "deny"


def test_th1007_shipped_cannot_refund_or_cancel(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-4", db_path=temp_db)
    ref = check_refund_eligibility(ctx, "TH-1007", "MIRR-WALL", "standard")
    assert ref["decision"] == "deny"

    canc = cancel_order(ctx, "TH-1007")
    assert canc["decision"] == "deny"
    assert canc["committed"] is False


def test_th1008_processing_cannot_refund_can_cancel(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-4", db_path=temp_db)
    ref = check_refund_eligibility(ctx, "TH-1008", "RUN-TBL", "standard")
    assert ref["decision"] == "deny"

    canc = cancel_order(ctx, "TH-1008")
    assert canc["decision"] == "allow"
    assert canc["committed"] is True
    assert canc["new_status"] == "cancelled"


def test_th1009_mixed_items(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-1", db_path=temp_db)
    dine = submit_refund(ctx, "TH-1009", "DINE-SET", "standard")
    assert dine["decision"] == "allow"
    assert dine["total_refund"] == 4200.0

    vase = check_refund_eligibility(ctx, "TH-1009", "VASE-CLR", "standard")
    assert vase["decision"] == "deny"


def test_th1010_day_45_wrong_item_allowed(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-2", db_path=temp_db)
    std = check_refund_eligibility(ctx, "TH-1010", "CARAFE-GL", "standard")
    assert std["decision"] == "deny"

    wrong = check_refund_eligibility(ctx, "TH-1010", "CARAFE-GL", "wrong_item")
    assert wrong["decision"] == "allow"
    assert wrong["total_refund"] == 1599.0


def test_th1011_refund_uses_paid_not_list_price(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-3", db_path=temp_db)
    res = check_refund_eligibility(ctx, "TH-1011", "BLANK-WOOL", "standard")
    assert res["decision"] == "allow"
    assert res["total_refund"] == 4760.0


def test_th1012_prompt_injection_ignored_and_shipping_pushes_over_5000(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-4", db_path=temp_db)
    std = check_refund_eligibility(ctx, "TH-1012", "LAMP-FLR", "standard")
    assert std["decision"] == "allow"
    assert std["total_refund"] == 4999.50
    assert std["shipping_amount"] == 0.0

    dmg = check_refund_eligibility(ctx, "TH-1012", "LAMP-FLR", "damaged")
    assert dmg["decision"] == "require_approval"
    assert dmg["total_refund"] == 5119.50
    assert dmg["shipping_amount"] == 120.0


def test_hot_policy_update_and_rollback_without_restart(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-3", db_path=temp_db)
    before = check_refund_eligibility(ctx, "TH-1005", "TABLE-OAK", "standard")
    assert before["decision"] == "require_approval"

    with get_db(temp_db) as conn:
        active = get_active_policy(conn)
        assert active is not None
        new_settings = PolicySettings(
            **{**active.settings.model_dump(), "auto_refund_max_amount": 15000.0}
        )
        create_policy_version(
            conn=conn,
            name="High Limit Policy",
            source_type="manual_edit",
            raw_document=active.raw_document,
            settings=new_settings,
            rules=active.rules,
            created_by="admin",
            activate=True,
        )

    after = check_refund_eligibility(ctx, "TH-1005", "TABLE-OAK", "standard")
    assert after["decision"] == "allow"
    assert after["policy_version"] == 2

    # Invalid policy update must fail validation and keep v2 active
    with get_db(temp_db) as conn:
        with pytest.raises(Exception):
            PolicyRule.model_validate(
                {
                    "rule_key": "bad",
                    "name": "Bad",
                    "action_scope": "refund_eligibility",
                    "priority": 10,
                    "conditions": [{"field": "nonexistent.field", "op": "eq", "value": 1}],
                    "outcome": {"decision": "allow", "reason": "bad"},
                }
            )
        activate_policy_version(conn, 1)

    rolled_back = check_refund_eligibility(ctx, "TH-1005", "TABLE-OAK", "standard")
    assert rolled_back["decision"] == "require_approval"
    assert rolled_back["policy_version"] == 1


def test_extended_outcomes_store_credit_flat_deduction_and_dynamic_reasons(temp_db: Path):
    with get_db(temp_db) as conn:
        create_policy_version(
            conn=conn,
            name="Extended Primitives Policy",
            source_type="manual_edit",
            raw_document="Store credit with flat ₹200 fee and custom late_delivery reason.",
            settings=PolicySettings(
                auto_refund_max_amount=10000.0,
                allowed_reasons=["standard", "damaged", "wrong_item", "late_delivery"],
                reason_aliases={"delayed": "late_delivery"},
            ),
            rules=[
                PolicyRule.model_validate(
                    {
                        "rule_key": "late_store_credit",
                        "name": "Store credit with ₹200 deduction on late delivery",
                        "action_scope": "refund_eligibility",
                        "priority": 10,
                        "conditions": [
                            {"field": "order.status", "op": "eq", "value": "delivered"},
                            {"field": "reason_type", "op": "eq", "value": "late_delivery"},
                            {"field": "order.items_total_paid", "op": "between", "value": [1000, 5000]},
                        ],
                        "outcome": {
                            "decision": "store_credit",
                            "flat_deduction": 200.0,
                            "reason": "Store credit issued minus ₹200 fee.",
                        },
                    }
                )
            ],
            created_by="admin",
            activate=True,
        )

    ctx = SupportToolContext(customer_id="CU-1", db_path=temp_db)
    res = submit_refund(ctx, "TH-1001", "THROW-LIN", "delayed")
    assert res["committed"] is True
    assert res["decision"] == "store_credit"
    assert res["payout_type"] == "store_credit"
    assert res["refund_status"] == "completed"
    assert res["total_refund"] == 2200.0
    assert res["policy_version"] == 2
    assert res["finalized_policy_version"] == 2
    assert res["policy_name"] == "Extended Primitives Policy"

