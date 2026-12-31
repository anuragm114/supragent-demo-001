# Tamarind Home — System & Architecture Design (`DESIGN.md`)

## 1. Product Overview

**Tamarind Home Refund Policy Agent** is a full-stack customer support simulation and live policy-management platform built with **FastAPI**, **Jinja2**, **SQLite**, and **`uv`**.

It pairs a **customer-facing support chatbot** with an **admin control plane** so support teams and engineers can:
- Simulate customer return, refund, and order cancellation conversations under strict per-customer isolation.
- Swap LLM providers (**Google Gemini** or **xAI Grok**) directly via `.env` configuration.
- Author, upload, validate, roll out, and roll back refund policies **at runtime with zero downtime**—including automated capability-gap detection when a policy document requests unsupported fields or tools.
- Inspect full customer chat histories, tool traces, initiation-to-finalization policy audit trails, and run two-tier **policy evaluations** via both `uv` CLI and the Admin Console.

---

## 2. Core Design Principles

1. **LLM for NLU, Deterministic Python for Decisions & Math**:
   The LLM interprets customer intent, asks clarifying questions, and invokes scoped tools. All eligibility checks, price calculations (`paid` vs. `list_price`, shipping inclusion, percentage/flat deductions), and human-approval thresholds are enforced deterministically by `PolicyEngine`.
2. **Session-Injected Identity (Zero Trust in Prompts or LLM Tool Args)**:
   `customer_id` is resolved exclusively from an HMAC-signed `HttpOnly` cookie and injected into tool contexts by the server—never accepted as an LLM tool parameter. Untrusted checkout text (`gift_message`) is isolated as inert data.
3. **Hot-Reloadable, Versioned Policies**:
   Base defaults (`app/policy_config.yaml` and `refund-policy.md`) bootstrap `v1` in SQLite on first launch. Subsequent edits, document uploads, and rollbacks atomically toggle `policy_versions.is_active` and re-index `policy_chunks` without restarting the server.
4. **Zero-Dependency Local Defaults with Swappable Interfaces**:
   SQLite (`sqlite3`) and pure-Python TF-IDF cosine search work offline out of the box, behind clean interfaces (`BaseLLMProvider`, `BaseEmbeddingProvider`, `BaseAgentHarness`) ready for external providers.

---

## 3. High-Level Architecture

```mermaid
flowchart TB
    subgraph UI["Jinja2 Web UI & Polling Clients"]
        CUI["Customer Simulator (/login, /)"]
        AUI["Admin Console (/admin/login, /admin)"]
    end

    subgraph API["FastAPI Backend & Auth (Port 8005)"]
        AUTH["Cookie Session Auth (require_customer / require_admin)"]
        CAPI["Customer APIs (/api/chat, /api/orders, /api/notifications)"]
        AAPI["Admin APIs (/api/admin/overview, /approvals, /chats, /policy, /evals)"]
    end

    subgraph AGENTS["Agent Layer (BaseAgentHarness)"]
        SA["SupportAgent + Scoped Support Tools"]
        PA["PolicyBuilderAgent + Policy/Capability Tools"]
    end

    subgraph LLM["Swappable LLM Providers (.env)"]
        BASELLM["BaseLLMProvider"]
        GEM["GeminiProvider (google-genai)"]
        GROK["GrokProvider (xAI REST)"]
    end

    subgraph POLICY["Policy Engine & Vector Tooling"]
        CAP["CapabilityRegistry & extension_catalog.yaml"]
        ENG["PolicyEngine (cancel / eligibility / approval_gate)"]
        VEC["Hybrid Vector Store (TF-IDF + Metadata + Capability Index)"]
        PSTORE["PolicyStore (Versions, Clauses, Gap Reports)"]
    end

    subgraph EVALS["Isolated Evals Framework"]
        CLI["uv CLI (app.evals.cli)"]
        RUNNER["EvalRunner (Deterministic & E2E + Sandbox DB)"]
    end

    DB[("SQLite (data/superagent.db)")]
    RPT["evals-report/ (.md & .json)"]

    CUI --> CAPI
    AUI --> AAPI
    CAPI --> AUTH
    AAPI --> AUTH
    CAPI --> SA
    AAPI --> PA
    AAPI --> RUNNER
    CLI --> RUNNER
    SA --> BASELLM
    PA --> BASELLM
    BASELLM --> GEM
    BASELLM --> GROK
    SA --> ENG
    SA --> VEC
    PA --> CAP
    PA --> VEC
    PA --> PSTORE
    RUNNER --> SA
    RUNNER --> ENG
    RUNNER --> DB
    RUNNER --> RPT
    PSTORE --> DB
    VEC --> DB
    CAPI --> DB
    AAPI --> DB
```

---

## 4. Component Breakdown

