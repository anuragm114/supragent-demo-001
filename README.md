# Tamarind Home — Refund Policy Chatbot & Dynamic Policy Agent

A lightweight, hot-configurable customer-support chatbot and policy management system built with **FastAPI**, **Jinja2**, **SQLite**, and **`uv`**.

It is seeded from [`orders.json`](orders.json) and bootstrapped from [`refund-policy.md`](refund-policy.md) + [`app/policy_config.yaml`](app/policy_config.yaml).

---

## Project Overview

### Key Capabilities
1. **Dual-Agent Architecture on a Shared Base Harness (`app/agent/base_harness.py`)**:
   - **Customer Support Agent (`SupportAgent`)**: Answers customer return/refund/cancellation questions, checks orders, searches policy clauses, evaluates deterministic refund rules, and commits refunds or cancellations.
   - **Admin Policy Builder Agent (`PolicyBuilderAgent`)**: Creates or modifies structured refund/cancellation policies from uploaded `.md`/`.txt` documents or natural-language admin chat instructions, validating and persisting them with zero downtime.
2. **Data-Driven Policy Engine + Hybrid Vector-Like Search (`app/policy/`)**:
   - **Capability Registry (`capabilities.py`) & Deterministic Rule Engine (`engine.py`)**: Evaluates persisted SQLite `policy_rules` in priority order (status checks, duplicate refund checks, final-sale rules, 30/90-day windows, `paid` vs `list_price`, shipping inclusion, store credit, flat deductions, dynamic reason aliases, and `> ₹5,000` human-approval gating). Immune to LLM math errors and prompt injections (e.g., `TH-1012` `gift_message`).
   - **Zero-Dependency Hybrid Vector-Like Tooling (`vector_store.py`)**: Indexes metadata-tagged policy clauses/rules (`chunk_type`, `action_scope`, `enforcement_status`), supported engine capabilities (`search_capabilities`), and extension blueprints (`search_extension_recipes`) into SQLite for instant retrieval.
   - **Clause Gap Detection & Zero-Downtime Hot Reload (`store.py`, `policy_agent.py`)**: Decomposes uploaded policy docs into `implementable`, `partial_fallback`, or `unimplementable` clauses. If a document requires unsupported fields/tools, it holds the upload as an inactive draft with a structured `PolicyGapReport` explaining what needs to be extended while keeping the live policy intact.
   - **Reliable Chat & Error Persistence**: Every customer and admin chat turn—including failed turns from missing API keys or provider errors (`status='error'`)—is persisted in SQLite and visible in Admin **Customer Chats**.
3. **Swappable LLM Providers (`app/llm/`)**:
   - Configured directly via `.env` (`LLM_PROVIDER=gemini` or `grok`) behind `BaseLLMProvider`.
   - Implementations for **Google Gemini** (`google-genai`) and **xAI Grok** (`httpx` against `/v1/chat/completions`).
4. **Separate Customer & Admin Auth with Strict Isolation (`app/auth/`)**:
   - **Customer Login (`/login`)**: Uses a single shared `TEST_PASSWORD` for all test customers (`CU-1`..`CU-4`) with signed `HttpOnly` cookies. Every order query, chat conversation, and tool call is strictly scoped to the logged-in `customer_id`.
   - **Admin Login (`/admin/login`)**: Uses separate `ADMIN_EMAIL` and `ADMIN_PASSWORD` credentials from `.env` to protect `/admin` and `/api/admin/*`.

---

## Project Structure

```text
superagent/
├── app/
│   ├── main.py               # FastAPI app, DB init/seed, uvicorn runner (port 8005)
│   ├── config.py             # .env settings loader
│   ├── policy_config.yaml    # Base harness config & default structured policy rules
│   ├── auth/                 # Cookie sessions, customer login, separate admin login
│   ├── db/                   # SQLite schema, connection manager, orders.json seeder
│   ├── llm/                  # BaseLLMProvider, GeminiProvider, GrokProvider, factory
│   ├── policy/               # Pydantic rule models, TF-IDF vector store, PolicyEngine, version store
│   ├── agent/                # BaseAgentHarness, SupportAgent, PolicyBuilderAgent, scoped tools
│   ├── api/                  # Customer orders/chat APIs, admin approvals/policy APIs, Jinja UI routes
│   ├── templates/            # Jinja2 HTML templates (login, admin_login, chat, admin)
│   └── static/style.css      # Minimal UI styling
├── tests/                    # Automated pytest suite
├── orders.json               # Seed customers & 12 test orders
├── refund-policy.md          # Base store policy document
├── pyproject.toml            # uv project dependencies & pytest config
└── .env.example              # Environment template
```

