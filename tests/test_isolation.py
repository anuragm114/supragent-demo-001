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

    # Admin sees TH-1005 pending approval and approves it
    approvals = client.get("/api/admin/approvals").json()["approvals"]
    pending = [a for a in approvals if a["order_id"] == "TH-1005" and a["status"] == "pending_approval"]
    assert len(pending) == 1

    decide = client.post(
        f"/api/admin/approvals/{pending[0]['id']}/decide",
        json={"decision": "approve"},
    )
    assert decide.status_code == 200
    assert decide.json()["status"] == "completed"