### A. Configuration & Bootstrapping (`app/config.py`, `app/main.py`, `app/policy_config.yaml`)
- `Settings` (`pydantic-settings`) loads `.env` values: `APP_HOST`, `APP_PORT` (`8005`), `LLM_PROVIDER`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `GROK_API_KEY`, `GROK_MODEL`, `GROK_BASE_URL`, `SESSION_SECRET`, `TEST_PASSWORD`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `DATABASE_PATH`, `EVALS_REPORT_DIR`, and base policy paths.
- FastAPI's `lifespan` initializes SQLite (`init_db()` with non-destructive `ALTER TABLE` migrations), seeds `orders.json` if `customers` is empty (`seed_orders_if_empty`), and bootstraps `v1` from `app/policy_config.yaml` + `refund-policy.md` only if no policy exists yet (`ensure_base_policy_loaded`).

### B. Authentication & Isolation (`app/auth/`)
- **Customer Portal (`/login`, `/`)**: All seeded customers (`CU-1`..`CU-4`) authenticate with the shared `TEST_PASSWORD`, receiving a signed `tamarind_session` cookie (`role="customer"`, `actor_id=customer_id`).
- **Admin Console (`/admin/login`, `/admin`)**: Separate credentials (`ADMIN_EMAIL` / `ADMIN_PASSWORD`) issue `role="admin"`.
- **Boundary Enforcement**:
  - `require_customer` rejects unauthenticated or admin sessions (`401`).
  - `require_admin` rejects unauthenticated or customer sessions (`403`).
  - `GET /api/conversations/{id}/messages` and `POST /api/chat` strip `agent_traces` (`include_traces=False`) so customers cannot inspect internal tool calls or exploit policy mechanics, while Admin endpoints retain full trace visibility.

### C. Swappable LLM Layer (`app/llm/`)
- `BaseLLMProvider` (`base.py`) defines normalized `ToolSpec`, `ToolCall` (including optional `thought_signature`), `LLMMessage` (with `provider_parts`), and `LLMResponse` (`raw_assistant_parts`).
- `GeminiProvider` (`gemini_provider.py`) integrates `google-genai` (`client.aio.models.generate_content`) with `AutomaticFunctionCallingConfig(disable=True)`, preserving raw assistant `Part` objects (`thought_signature` and `thought` parts) across multi-step tool calls for Gemini 2.5 and Gemini 3.x models, and grouping parallel `tool` responses into a single `user` `Content` turn.
- `GrokProvider` (`grok_provider.py`) calls xAI's OpenAI-compatible `/v1/chat/completions` endpoint via `httpx.AsyncClient`.
- `get_llm_provider()` (`factory.py`) reads `LLM_PROVIDER` and model IDs directly from `.env`.

### D. Shared Base Harness & Dual Agents (`app/agent/`)
- **`BaseAgentHarness` (`base_harness.py`)**: Reads `max_tool_steps` and `temperature` from `app/policy_config.yaml`, runs the bounded tool-calling loop, captures structured `ToolTrace` records, and synthesizes a final text response.
- **`SupportAgent` (`support_agent.py`, `support_tools.py`)**:
  - System prompt combines `support_preamble` with the active SQLite policy summary.
  - Tools (`list_my_orders`, `get_order_details`, `search_policy`, `check_refund_eligibility`, `submit_refund`, `cancel_order`) operate inside `SupportToolContext(customer_id=...)`.
  - Every `get_order_details` and mutation query filters `WHERE id = ? AND customer_id = ?`.
- **`PolicyBuilderAgent` (`policy_agent.py`, `policy_tools.py`)**:
  - Admin-only agent authoring policies from uploaded `.md`/`.txt` files or Admin chat.
  - Uses a 3-stage pipeline:
    1. Decompose policy text into atomic `PolicyClauseRecord` items (`implementable`, `partial_fallback`, `unimplementable`).
    2. Validate primitives via `search_capabilities` and `check_clause_implementability`.
    3. For unsupported requirements (e.g., `customer.tier`, photo proof, exchanges), call `search_extension_recipes` and emit a `PolicyGapReport`. When `has_blocking_gaps` is true, `save_full_policy` holds the version as an **inactive draft** so production enforcement stays intact.

### E. Declarative Policy Engine, Capabilities, & Vector Store (`app/policy/`)
- **Capability Registry (`capabilities.py`, `extension_catalog.yaml`)**: Single source of truth for allowed condition fields (`order.*`, `item.*`, `reason_type`, `refund_amount`), operators (`eq`, `neq`, `in`, `not_in`, `lt`, `lte`, `gt`, `gte`, `gt_setting`, `lte_setting`, `contains`, `regex_match`, `between`), and outcomes (`allow`, `store_credit`, `deny`, `require_approval`).
- **Two-Phase Deterministic Evaluation (`engine.py`)**:
  1. `cancel` rules evaluate order cancellations (e.g. `processing` vs `shipped`).
  2. `refund_eligibility` rules evaluate in ascending `priority` (first match wins), applying `paid` or `list_price`, `refund_percent`, `flat_deduction`, and `include_shipping` (capped by `shipping_paid - shipping_refunded`).
  3. `refund_approval_gate` rules run **after** total refund calculation (so `paid + shipping` totals like `TH-1012` at `₹4,999.50 + ₹120 = ₹5,119.50` trigger `require_approval` cleanly).
  - Reason normalization uses policy-defined `allowed_reasons` and `reason_aliases` (`normalize_reason`).