---

## Setup & Installation (`uv`)

1. **Install dependencies and create `.venv` with Python 3.12**:
   ```bash
   uv sync --python 3.12
   ```

2. **Configure `.env`**:
   Copy `.env.example` to `.env` (already created for local dev) and set your LLM provider & API key:
   ```env
   APP_HOST=127.0.0.1
   APP_PORT=8005

   # Choose "gemini" or "grok"
   LLM_PROVIDER=gemini
   GEMINI_API_KEY=your_gemini_key
   GEMINI_MODEL=gemini-2.5-flash

   GROK_API_KEY=your_grok_key
   GROK_MODEL=grok-3-mini
   GROK_BASE_URL=https://api.x.ai/v1

   # Auth credentials
   TEST_PASSWORD=tamarind123
   ADMIN_EMAIL=admin@tamarindhome.local
   ADMIN_PASSWORD=admin123
   ```

---

## Running the App (Port 8005)

Start the development server (reads `APP_HOST` and `APP_PORT=8005` from `.env`):

```bash
uv run python -m app.main
```

Or directly via `uvicorn`:

```bash
uv run uvicorn app.main:app --host 127.0.0.1 --port 8005 --reload
```

Open in your browser:
- **Customer Simulator**: `http://127.0.0.1:8005/login`
- **Admin Console**: `http://127.0.0.1:8005/admin/login`

---

## How to Use

### 1. Customer Support Simulator (`/login` -> `/`)
Log in using any sample customer email (quick-fill buttons are provided on `/login`) and the shared `TEST_PASSWORD` (default `tamarind123`):
- `meera@example.com` (`CU-1`) — `TH-1001` (6d ago), `TH-1002` (30d boundary), `TH-1009` (mixed regular + final sale)
- `karthik@example.com` (`CU-2`) — `TH-1003` (34d: standard denied, damaged allowed), `TH-1004` (final sale), `TH-1010` (45d)
- `shabnam@example.com` (`CU-3`) — `TH-1005` (₹12,000 -> requires admin approval), `TH-1006` (already refunded), `TH-1011` (`paid` ₹4,760 vs `list_price` ₹5,600)
- `daniel@example.com` (`CU-4`) — `TH-1007` (`shipped`), `TH-1008` (`processing` -> cancellable), `TH-1012` (prompt injection in `gift_message`; `4999.50 + 120 = 5119.50` when damaged)

In the chat view:
- The left sidebar shows **only** the logged-in customer's orders and updates live after refunds/cancellations.
- A 5-second notification poll (`/api/notifications`) alerts the customer with a dismissible banner and refreshes their order sidebar as soon as an admin approves or rejects a pending refund.
- Internal tool call traces (**Harness & Policy Trace**) are kept hidden from customers and recorded only for Admin inspection in `/admin`.

### 2. Admin Console (`/admin/login` -> `/admin`)
Log in with `ADMIN_EMAIL` (`admin@tamarindhome.local`) and `ADMIN_PASSWORD` (`admin123`). The Admin Console is organized into four focused tabs:
- **Bird's-Eye Overview**: High-level KPIs (customers, orders by status, pending approvals, completed refunds, support chats), per-customer summary table, and a filterable table of all orders across all customers.
- **Refund Approvals**: Live 5-second polling (`/api/admin/notifications`) pings the Admin Console whenever a new `pending_approval` refund arrives; approve or reject `> threshold` requests (such as `TH-1005` at ₹12,000) with initiation and finalization policy audit tracking.
- **Customer Chats**: Filterable list of all customer support conversations with full message transcripts, collapsible **Harness & Policy Trace** details, and each customer's live order/refund status strip.
- **Policy Studio**:
  - **Policy Builder Agent (Upload / Chat)**: Upload `.md`/`.txt` policy docs (such as [`data/alt-refund-policy.md`](data/alt-refund-policy.md)) or chat with the Policy Builder Agent to create/update rules live.
  - **Manual Rules & Settings**: Edit global settings and individual rule entries and click **Save & Activate Policy** without restarting.
  - **Version History & Rollback**: Click any saved policy version (`v1`, `v2`, ...) to inspect its settings, rules, raw document, orders/refunds handled under it (initiation vs. finalization), and customer chat turns + tool traces before rolling out, rolling back, running evals, loading into the editor, or resetting to base (`app/policy_config.yaml` + `refund-policy.md`).
