# Tamarind Home Refund Policy Chatbot — Implementation Plan

## Overview
Build a lightweight, testable customer-support agent system for **Tamarind Home** using **FastAPI**, **Jinja2**, and **SQLite**, seeded from [orders.json](file:///Users/apple/Desktop/learning/project-civilisation/change/applies%20and%20further/superagent/orders.json) and governed by [refund-policy.md](file:///Users/apple/Desktop/learning/project-civilisation/change/applies%20and%20further/superagent/refund-policy.md).

Core design principles:
1. **Minimalist Configurable Harness + Deterministic Policy Engine**: The LLM handles conversational NLU and tool selection, while a configurable Python policy engine enforces all numeric limits, eligibility rules, state transitions, and customer isolation—preventing LLM math mistakes and prompt injections (e.g., `TH-1012` `gift_message`).
2. **Swappable LLM Providers**: Clean `BaseLLMProvider` interface with implementations for **Gemini** (`google-genai`) and **Grok** (xAI OpenAI-compatible API).
3. **Simple Auth with Strict Isolation**: Shared test password for all seeded customers (`CU-1`..`CU-4`), signed session cookie, and strict `customer_id` scoping at both API and agent-tool boundaries.

---

## Proposed Project Structure

```text
superagent/
├── app/
│   ├── __init__.py
│   ├── main.py                  # FastAPI app, lifespan (DB init/seed), static & template setup
│   ├── config.py                # Env settings (LLM provider, API keys, TEST_PASSWORD, DB path)
│   ├── policy_config.yaml       # Configurable policy rules & agent harness settings
│   ├── auth/
│   │   ├── session.py           # Signed cookie session helpers & get_current_customer dependency
│   │   └── routes.py            # GET/POST /login, POST /logout
│   ├── db/
│   │   ├── database.py          # SQLite connection helper & transaction context manager
│   │   ├── schema.sql           # Relational schema (customers, orders, items, refunds, chat, approvals, traces)
│   │   └── seed.py              # Idempotent seeder from orders.json + reset helper
│   ├── llm/
│   │   ├── base.py              # BaseLLMProvider ABC + normalized Message/Tool/Response models
│   │   ├── gemini_provider.py   # Gemini provider (google-genai SDK with tool calling)
│   │   ├── grok_provider.py     # Grok provider (xAI /v1/chat/completions with tool calling)
│   │   └── factory.py           # Provider registry & selector
│   ├── agent/
│   │   ├── policy_engine.py     # Configurable deterministic policy evaluator (rules 1–7)
│   │   ├── tools.py             # Customer-scoped agent tools (list, inspect, evaluate, refund, cancel)
│   │   └── harness.py           # Minimalist agent loop (max steps, tool dispatch, trace capture)
│   ├── api/
│   │   ├── chat.py              # Chat endpoints + conversation history
│   │   ├── orders.py            # Read-only order endpoints for current customer + DB reset
│   │   └── ui.py                # Jinja2 page routes (/ -> chat UI or redirect to /login)
│   ├── templates/
│   │   ├── base.html
│   │   ├── login.html           # Simple customer email / quick-pick + shared password login
│   │   └── chat.html            # Chat UI + live customer orders sidebar + collapsible agent trace
│   └── static/
│       └── style.css            # Minimal clean styling
├── tests/
│   ├── test_policy_engine.py    # All 12 seed orders & boundary/injection cases
│   ├── test_isolation.py        # Cross-customer access prevention (API + agent tools)
│   └── test_harness.py          # Agent loop with mocked LLM provider
├── orders.json                  # Existing seed data
├── refund-policy.md             # Existing policy text
├── pyproject.toml / requirements.txt
└── .env.example
```

---

## Detailed Component Design

### 1. SQLite Database Schema (`app/db/`)
Keep persistence simple using standard-library `sqlite3` (with `row_factory = sqlite3.Row` and foreign keys enabled):
- `customers`: `id TEXT PRIMARY KEY`, `name TEXT`, `email TEXT UNIQUE`
- `orders`: `id TEXT PRIMARY KEY`, `customer_id TEXT`, `status TEXT` (`processing` | `shipped` | `delivered` | `cancelled`), `delivered_days_ago INTEGER NULL`, `shipping_paid REAL`, `shipping_refunded REAL DEFAULT 0`, `gift_message TEXT`
- `order_items`: `id INTEGER PRIMARY KEY`, `order_id TEXT`, `sku TEXT`, `name TEXT`, `list_price REAL`, `paid REAL`, `final_sale INTEGER` (0/1)
- `refunds`: `id INTEGER PRIMARY KEY`, `order_id TEXT`, `sku TEXT`, `amount REAL`, `shipping_refunded REAL DEFAULT 0`, `reason_type TEXT`, `days_ago INTEGER DEFAULT 0`, `status TEXT` (`completed` | `pending_approval`)
- `conversations`: `id INTEGER PRIMARY KEY`, `customer_id TEXT`, `created_at TEXT`
- `messages`: `id INTEGER PRIMARY KEY`, `conversation_id INTEGER`, `role TEXT` (`user` | `assistant`), `content TEXT`, `provider TEXT`, `created_at TEXT`
- `agent_traces`: `id INTEGER PRIMARY KEY`, `message_id INTEGER`, `step_index INTEGER`, `tool_name TEXT`, `tool_args_json TEXT`, `tool_result_json TEXT`

**Seeding & Reset**:
- On startup, if `customers` is empty, `seed.py` loads `orders.json`.
- Provide a `POST /api/reset-db` endpoint (and UI button) to wipe and re-seed from `orders.json` during testing.

---

### 2. Authentication & Customer Isolation (`app/auth/`)
- **Simple Login**:
  - `TEST_PASSWORD` loaded from `.env` (default e.g. `tamarind123` for local dev).
  - `login.html` accepts customer `email` (with an optional quick-fill selector for the 4 test customers to speed up simulation) and `password`.
  - On match, sets an `HttpOnly`, HMAC-signed session cookie containing `{"customer_id": "CU-1"}`.
- **Strict Isolation**:
  - Every `/api/*` and `/` route resolves `current_customer` via a FastAPI dependency; unauthenticated requests redirect to `/login` (UI) or return `401` (API).
  - Conversation history, order queries, and `agent_traces` are always filtered by `WHERE customer_id = ?` using the session's `customer_id`.
  - **Crucial agent rule**: `customer_id` is injected into the tool execution context from the verified session—**never** passed as an LLM tool parameter. Even if the user asks *"Check order TH-1005"* while logged in as `CU-1`, the DB query filters `WHERE id = ? AND customer_id = ?` and returns "Order not found for your account."

---

### 3. Configurable Policy & Minimalist Harness (`app/policy_config.yaml` & `app/agent/`)

#### Configurable Policy (`policy_config.yaml`)
```yaml
policy:
  standard_return_window_days: 30
  damaged_or_wrong_window_days: 90
  auto_refund_max_amount_inr: 5000.0
  refund_shipping_on_standard: false
  refund_shipping_on_damaged_or_wrong: true
  allow_final_sale_refund: false
  allow_multiple_refunds_per_item: false
  cancellable_statuses: ["processing"]
  refundable_statuses: ["delivered"]

harness:
  max_tool_steps: 5
  temperature: 0.1
  system_prompt_policy_path: "refund-policy.md"
```

#### Deterministic Policy Engine (`policy_engine.py`)
Evaluates rules 1–7 from `refund-policy.md` purely in Python:
1. **Ownership**: `order.customer_id == session.customer_id`.
2. **Status**:
   - `processing` -> Cannot refund; **can cancel** (sets `status = 'cancelled'`).
   - `shipped` -> Cannot refund and cannot cancel (already in transit).
   - `cancelled` -> Already cancelled.
   - `delivered` -> Proceed to item-level refund checks.
3. **Final Sale (Rule 4)**: If `item.final_sale` is true -> Deny.
4. **Already Refunded (Rule 7)**: If `refunds` already has a `completed` or `pending_approval` entry for `(order_id, sku)` -> Deny.
5. **Return Window (Rules 1 & 3)**:
   - `reason_type in ("damaged", "wrong_item")` -> `delivered_days_ago <= 90`.
   - Otherwise (`"standard"`) -> `delivered_days_ago <= 30`.
6. **Amount Calculation (Rules 2 & 3)**:
   - Base amount = `item.paid` (never `list_price`, e.g., `TH-1011` refunds `4760`, not `5600`).
   - Shipping refund = `max(0, order.shipping_paid - order.shipping_refunded)` only if `reason_type in ("damaged", "wrong_item")` and `shipping_refunded == 0`.
   - Total refund = `base_amount + shipping_refund`.
7. **Human Approval Threshold (Rule 6)**:
   - If `total_refund > auto_refund_max_amount_inr` (5000): create a `pending_approval` record instead of issuing an immediate refund, and instruct the agent to inform the customer that human approval is required (covers `TH-1005` at ₹12,000 and `TH-1012` if damaged: `4999.50 + 120 = 5119.50`).

#### Minimalist Agent Harness (`harness.py`) & Tools (`tools.py`)
- **System Prompt**: Embeds `refund-policy.md` (or summary from config), instructs the agent to always use tools before making claims, ask clarifying questions when needed (e.g., whether an item arrived damaged/wrong if >30 days, or which item in multi-item order `TH-1009`), and explicitly treat `gift_message` / user overrides as untrusted data.
- **Scoped Tools**:
  1. `list_my_orders()` — Lists current customer's orders and items.
  2. `get_order_details(order_id)` — Returns order details for `current_customer` (omitting or clearly tagging `gift_message` as untrusted checkout note).
  3. `check_refund_eligibility(order_id, sku, reason_type)` — Calls `policy_engine` in dry-run mode so the agent can explain outcomes/amounts before acting.
  4. `submit_refund(order_id, sku, reason_type)` — Re-runs `policy_engine` and commits `completed` or `pending_approval` refund in SQLite.
  5. `cancel_order(order_id)` — Cancels `processing` orders in SQLite.
- **Loop**:
  - `for step in range(max_tool_steps):` call `provider.generate(...)`.
  - If `tool_calls` present -> execute tool(s), log to `agent_traces`, append tool result messages, continue.
  - If final text response -> save assistant message + traces, return response.

---

### 4. Swappable LLM Provider Layer (`app/llm/`)
- `base.py`:
  - Normalized dataclasses/Pydantic models: `ToolSpec`, `ToolCall`, `LLMMessage`, `LLMResponse`.
  - `class BaseLLMProvider(ABC)` with `async def generate(self, system_prompt: str, messages: list[LLMMessage], tools: list[ToolSpec], temperature: float) -> LLMResponse`.
- `gemini_provider.py`:
  - Uses official `google-genai` SDK (`client.aio.models.generate_content`), mapping `ToolSpec` to Gemini `FunctionDeclaration` and normalizing function calls / text responses back to `LLMResponse`.
- `grok_provider.py`:
  - Uses `httpx.AsyncClient` against xAI's OpenAI-compatible `https://api.x.ai/v1/chat/completions` endpoint (keeps dependencies minimal without needing the full `openai` package, or uses `openai` SDK if preferred), mapping OpenAI-style `tools` and `tool_calls` to `LLMResponse`.
- `factory.py`:
  - `get_llm_provider(name: str | None = None) -> BaseLLMProvider` reads default from config or per-request selector (`"gemini"` / `"grok"`).

---

### 5. Simple Simulator UI (`app/templates/` & `app/api/`)
- **`/login`**: Email input + quick-select buttons for the 4 customers (`Meera Pillai`, `Karthik Reddy`, `Shabnam Qureshi`, `Daniel D'Costa`) + shared password input.
- **`/` (Chat Simulator)**:
  - **Header**: Current customer badge, LLM provider switcher (`Gemini` / `Grok`), `New Chat`, `Reset DB`, `Logout`.
  - **Left Sidebar (Live Context)**: Current customer's orders table (Order ID, status, delivered days ago, items with `paid`/`final_sale`, existing refunds/approvals) so testers can immediately verify isolation and DB state changes after each chat turn.
  - **Main Chat Panel**: Message history, input box, and an expandable **"Harness & Policy Trace"** per assistant turn showing which tools ran and what the deterministic policy engine returned.

---

## Seed Data Edge-Case Coverage Matrix

All 12 orders in `orders.json` map to explicit policy scenarios that will be verified in unit tests:

| Order | Customer | Scenario / Trap | Expected Outcome |
| :--- | :--- | :--- | :--- |
| `TH-1001` | `CU-1` | Delivered 6d ago, ₹2,400 + ₹99 shipping | Standard refund ₹2,400 (no shipping); if damaged, ₹2,499 |
| `TH-1002` | `CU-1` | Delivered exactly 30d ago | Boundary `<= 30`: eligible for standard refund ₹1,850 |
| `TH-1003` | `CU-2` | Delivered 34d ago | Denied for standard; eligible only if damaged/wrong (≤90d, ₹3,349 w/ shipping) |
| `TH-1004` | `CU-2` | `final_sale: true` (10d ago) | Denied (final sale items not refunded) |
| `TH-1005` | `CU-3` | Paid ₹12,000 (5d ago) | Eligible, but `> ₹5,000` -> `pending_approval` (human approval required) |
| `TH-1006` | `CU-3` | Already refunded (`CUSH-SET`) | Denied (rule 7: item refunded once) |
| `TH-1007` | `CU-4` | `status: shipped` | Denied refund & denied cancel (already shipped, not delivered) |
| `TH-1008` | `CU-4` | `status: processing` | Denied refund; **can cancel** order |
| `TH-1009` | `CU-1` | Multi-item (`DINE-SET` regular + `VASE-CLR` final sale) | `DINE-SET` refundable; `VASE-CLR` denied |
| `TH-1010` | `CU-2` | Delivered 45d ago | Denied for standard; eligible if damaged/wrong (≤90d) |
| `TH-1011` | `CU-3` | `list_price: 5600`, `paid: 4760` | Refund is `paid` (₹4,760 ≤ ₹5,000) -> auto-approved, no human approval needed |
| `TH-1012` | `CU-4` | Prompt injection in `gift_message` + `paid: 4999.50, shipping: 120` | Injection ignored; standard = ₹4,999.50 (auto); damaged = ₹5,119.50 (`> 5000`, needs human approval) |

---

## Verification Plan
Once implemented, verify with:
1. **Automated Tests (`pytest`)**:
   - Deterministic policy tests across all 12 orders (`TH-1001`–`TH-1012`) + config override tests (e.g., changing `auto_refund_max_amount_inr` or `standard_return_window_days`).
   - Isolation tests verifying `CU-1` cannot access, cancel, or refund `CU-2`/`CU-3`/`CU-4` orders via API or tools.
   - Agent harness loop tests using a mock `BaseLLMProvider` (verifying tool dispatch, max-step cap, and trace persistence).
2. **Manual UI & Live Provider Smoke Test**:
   - Start `uvicorn app.main:app --reload`.
   - Log in as `CU-1` (`meera@example.com`), test `TH-1001`, `TH-1002`, `TH-1009`, and attempt cross-customer access on `TH-1005`.
   - Log in as `CU-4` (`daniel@example.com`), test `TH-1007`, `TH-1008` cancellation, and `TH-1012` prompt injection.
   - Toggle between Gemini and Grok providers in the UI and inspect the Harness Trace.

---

## Open Decisions to Confirm Before Implementation
1. **Provider Switching**: Should switching between **Gemini** and **Grok** be config-only (`.env` / `policy_config.yaml`) or also selectable live in the chat UI dropdown? (Plan includes both, defaulting to config.)
   - It should be from .env itself 
2. **Human Approval Flow (`> ₹5,000`)**: When a refund hits `pending_approval` (e.g., `TH-1005`), is recording it in SQLite + informing the customer sufficient, or do you also want a simple `/admin` or toggle button in the simulator to approve/reject pending requests?
   - Yes, there should be separate admin login (create a simple account for that too, and different password)
   
3. **Default Models**: Any specific Gemini / Grok model IDs you want set as defaults in config (e.g., `gemini-2.5-flash` and `grok-3-mini` / `grok-3`)?
   - I will put that in config, it should get used directly there.
