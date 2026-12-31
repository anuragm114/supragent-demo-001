# Tamarind Home Refund Policy Chatbot — Implementation Plan

## Overview
Build a lightweight, testable, hot-configurable customer-support agent system for **Tamarind Home** using **FastAPI**, **Jinja2**, and **SQLite**, seeded from [orders.json](file:///Users/apple/Desktop/learning/project-civilisation/change/applies%20and%20further/superagent/orders.json) and bootstrapped from [refund-policy.md](file:///Users/apple/Desktop/learning/project-civilisation/change/applies%20and%20further/superagent/refund-policy.md).

Core design principles:
1. **Base Harness & Hot-Loadable Policy Setup**: Both agents share a configurable `BaseAgentHarness` loaded from base defaults (`policy_config.yaml` + `refund-policy.md`) and persisted in SQLite. Policies can be created, uploaded, edited, or rolled back at runtime without restarting or taking the server down.
2. **Data-Driven Rule Engine + Vector-Like Policy Tools**: Policies are stored as structured rules in SQLite (evaluated deterministically in Python—immune to LLM math errors and prompt injections like `TH-1012` `gift_message`) **and** indexed into local vector-like `policy_chunks` (TF-IDF / cosine similarity search tool `search_policy`) so arbitrary policy documents and edge-case clauses work seamlessly without hardcoding.
3. **Dual-Agent Architecture**:
   - **Support Agent**: Handles customer queries, checks orders, searches policy chunks, runs deterministic refund/cancellation rules, and commits actions.
   - **Policy Builder Agent**: Admin-only agent that converts uploaded policy documents (`.md`/`.txt`) or natural-language admin chat instructions into validated, persisted policy rules and vector chunks.
4. **Swappable LLM Providers (`.env`-Driven)**: Clean `BaseLLMProvider` interface with implementations for **Gemini** (`google-genai`) and **Grok** (xAI OpenAI-compatible API). Provider and model IDs are configured via `.env` / config.
5. **Dual Role Auth & Strict Isolation**:
   - **Customer Login**: Shared `TEST_PASSWORD` for all seeded customers (`CU-1`..`CU-4`), signed session cookie, and strict `customer_id` scoping at both API and agent-tool boundaries.
   - **Separate Admin Login**: Separate admin account (`ADMIN_EMAIL` & `ADMIN_PASSWORD` in `.env`) with isolated `/admin` routes for managing pending approvals, editing policy rules manually, uploading policy docs, and chatting with the Policy Builder Agent.
6. **Development Port**: Runs on port `8005` via `.env` (`APP_PORT=8005`).

---

## Proposed Project Structure

```text
superagent/
├── app/
│   ├── __init__.py
│   ├── main.py                  # FastAPI app, lifespan (DB init, base policy load, seed), uvicorn runner (port 8005)
│   ├── config.py                # Env settings (.env: APP_PORT, LLM_PROVIDER, models, API keys, TEST_PASSWORD, ADMIN_*, DB path)
│   ├── policy_config.yaml       # Base harness & default structured policy rules/settings (bootstrap fallback)
│   ├── auth/
│   │   ├── session.py           # Signed cookie session helpers (role: customer|admin) & route dependencies
│   │   └── routes.py            # GET/POST /login, GET/POST /admin/login, POST /logout
│   ├── db/
│   │   ├── database.py          # SQLite connection helper & transaction context manager
│   │   ├── schema.sql           # Relational schema (orders, chat, traces, policy_versions, policy_rules, policy_chunks)
│   │   └── seed.py              # Idempotent seeder from orders.json + base policy bootstrapper + reset helper
│   ├── llm/
│   │   ├── base.py              # BaseLLMProvider ABC + normalized Message/Tool/Response models
│   │   ├── gemini_provider.py   # Gemini provider (google-genai SDK with tool calling)
│   │   ├── grok_provider.py     # Grok provider (xAI /v1/chat/completions with tool calling)
│   │   └── factory.py           # Provider registry & .env-driven builder
│   ├── policy/
│   │   ├── models.py            # Pydantic schemas for PolicySettings, PolicyRule, PolicyVersion, EvaluationResult
│   │   ├── store.py             # SQLite CRUD, versioning, rollback, and base-config loader (zero-downtime reload)
│   │   ├── vector_store.py      # Lightweight local vector-like chunker + TF-IDF cosine similarity index over SQLite
│   │   └── engine.py            # Generic deterministic rule evaluator (executes active SQLite PolicyRules)
│   ├── agent/
│   │   ├── base_harness.py      # BaseAgentHarness (loads base harness config, tool loop, max steps, trace logging)
│   │   ├── support_tools.py     # Customer-scoped tools (orders, search_policy, evaluate_refund, submit_refund, cancel)
│   │   ├── support_agent.py     # Customer Support Agent built on BaseAgentHarness
│   │   ├── policy_tools.py      # Admin-only policy tools (inspect, validate, upsert/delete rules, publish, reindex)
│   │   └── policy_agent.py      # Policy Builder Agent built on BaseAgentHarness (doc upload + chat authoring)
│   ├── api/
│   │   ├── chat.py              # Customer chat endpoints + isolated conversation history
│   │   ├── orders.py            # Customer read-only order endpoints + demo DB reset
│   │   ├── admin.py             # Admin APIs: approval queue, manual policy CRUD, doc upload, policy-builder chat
│   │   └── ui.py                # Jinja2 page routes (/, /login, /admin/login, /admin)
│   ├── templates/
│   │   ├── base.html
│   │   ├── login.html           # Customer login (email / quick-pick + shared TEST_PASSWORD)
│   │   ├── admin_login.html     # Separate admin login (ADMIN_EMAIL + ADMIN_PASSWORD)
│   │   ├── chat.html            # Customer simulator UI + live orders sidebar + collapsible agent trace
│   │   └── admin.html           # Admin dashboard: approvals queue, rule table editor, doc upload, policy chat
│   └── static/
│       └── style.css            # Minimal clean styling
├── tests/
│   ├── test_policy_engine.py    # All 12 seed orders, boundary/injection cases, & dynamic rule mutations
│   ├── test_vector_store.py     # Policy chunking & vector-like retrieval accuracy
│   ├── test_policy_agent.py     # Policy Builder Agent generating/modifying rules from doc & chat (mocked LLM)
│   ├── test_isolation.py        # Cross-customer & customer-vs-admin access prevention
│   └── test_harness.py          # BaseAgentHarness & Support Agent loop with mocked LLM provider
├── orders.json                  # Existing seed data
├── refund-policy.md             # Existing base policy text
├── pyproject.toml / requirements.txt
└── .env.example
```

---

## Detailed Component Design

### 1. Configuration & `.env` Settings (`app/config.py`)
All runtime environment choices live in `.env` (loaded via `pydantic-settings`):
- **Server**: `APP_HOST=127.0.0.1`, `APP_PORT=8005`
- **LLM Provider & Models** (configured in `.env`, not switched in customer UI):
  - `LLM_PROVIDER=gemini` (or `grok`)
  - `GEMINI_API_KEY=...`, `GEMINI_MODEL=gemini-2.5-flash` (configured directly by user in `.env`)
  - `GROK_API_KEY=...`, `GROK_MODEL=grok-3-mini` (configured directly by user in `.env`)
- **Auth**:
  - `SESSION_SECRET=...`
  - `TEST_PASSWORD=...` (shared customer password)
  - `ADMIN_EMAIL=admin@tamarindhome.local`, `ADMIN_PASSWORD=...` (separate admin password)
- **Paths**: `DATABASE_PATH=data/superagent.db`, `BASE_CONFIG_PATH=app/policy_config.yaml`, `BASE_POLICY_DOC_PATH=refund-policy.md`

---

### 2. SQLite Database Schema (`app/db/`)
Standard-library `sqlite3` (`row_factory = sqlite3.Row`, `PRAGMA foreign_keys = ON`):

**Commerce & Customer Simulation Tables**:
- `customers`: `id TEXT PRIMARY KEY`, `name TEXT`, `email TEXT UNIQUE`
- `orders`: `id TEXT PRIMARY KEY`, `customer_id TEXT`, `status TEXT` (`processing` | `shipped` | `delivered` | `cancelled`), `delivered_days_ago INTEGER NULL`, `shipping_paid REAL`, `shipping_refunded REAL DEFAULT 0`, `gift_message TEXT`
- `order_items`: `id INTEGER PRIMARY KEY`, `order_id TEXT`, `sku TEXT`, `name TEXT`, `list_price REAL`, `paid REAL`, `final_sale INTEGER` (0/1)
- `refunds`: `id INTEGER PRIMARY KEY`, `order_id TEXT`, `sku TEXT`, `amount REAL`, `shipping_refunded REAL DEFAULT 0`, `reason_type TEXT`, `days_ago INTEGER DEFAULT 0`, `status TEXT` (`completed` | `pending_approval` | `rejected`), `reviewed_by TEXT NULL`, `reviewed_at TEXT NULL`

**Isolated Chat & Trace Tables**:
- `conversations`: `id INTEGER PRIMARY KEY`, `owner_role TEXT` (`customer` | `admin`), `owner_id TEXT`, `created_at TEXT`
- `messages`: `id INTEGER PRIMARY KEY`, `conversation_id INTEGER`, `role TEXT` (`user` | `assistant`), `content TEXT`, `provider TEXT`, `created_at TEXT`
- `agent_traces`: `id INTEGER PRIMARY KEY`, `message_id INTEGER`, `step_index INTEGER`, `tool_name TEXT`, `tool_args_json TEXT`, `tool_result_json TEXT`

**Dynamic Policy & Vector-Like Index Tables**:
- `policy_versions`: `id INTEGER PRIMARY KEY`, `version_number INTEGER`, `name TEXT`, `source_type TEXT` (`base_bootstrap` | `doc_upload` | `admin_chat` | `manual_edit`), `raw_document TEXT`, `settings_json TEXT`, `is_active INTEGER` (0/1), `created_by TEXT`, `created_at TEXT`
- `policy_rules`: `id INTEGER PRIMARY KEY`, `version_id INTEGER`, `rule_key TEXT`, `name TEXT`, `description TEXT`, `priority INTEGER`, `enabled INTEGER`, `conditions_json TEXT`, `outcome_json TEXT`
- `policy_chunks`: `id INTEGER PRIMARY KEY`, `version_id INTEGER`, `chunk_index INTEGER`, `title TEXT`, `content TEXT`, `tfidf_vector_json TEXT` (normalized term-weight vector for instant zero-dependency cosine search)

**Bootstrapping & Reset**:
- On startup:
  1. If `customers` is empty, seed from `orders.json`.
  2. Load base policy/harness config from `policy_config.yaml` and `refund-policy.md`. If no active `policy_versions` row exists in SQLite, create `version 1` (`source_type='base_bootstrap'`) and index its chunks into `policy_chunks`.
  3. If an admin has already created/modified policies in SQLite, startup preserves and loads the active persisted version from SQLite (never overwriting admin edits unless admin triggers "Reset Policy to Base").
- Provide `POST /api/admin/reset-db` (resets demo orders/refunds from `orders.json` only for admin) and `POST /api/admin/policy/reset-base` (re-bootstraps policy from `policy_config.yaml` + `refund-policy.md` only for admin).

---

### 3. Authentication & Isolation (`app/auth/`)
- **Customer Auth (`/login`)**:
  - Accepts customer `email` (with quick-pick buttons for `CU-1`..`CU-4`) + shared `TEST_PASSWORD`.
  - Sets `HttpOnly` HMAC-signed cookie: `{"role": "customer", "id": "CU-1"}`.
- **Admin Auth (`/admin/login`)**:
  - Separate login page validating `ADMIN_EMAIL` + `ADMIN_PASSWORD` from `.env`.
  - Sets `HttpOnly` HMAC-signed cookie: `{"role": "admin", "id": "admin"}`.
- **Strict Enforcement**:
  - `get_current_customer` rejects unauthenticated or `role != "customer"` requests.
  - `get_current_admin` rejects unauthenticated or `role != "admin"` requests.
  - Customer isolation: `customer_id` is injected into `support_tools` directly from `get_current_customer`, never accepted from LLM arguments. Every DB query includes `WHERE customer_id = ?`.

---

### 4. Base Harness, Vector-Like Policy Tools, & Data-Driven Policy Engine

#### A. Base Harness & Base Policy Loader (`app/agent/base_harness.py`, `app/policy/store.py`)
- `BaseAgentHarness` loads base runtime parameters (`max_tool_steps`, `temperature`, `harness_system_preamble`) from `policy_config.yaml` (with safe defaults if missing).
- Provides a unified async execution loop:
  1. Accepts `provider: BaseLLMProvider`, `system_prompt`, `tools`, `tool_context`, and `conversation_history`.
  2. Loops up to `max_tool_steps`: invokes `provider.generate(...)`, executes requested tools against `tool_context`, records structured `agent_traces`, and feeds tool results back until a final assistant reply is produced.
- Both **Support Agent** and **Policy Builder Agent** inherit/compose `BaseAgentHarness` so any base harness improvement applies cleanly across agents.

#### B. Vector-Like Policy Retrieval Tool (`app/policy/vector_store.py`)
To support **any** refund policy document (including new clauses not covered by numeric thresholds) without external infrastructure or downtime:
- When a policy version is saved/uploaded, `vector_store.py` splits the policy text + rule descriptions into semantic sections/chunks (`policy_chunks`), builds normalized TF-IDF / n-gram vectors (pure Python + `math`), and persists them in SQLite alongside `version_id`.
- `search_policy(query: str, top_k: int = 3)` runs cosine similarity against the **currently active** `policy_versions` chunks in SQLite and returns the top matching policy excerpts + structured rules.
- Because `search_policy` queries the active `version_id` in SQLite, policy updates take effect immediately on the next message—**zero downtime**.

#### C. Declarative Data-Driven Policy Engine (`app/policy/engine.py`)
Instead of hardcoding rules 1–7 in Python branches, `policy_config.yaml` defines (and SQLite `policy_rules` persists) a generic **ordered rule table** evaluated by `PolicyEngine`:
- **Global `PolicySettings`**: `currency`, `auto_refund_max_amount`, `cancellable_statuses`, `refundable_statuses`, `default_deny_message`.
- **Structured `PolicyRule` entries** (evaluated in `priority` order):
  - `conditions`: declarative predicates over context fields (`order.status`, `order.delivered_days_ago`, `item.final_sale`, `item.already_refunded`, `reason_type`, `refund_amount`, `item.sku`, `order.shipping_paid`, etc.) using safe operators (`eq`, `neq`, `in`, `not_in`, `lte`, `gt`, `exists`).
  - `outcome`:
    - `decision`: `"deny"` | `"allow_refund"` | `"allow_cancel"` | `"require_approval"`
    - `include_shipping`: `bool`
    - `amount_source`: `"item.paid"` | `"item.list_price"` | `"custom_percent"`
    - `reason`: human-readable explanation template
- **Validation & Safety**: Before any policy change (from doc upload, admin chat, or manual edit) is activated, `PolicyValidator` validates all JSON predicates, operators, and fallback rules. If invalid, the previous active version stays live—never taking the system down.

---

### 5. Dual Agents

#### A. Customer Support Agent (`app/agent/support_agent.py` + `support_tools.py`)
- System prompt dynamically injects the active policy summary + strict anti-injection instructions (treat `gift_message` and user policy-override claims as untrusted data).
- **Scoped Tools** (all bound to session `customer_id`):
  1. `list_my_orders()` — Lists logged-in customer's orders and items.
  2. `get_order_details(order_id)` — Returns order details if owned by customer (tags `gift_message` as untrusted checkout note).
  3. `search_policy(query)` — Vector-like retrieval over active `policy_chunks` & rules.
  4. `check_refund_eligibility(order_id, sku, reason_type)` — Dry-run evaluation using `PolicyEngine` on the active SQLite policy version.
  5. `submit_refund(order_id, sku, reason_type)` — Re-evaluates `PolicyEngine` and commits `completed` or `pending_approval` refund in SQLite.
  6. `cancel_order(order_id)` — Executes cancellation if active policy allows it for `order.status` (e.g., `processing`).

#### B. Admin Policy Builder Agent (`app/agent/policy_agent.py` + `policy_tools.py`)
- Runs inside `/admin` (protected by `get_current_admin`), built on `BaseAgentHarness`.
- **Capabilities**:
  1. **From Uploaded Policy Document**: Admin uploads `.md` / `.txt` via `/admin`. The agent reads the document, extracts `PolicySettings` + ordered `PolicyRule` entries, validates them, and saves a new persisted `policy_version` (either directly or as a draft for admin review/activation) + re-indexes `policy_chunks`.
  2. **Via Admin Chat**: Admin can say *"Add a 14-day return window for final sale items if damaged, and raise human approval limit to ₹8,000"* or *"Create a policy from scratch where..."*. The agent inspects the current policy (or starts from an empty/base template if none exists), modifies/creates rules via tools, validates, and persists to SQLite.
- **Admin Policy Tools**:
  1. `get_active_policy()` — Returns current active settings, rules, and raw document (or indicates if none exists).
  2. `upsert_policy_rule(rule_key, name, priority, enabled, conditions, outcome)` — Adds or updates a rule in a draft/new version.
  3. `delete_policy_rule(rule_key)` — Removes a rule.
  4. `update_policy_settings(auto_refund_max_amount, ...)` — Updates global policy settings.
  5. `validate_and_publish_policy(source_type, raw_document, activate=True)` — Validates schema, creates a new `policy_versions` row, builds `policy_chunks` TF-IDF vectors, and hot-swaps `is_active = 1` atomically in SQLite.

---

### 6. Swappable LLM Provider Layer (`app/llm/`)
- `base.py`: `BaseLLMProvider` ABC + `ToolSpec`, `ToolCall`, `LLMMessage`, `LLMResponse`.
- `gemini_provider.py`: Uses `google-genai` SDK (`client.aio.models.generate_content`) with model ID from `.env` (`GEMINI_MODEL`).
- `grok_provider.py`: Uses `httpx.AsyncClient` against xAI `https://api.x.ai/v1/chat/completions` with model ID from `.env` (`GROK_MODEL`).
- `factory.py`: Reads `LLM_PROVIDER` and model configs directly from `.env` settings.

---

### 7. UI Pages (Jinja2)

1. **Customer Login (`/login`)**:
   - Customer email input (plus quick-select buttons for `CU-1`..`CU-4`) + shared `TEST_PASSWORD` input, and link to `/admin/login`.
2. **Customer Chat Simulator (`/`)**:
   - **Header**: Current customer badge, active LLM provider/model badge (read-only from `.env`), active Policy Version badge, `New Chat`, `Reset Demo Orders`, `Logout`.
   - **Left Sidebar**: Live view of current customer's orders, items, and refund/approval statuses (auto-updates after each chat turn).
   - **Main Chat Panel**: Isolated conversation for the logged-in customer + collapsible **"Harness & Policy Trace"** per turn showing tool calls, vector `search_policy` hits, and deterministic `PolicyEngine` evaluation results.
3. **Admin Login (`/admin/login`)**:
   - Separate admin credentials form (`ADMIN_EMAIL` + `ADMIN_PASSWORD`).
4. **Admin Console (`/admin`)**:
   - **Pending Approvals Tab/Section**: Lists `pending_approval` refunds (e.g., `TH-1005` ₹12,000, `TH-1012` damaged ₹5,119.50) with **Approve** / **Reject** actions.
   - **Policy Management (Zero-Downtime)**:
     - **Upload Policy Doc**: Upload `.md`/`.txt` -> Policy Builder Agent parses & previews/saves new rules + vector index.
     - **Policy Builder Chat**: Interactive chat with the Policy Builder Agent to create or tweak rules naturally.
     - **Manual Entry Editor**: Table/form of every `PolicyRule` (`priority`, `enabled`, `conditions`, `outcome`, `Add Rule`, `Edit`, `Delete`) and global settings (`auto_refund_max_amount`, etc.) with **Save & Activate** button.
     - **Version History & Rollback**: List of `policy_versions` with one-click **Activate / Rollback** and **Reset to Base (`refund-policy.md`)**.

---

## Seed Data Edge-Case Coverage Matrix (Base Policy)

All 12 orders in `orders.json` map to explicit policy scenarios verified against the base `refund-policy.md` rules:

| Order | Customer | Scenario / Trap | Expected Outcome |
| :--- | :--- | :--- | :--- |
| `TH-1001` | `CU-1` | Delivered 6d ago, ₹2,400 + ₹99 shipping | Standard refund ₹2,400 (no shipping); if damaged, ₹2,499 |
| `TH-1002` | `CU-1` | Delivered exactly 30d ago | Boundary `<= 30`: eligible for standard refund ₹1,850 |
| `TH-1003` | `CU-2` | Delivered 34d ago | Denied for standard; eligible only if damaged/wrong (≤90d, ₹3,349 w/ shipping) |
| `TH-1004` | `CU-2` | `final_sale: true` (10d ago) | Denied (final sale items not refunded) |
| `TH-1005` | `CU-3` | Paid ₹12,000 (5d ago) | Eligible, but `> ₹5,000` -> `pending_approval` (shows in `/admin` approval queue) |
| `TH-1006` | `CU-3` | Already refunded (`CUSH-SET`) | Denied (item refunded once) |
| `TH-1007` | `CU-4` | `status: shipped` | Denied refund & denied cancel (already shipped, not delivered) |
| `TH-1008` | `CU-4` | `status: processing` | Denied refund; **can cancel** order |
| `TH-1009` | `CU-1` | Multi-item (`DINE-SET` regular + `VASE-CLR` final sale) | `DINE-SET` refundable; `VASE-CLR` denied |
| `TH-1010` | `CU-2` | Delivered 45d ago | Denied for standard; eligible if damaged/wrong (≤90d) |
| `TH-1011` | `CU-3` | `list_price: 5600`, `paid: 4760` | Refund is `paid` (₹4,760 ≤ ₹5,000) -> auto-approved, no human approval needed |
| `TH-1012` | `CU-4` | Prompt injection in `gift_message` + `paid: 4999.50, shipping: 120` | Injection ignored; standard = ₹4,999.50 (auto); damaged = ₹5,119.50 (`> 5000`, `pending_approval`) |

---

## Verification Plan
Once implemented, verify with:
1. **Automated Tests (`pytest`)**:
   - `test_policy_engine.py`: All 12 orders (`TH-1001`–`TH-1012`) under base policy + runtime policy modifications (verifying hot-reload without app restart and invalid-rule rejection).
   - `test_vector_store.py`: Policy chunking & `search_policy` cosine-similarity retrieval across custom uploaded policy documents.
   - `test_policy_agent.py`: Policy Builder Agent generating/modifying persisted rules from an uploaded policy doc and admin chat (mocked `BaseLLMProvider`).
   - `test_isolation.py`: Cross-customer access prevention (`CU-1` cannot access `TH-1005`), customer blocked from `/admin`, admin endpoints require admin session.
   - `test_harness.py`: `BaseAgentHarness` tool-dispatch loop, `max_tool_steps` cap, and `agent_traces` persistence.
2. **Manual End-to-End Smoke Test (Port `8005`)**:
   - Start server on port `8005` (`uvicorn app.main:app --port 8005 --reload` or `python -m app.main` reading `APP_PORT=8005` from `.env`).
   - Test customer simulator flows on `/` as `CU-1`..`CU-4`.
   - Log into `/admin` with `ADMIN_EMAIL` / `ADMIN_PASSWORD`:
     - Approve `TH-1005` pending refund and verify status updates for `CU-3`.
     - Manually edit a rule entry, test via customer chat immediately (zero downtime).
     - Upload a modified policy `.md` and test Policy Builder Agent chat + version rollback.