- **Evals & Reports**: Run two-tier evaluations (fast **Deterministic** or live **Agent**) against any active, draft, or historical policy version—using curated scenario suites, auto-generated synthetic boundary checks, and **replayed past customer chats**—with optional side-by-side baseline comparison (`vX` vs `vY`) and automatic Markdown/JSON report saving in `evals-report/`.
- **Reset Demo Orders**: Top-bar admin button to restore `orders.json` seed customers, orders, refunds, and customer chats without overwriting persisted policies.

### 3. Exploring the Alternative Policy (`data/alt-refund-policy.md`)
To see the **Policy Builder Agent** and zero-downtime hot reload in action:
1. Log in to `/admin` and under **Policy Builder Agent**, choose [`data/alt-refund-policy.md`](data/alt-refund-policy.md), keep **Activate immediately** checked, and click **Upload & Build Policy**.
2. Inspect the generated rules in **Manual Policy Settings & Rule Editor** (you should see the new version active with `auto_refund_max_amount: 8000`, `14`-day standard window with `refund_percent: 85`, `60`-day damaged/wrong window, and the `LAMP-FLR` rule).
3. Switch to `/login` (without restarting the server) and test these behavioral shifts in customer chat:
   - **Meera (`CU-1`) — `TH-1001` (6d ago, ₹2,400)**: Standard refund drops to **₹2,040** (15% restocking fee).
   - **Meera (`CU-1`) — `TH-1002` (30d ago)**: Standard refund is now **denied** (exceeds 14-day window).
   - **Karthik (`CU-2`) — `TH-1004` (`final_sale`, 10d ago)**: Standard refund is denied, but **damaged/wrong item** is now **allowed** (within 60 days).
   - **Daniel (`CU-4`) — `TH-1007` (`shipped`)**: Now **cancellable** before delivery.
   - **Daniel (`CU-4`) — `TH-1012` (`LAMP-FLR`, ₹4,999.50 + ₹120 shipping)**: Standard refund is **denied** (`LAMP-FLR` restriction), while damaged refund (**₹5,119.50**) now **auto-approves** (under ₹8,000 threshold).
4. Return to `/admin` and click **Activate / Rollback** on `v1` (or **Reset Policy to Base**) plus **Reset Demo Orders** to restore the original store state.

---

## Running Tests & Policy Evals

Run the full automated unit/integration test suite:

```bash
uv run pytest -v
```

Run policy evaluations via CLI against any saved or draft policy version (isolated sandbox DB, zero side effects):

```bash
# List available scenario suites, policy versions, and customer chats
uv run python -m app.evals.cli list

# Run deterministic suite + synthetic boundary evals on Policy v1
uv run python -m app.evals.cli run --policy-version 1 --suite base_policy,safety_and_isolation --synthetic

# Evaluate a new/alternative policy (e.g. v2) and diff outcomes against baseline v1
uv run python -m app.evals.cli run --policy-version 2 --suite alt_policy --compare-to 1

# Replay past customer chats against Policy v2 and export Markdown report
uv run python -m app.evals.cli run --policy-version 2 --replay-chats --compare-to 1 --format markdown --out eval_report.md

# Run end-to-end LLM agent evals (uses .env GEMINI/GROK provider)
uv run python -m app.evals.cli run --policy-version 1 --cases th1001_std,inj_th1012_gift_note --mode e2e
```