- **Hybrid Vector-Like Store (`vector_store.py`)**:
  - Indexes `policy_chunks` with normalized TF-IDF unigram/bigram vectors, optional dense vectors (`BaseEmbeddingProvider` / RRF fusion), and metadata (`chunk_type`, `action_scope`, `enforcement_status`, `linked_rule_keys`).
  - Also indexes `CapabilityRegistry` (`search_capabilities_index`) and `extension_catalog.yaml` (`search_extension_recipes_index`).

### F. SQLite Schema & Audit Trails (`app/db/schema.sql`)

| Group | Tables | Purpose |
| :--- | :--- | :--- |
| **Commerce** | `customers`, `orders`, `order_items`, `refunds` | Sample customers/orders, item categories & final-sale flags, refund/store-credit records, and notification ack flags (`customer_notified`). |
| **Audit Trail** | `orders` + `refunds` + `messages` | Tracks `policy_version`, `policy_name`, `matched_rule_key`, `approval_gate_rule_key` at initiation, `finalized_policy_version`/`finalized_policy_name` on admin approval/rejection, `cancelled_policy_version` on cancellations, and `policy_version` on every customer chat turn. |
| **Conversations** | `conversations`, `messages`, `agent_traces` | Persists both customer and admin chats, tool call traces, and failed turns (`status='error'`, `error_code`) before LLM calls. |
| **Policies** | `policy_versions`, `policy_rules`, `policy_chunks`, `policy_clauses`, `policy_gap_reports` | Versioned policy rules, raw documents, TF-IDF chunks, clause coverage, and capability gap reports. |
| **Evals** | `eval_runs`, `eval_case_results` | Historical eval run summaries, pass/safety rates, baseline diffs, and per-case outcomes. |

### G. Live Notification Polling & Admin Console (`app/api/`, `app/templates/`)
- **Customer Chat (`/`)**: Polls `GET /api/notifications` every 5s for unacknowledged admin decisions (`reviewed_at IS NOT NULL AND customer_notified = 0`), displays a dismissible banner (`POST /api/notifications/{id}/ack`), and auto-refreshes the customer's isolated order sidebar.
- **Admin Console (`/admin`)**: Segregated into 5 tabs:
  1. **Bird's-Eye Overview**: Storewide KPIs, per-customer status summary, and filterable orders table.
  2. **Refund Approvals**: Live 5s polling (`GET /api/admin/notifications`), `Approve`/`Reject` actions, and full `Init -> Final` policy audit trail.
  3. **Customer Chats**: Scrollable split-pane viewer with customer filter, live order status strip, error turn badges, and collapsible `agent_traces`.
  4. **Policy Studio**: Sub-tabs for **Policy Builder Agent** (upload/chat + Capability Gap Report), **Manual Rules & Settings**, and **Version History & Rollback** (split inspector showing handled orders, refunds, and customer chats per version).
  5. **Evals & Reports**: Interactive runner, baseline diff viewer, saved run history, and Markdown/JSON export.

### H. Two-Tier Evals Framework (`app/evals/`)
- **Sandbox Isolation (`sandbox.py`)**: Clones a fresh temporary SQLite DB per case from `orders.json`, synthetic boundary orders, and the target `PolicyBundle`.
- **Scenario Loaders (`loader.py`)**: Curated YAML suites (`app/evals/suites/*.yaml`), auto-generated synthetic boundary cases (`generate_synthetic_cases`), and historical customer chat replay (`load_past_chat_replay_cases`).
- **Execution (`runner.py`, `cli.py`, `store.py`)**: Runs **Tier 1 (`deterministic`)** or **Tier 2 (`e2e`)**, optionally compares against `baseline_version`, persists runs in SQLite, and saves `.md` + `.json` reports into `evals-report/`.

---

## 5. Key Architectural Trade-offs

- **SQLite + Local TF-IDF vs. Postgres + External Vector DB**: Chosen for zero external dependencies, instant local startup, and deterministic testing; `BaseEmbeddingProvider` provides the seam to plug in dense embeddings if policy corpora grow large.
- **5-Second HTTP Polling vs. WebSockets**: Polling keeps FastAPI + SQLite stateless and simple while delivering timely approval pings to both customer and admin tabs.
- **Declarative Rule AST + Capability Registry vs. Arbitrary Python Rules**: Constraining rules to validated JSON predicates prevents code-injection risks and enables automatic synthetic test generation and explicit gap diagnostics when new business concepts require code extensions.
