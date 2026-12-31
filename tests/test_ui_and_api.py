"""End-to-end Jinja UI rendering, manual admin policy CRUD, and error-handling tests."""

from fastapi.testclient import TestClient


def test_ui_pages_and_admin_policy_crud_flow(client: TestClient, monkeypatch):
    # Unauthenticated / redirects to /login
    root_redir = client.get("/", follow_redirects=False)
    assert root_redir.status_code == 303
    assert root_redir.headers["location"] == "/login"

    # Login page renders
    assert client.get("/login").status_code == 200
    assert client.get("/admin/login").status_code == 200

    # Customer login -> / renders chat UI
    client.post(
        "/login",
        data={"email": "meera@example.com", "password": "testpass123"},
        follow_redirects=False,
    )
    chat_page = client.get("/")
    assert chat_page.status_code == 200
    assert "Meera Pillai" in chat_page.text
    assert "TH-1001" in chat_page.text
    assert "Reset Demo Orders" not in chat_page.text

    # Customer cannot call admin reset-orders or old /api/reset-db
    assert client.post("/api/admin/reset-orders").status_code == 403
    assert client.post("/api/reset-db").status_code == 404

    # Missing Gemini API key returns clean 400 JSON instead of 500
    monkeypatch.setenv("GEMINI_API_KEY", "")
    from app.config import get_settings
    get_settings.cache_clear()
    err_chat = client.post("/api/chat", json={"message": "Hello"})
    assert err_chat.status_code == 400
    assert "GEMINI_API_KEY" in err_chat.json()["detail"]

    # Admin login -> /admin renders admin console
    client.post(
        "/admin/login",
        data={"email": "admin@tamarindhome.local", "password": "adminsecret456"},
        follow_redirects=False,
    )
    admin_page = client.get("/admin")
    assert admin_page.status_code == 200
    assert "Refund Approval Queue" in admin_page.text
    assert "Reset Demo Orders" in admin_page.text

    # Admin can reset demo orders
    assert client.post("/api/admin/reset-orders").status_code == 200

    # Admin bird's-eye overview returns all 4 customers & 12 orders
    ov = client.get("/api/admin/overview")
    assert ov.status_code == 200
    ov_data = ov.json()
    assert ov_data["summary"]["total_customers"] == 4
    assert ov_data["summary"]["total_orders"] == 12
    assert len(ov_data["customers"]) == 4
    assert len(ov_data["orders"]) == 12

    # Admin customer chats endpoint lists and inspects customer conversations
    chats_res = client.get("/api/admin/chats")
    assert chats_res.status_code == 200
    assert chats_res.json()["chats"] == []

    # Create a customer conversation + message + trace directly in DB and verify admin sees it
    from app.db.database import get_db
    import json

    with get_db() as conn:
        conv_cur = conn.execute(
            "INSERT INTO conversations (owner_role, owner_id, title) VALUES ('customer', 'CU-1', 'Support Chat')"
        )
        conv_id = int(conv_cur.lastrowid)
        conn.execute(
            "INSERT INTO messages (conversation_id, role, content, provider) VALUES (?, 'user', 'Help with TH-1001', '')",
            (conv_id,),
        )
        msg_cur = conn.execute(
            "INSERT INTO messages (conversation_id, role, content, provider) VALUES (?, 'assistant', 'Checked TH-1001.', 'mock:m1')",
            (conv_id,),
        )
        conn.execute(
            """
            INSERT INTO agent_traces (message_id, step_index, tool_name, tool_args_json, tool_result_json)
            VALUES (?, 1, 'get_order_details', ?, ?)
            """,
            (int(msg_cur.lastrowid), json.dumps({"order_id": "TH-1001"}), json.dumps({"status": "delivered"})),
        )

    chats_after = client.get("/api/admin/chats?customer_id=CU-1").json()
    assert len(chats_after["chats"]) == 1
    assert chats_after["chats"][0]["message_count"] == 2

    detail = client.get(f"/api/admin/chats/{conv_id}").json()
    assert detail["conversation"]["customer_id"] == "CU-1"
    assert len(detail["messages"]) == 2
    assert detail["messages"][1]["traces"][0]["tool_name"] == "get_order_details"
    assert len(detail["orders"]) == 3

    # Admin manual policy save -> creates v2 and activates without restart
    policy_res = client.get("/api/admin/policy").json()["active_policy"]
    policy_res["name"] = "Updated Manual Policy"
    policy_res["settings"]["auto_refund_max_amount"] = 7000.0

    save_res = client.post(
        "/api/admin/policy/save",
        json={
            "name": policy_res["name"],
            "raw_document": policy_res["raw_document"],
            "settings": policy_res["settings"],
            "rules": policy_res["rules"],
            "activate": True,
        },
    )
    assert save_res.status_code == 200
    assert save_res.json()["active_policy"]["version_number"] == 2

    # Rollback to v1 and reset-base
    rb = client.post("/api/admin/policy/versions/1/activate")
    assert rb.status_code == 200
    assert rb.json()["active_policy"]["version_number"] == 1

    reset = client.post("/api/admin/policy/reset-base")
    assert reset.status_code == 200
    assert reset.json()["active_policy"]["version_number"] == 3
