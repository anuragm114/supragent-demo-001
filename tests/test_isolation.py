"""Customer-vs-customer and customer-vs-admin isolation tests."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.agent.support_tools import SupportToolContext, get_order_details, submit_refund


def test_tool_level_customer_isolation(temp_db: Path):
    cu1 = SupportToolContext(customer_id="CU-1", db_path=temp_db)
    # TH-1005 belongs to CU-3
    res = get_order_details(cu1, "TH-1005")
    assert "error" in res

    refund_attempt = submit_refund(cu1, "TH-1005", "TABLE-OAK", "standard")
    assert "error" in refund_attempt


def test_api_customer_and_admin_isolation(client: TestClient, temp_db: Path):
    # Unauthenticated API calls must be rejected
    assert client.get("/api/orders").status_code == 401
    assert client.get("/api/admin/approvals").status_code == 403

    # Log in as CU-1 with wrong password -> 401
    bad_login = client.post(
        "/login",
        data={"email": "meera@example.com", "password": "wrongpassword"},
        follow_redirects=False,
    )
    assert bad_login.status_code == 401

    # Log in as CU-1 with shared test password
    ok_login = client.post(
        "/login",
        data={"email": "meera@example.com", "password": "testpass123"},
        follow_redirects=False,
    )
    assert ok_login.status_code == 303

    orders_resp = client.get("/api/orders")
    assert orders_resp.status_code == 200
    order_ids = {o["id"] for o in orders_resp.json()["orders"]}
    assert order_ids == {"TH-1001", "TH-1002", "TH-1009"}

    # Customer cannot access admin endpoints
    assert client.get("/api/admin/approvals").status_code == 403
    assert client.get("/api/admin/policy").status_code == 403

    # Create a pending_approval refund for CU-3 (TH-1005) directly via CU-3 tool context
    cu3 = SupportToolContext(customer_id="CU-3", db_path=temp_db)
    submit_refund(cu3, "TH-1005", "TABLE-OAK", "standard")

    # Admin login with separate ADMIN_PASSWORD
    admin_bad = client.post(
        "/admin/login",
        data={"email": "admin@tamarindhome.local", "password": "testpass123"},
        follow_redirects=False,
    )
    assert admin_bad.status_code == 401

    admin_ok = client.post(
        "/admin/login",
        data={"email": "admin@tamarindhome.local", "password": "adminsecret456"},
        follow_redirects=False,
    )
    assert admin_ok.status_code == 303

    # Admin cannot hit customer-only /api/orders
    assert client.get("/api/orders").status_code == 401

    # Admin sees TH-1005 pending approval initiated under v1
    approvals = client.get("/api/admin/approvals").json()["approvals"]
    pending = [a for a in approvals if a["order_id"] == "TH-1005" and a["status"] == "pending_approval"]
    assert len(pending) == 1
    assert pending[0]["policy_version"] == 1
    assert pending[0]["matched_rule_key"] == "allow_standard_window"
    assert pending[0]["approval_gate_rule_key"] == "require_human_approval_over_limit"
    assert pending[0]["finalized_policy_version"] is None

    # Admin notifications endpoint sees TH-1005 pending approval
    admin_notifs = client.get("/api/admin/notifications").json()
    assert admin_notifs["pending_count"] == 1
    assert admin_notifs["pending_items"][0]["order_id"] == "TH-1005"

    # Switch active policy to v2 before admin finalizes approval -> audit captures init v1 vs final v2
    v1_pol = client.get("/api/admin/policy").json()["active_policy"]
    client.post(
        "/api/admin/policy/save",
        json={
            "name": "Updated Policy Before Approval",
            "raw_document": v1_pol["raw_document"],
            "settings": v1_pol["settings"],
            "rules": v1_pol["rules"],
            "activate": True,
        },
    )

    decide = client.post(
        f"/api/admin/approvals/{pending[0]['id']}/decide",
        json={"decision": "approve"},
    )
    assert decide.status_code == 200
    decide_data = decide.json()
    assert decide_data["status"] == "completed"
    assert decide_data["initiated_policy_version"] == 1
    assert decide_data["finalized_policy_version"] == 2
    assert decide_data["finalized_policy_name"] == "Updated Policy Before Approval"

    # Admin pending notifications now drop to 0
    assert client.get("/api/admin/notifications").json()["pending_count"] == 0

    # Re-fetch approvals and verify both policy versions are persisted
    updated_row = next(
        a for a in client.get("/api/admin/approvals").json()["approvals"] if a["id"] == pending[0]["id"]
    )
    assert updated_row["policy_version"] == 1
    assert updated_row["finalized_policy_version"] == 2

    # CU-1 cannot see or ack CU-3's notification
    client.post("/login", data={"email": "meera@example.com", "password": "testpass123"})
    assert client.get("/api/notifications").json()["notifications"] == []
    assert client.post(f"/api/notifications/{pending[0]['id']}/ack").status_code == 404

    # CU-3 polls /api/notifications, receives approval notification, and acks it
    client.post("/login", data={"email": "shabnam@example.com", "password": "testpass123"})
    cu3_notifs = client.get("/api/notifications").json()["notifications"]
    assert len(cu3_notifs) == 1
    assert cu3_notifs[0]["order_id"] == "TH-1005"
    assert cu3_notifs[0]["finalized_policy_version"] == 2

    ack = client.post(f"/api/notifications/{pending[0]['id']}/ack")
    assert ack.status_code == 200
    assert client.get("/api/notifications").json()["notifications"] == []
