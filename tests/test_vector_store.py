"""Tests for local TF-IDF vector-like policy chunking and retrieval."""

from pathlib import Path

from app.agent.support_tools import SupportToolContext, search_policy
from app.db.database import get_db
from app.policy.models import PolicyRule, PolicySettings
from app.policy.store import create_policy_version


def test_search_policy_retrieves_relevant_base_clauses(temp_db: Path):
    ctx = SupportToolContext(customer_id="CU-1", db_path=temp_db)

    final_sale_hits = search_policy(ctx, "Are final sale items eligible for refund?")
    assert final_sale_hits["policy_version"] == 1
    combined = " ".join(m["content"].lower() for m in final_sale_hits["matches"])
    assert "final sale" in combined

    damaged_hits = search_policy(ctx, "damaged item 90 days shipping")
    combined_dmg = " ".join(m["content"].lower() for m in damaged_hits["matches"])
    assert "90" in combined_dmg and "shipping" in combined_dmg


def test_search_policy_reflects_newly_uploaded_policy_immediately(temp_db: Path):
    custom_doc = (
        "# Holiday Return Policy\n\n"
        "1. Electronics have a 7-day return window with a 10% restocking fee.\n"
        "2. Gift cards are strictly non-refundable.\n"
    )
    with get_db(temp_db) as conn:
        create_policy_version(
            conn=conn,
            name="Holiday Policy",
            source_type="doc_upload",
            raw_document=custom_doc,
            settings=PolicySettings(auto_refund_max_amount=7500.0),
            rules=[
                PolicyRule.model_validate(
                    {
                        "rule_key": "holiday_default",
                        "name": "Holiday standard",
                        "action_scope": "refund_eligibility",
                        "priority": 50,
                        "conditions": [],
                        "outcome": {
                            "decision": "allow",
                            "refund_percent": 90.0,
                            "reason": "10% restocking fee applies.",
                        },
                    }
                )
            ],
            created_by="admin",
            activate=True,
        )

    ctx = SupportToolContext(customer_id="CU-1", db_path=temp_db)
    hits = search_policy(ctx, "electronics restocking fee gift cards")
    assert hits["policy_version"] == 2
    combined = " ".join(m["content"].lower() for m in hits["matches"])
    assert "restocking fee" in combined


def test_scope_filtered_search_and_capability_extension_indexes(temp_db: Path):
    from app.policy.vector_store import search_capabilities_index, search_extension_recipes_index

    ctx = SupportToolContext(customer_id="CU-1", db_path=temp_db)
    cancel_hits = search_policy(ctx, "processing shipped", scope="cancel", top_k=3)
    assert all(m["action_scope"] in ("cancel", "general") for m in cancel_hits["matches"])
    assert any("enforcement_status" in m for m in cancel_hits["matches"])

    cap_hits = search_capabilities_index("store credit cash refund")
    assert any(c["identifier"] == "store_credit" for c in cap_hits)

    recipe_hits = search_extension_recipes_index("vip gold loyalty tier customer")
    assert any(r["key"] == "customer_tier" for r in recipe_hits)

