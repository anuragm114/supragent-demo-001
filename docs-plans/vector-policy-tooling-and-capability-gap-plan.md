# Enhancement Plan: Extensible Vector-Basis Policy Tooling & Policy Agent Capability Gap Detection

## Purpose & Motivation
The current implementation supports deterministic evaluation of structured refund/cancellation rules (`app/policy/engine.py`) and zero-dependency TF-IDF clause lookup (`app/policy/vector_store.py`), alongside an Admin **Policy Builder Agent** (`app/agent/policy_agent.py`) that compiles uploaded documents or admin chat instructions into persisted `PolicyBundle` versions.

However, as refund policies evolve in complexity (e.g., category-specific windows, store credit vs. cash refunds, customer loyalty tiers, return-frequency caps, photo-evidence gates, or flat restocking fees), two limitations emerge:
1. **Vector-Basis Tooling Limits**: Current `policy_chunks` retrieval uses pure lexical TF-IDF without dense/semantic embeddings, metadata filtering, or linkage to executable engine capabilities.
2. **Silent Over-Simplification / Missing Gap Feedback**: When an admin uploads a policy containing rules that exceed the engine's current fields, operators, outcomes, or tools, the Policy Builder Agent has no formal mechanism to detect what is **implementable** vs. **unimplementable**, explain *why* to the admin, and specify *exact code/tool extensions* required.

This plan defines how to evolve the vector-basis tooling and Policy Builder Agent so new policies are cleanly compiled when supported, safely handled when partially supported, and transparently diagnosed with actionable extension blueprints when unsupported.

---

## 1. Current Baseline vs. Target Capabilities

### Current Engine Primitives (`app/policy/models.py` & `app/policy/engine.py`)
- **Fields (`ALLOWED_FIELDS`)**: `order.id`, `order.status`, `order.delivered_days_ago`, `order.shipping_paid`, `order.shipping_refunded`, `item.sku`, `item.name`, `item.list_price`, `item.paid`, `item.final_sale`, `item.already_refunded`, `reason_type`, `refund_amount`.
- **Operators (`ALLOWED_OPERATORS`)**: `eq`, `neq`, `in`, `not_in`, `lt`, `lte`, `gt`, `gte`, `gt_setting`, `lte_setting`, `contains`.
- **Reason Taxonomy**: Hardcoded normalization to `"standard" | "damaged" | "wrong_item"`.
- **Outcomes (`RuleOutcome`)**: `allow` (cash/original-method refund), `deny`, `require_approval`, `include_shipping`, `amount_source` (`paid` | `list_price`), `refund_percent`.
- **Vector Store (`app/policy/vector_store.py`)**: Unigram/bigram TF-IDF over `policy_chunks` with no scope/enforcement metadata or capability search.

### Target Enhancements
0. **Priority 0 — Reliable Chat & Failed-Turn Persistence**: Guarantee every user prompt and every failed assistant turn (missing API keys, provider HTTP/network errors) is persisted in SQLite and visible in both Customer Chat and Admin Customer Chats.
1. **Machine-Readable Capability Registry** as the single source of truth for both the Policy Engine and Policy Builder Agent.
2. **Hybrid Vector-Basis Tooling** (sparse TF-IDF/BM25 + swappable dense embeddings + metadata filtering + capability search).
3. **3-Stage Policy Authoring Pipeline** (Clause Decomposition -> Capability Matching & Gap Detection -> Safe Activation / Extension Blueprint).

---

## 2. Priority 0: Reliable Chat & Failed-Turn Persistence (Audit + Fix Plan)

### Observed Gaps in Current Code
1. In `app/api/chat.py` (`send_chat_message`) and `app/api/admin.py` (`admin_policy_chat`), `get_llm_provider()` is called **before** `_get_or_create_customer_conversation` and `INSERT INTO messages`. When `GEMINI_API_KEY` or `GROK_API_KEY` is missing (`LLMConfigurationError`), HTTP `400` is returned immediately and **no conversation or user message is persisted in SQLite**.
2. When `agent.reply()` or `agent.chat()` fails mid-turn (e.g., provider 4xx/5xx or timeout), the user message is saved, **but** no assistant error record is persisted, so reloads and the Admin **Customer Chats** viewer lose the failure context.

### Planned Fix
1. **Schema Extension (`app/db/schema.sql`)**:
   - Add `status TEXT NOT NULL DEFAULT 'ok'` (`'ok' | 'error'`) and `error_code TEXT NOT NULL DEFAULT ''` (`'' | 'missing_api_key' | 'provider_error'`) to `messages` (with safe migration check on startup for existing DBs).
2. **Persist-First Execution Order (`app/api/chat.py` & `app/api/admin.py`)**:
   - **Step 1**: Always resolve/create `conversation_id` and insert the `user` message into `messages` first (before calling `get_llm_provider()`).
   - **Step 2**: Resolve provider and invoke `agent.reply()` / `agent.chat()`.
   - **Step 3 (On `LLMConfigurationError` or provider `Exception`)**: Persist an `assistant` message row with `status='error'`, `error_code=...`, `provider=...`, and the human-readable error message; persist any partial `agent_traces` if tool steps already ran before failure; return JSON `{detail, conversation_id, message_id}` with HTTP `400`/`502` (or structured error payload) so the UI keeps `activeConversationId` synced.
   - **Step 4 (Clean LLM Context Filtering)**: When building `history` for the next LLM call, include only valid `status = 'ok'` turns (so prior API-key or network error messages do not pollute future LLM context), while returning **all** messages (`ok` and `error`) to Customer UI and Admin **Customer Chats**.
3. **Admin & UI Visibility**:
   - Display an `Error` pill (`status-error`) on failed turns in `chat.html` and in Admin `/admin` -> **Customer Chats** (`admin.html`), plus show failed-message count per conversation in `GET /api/admin/chats` and `GET /api/admin/overview`.

---

## 3. Architecture Enhancements

### A. Capability Registry (`app/policy/capabilities.py`)
Create a central registry describing every runtime primitive available to policies and agents:

1. **Field Descriptors (`FieldCapability`)**:
   - `path`: e.g. `"item.category"`, `"customer.tier"`, `"order.total_paid"`
   - `value_type`: `"string" | "number" | "boolean" | "list"`
   - `description`: Semantic description (indexed into capability vector search!)
   - `resolver`: Python callable extracting/computing the value from `(order, item, customer, history)`
2. **Operator Descriptors (`OperatorCapability`)**:
   - Current operators plus extensible ones: `regex_match`, `between`, `is_null`, `not_null`, `days_since_lt`.
3. **Reason Taxonomy Registry**:
   - Replace hardcoded `("standard", "damaged", "wrong_item")` in `engine.py` with policy-configurable `allowed_reasons` (including aliases/synonyms such as `defective -> damaged`, `incorrect_item -> wrong_item`, or new reasons like `late_delivery`, `missing_parts`).
4. **Outcome & Side-Effect Tool Registry (`OutcomeCapability`)**:
   - Maps rule `decision` / `action` types to actual execution tools:
     - `allow` -> `submit_refund` (cash refund)
     - `store_credit` -> `issue_store_credit` (future tool)
     - `exchange` -> `create_exchange` (future tool)
     - `require_evidence` -> `request_evidence` (future tool)
     - `require_approval` -> `pending_approval` queue

---

### B. Enhanced Vector-Basis Tooling (`app/policy/vector_store.py` v2)

Upgrade the vector layer so it serves **both** runtime support queries and admin policy-authoring diagnostics:

1. **Swappable Embedding Interface (`BaseEmbeddingProvider`)**:
   - `TFIDFEmbeddingProvider` (zero-dependency offline fallback, always available).
   - `GeminiEmbeddingProvider` / `OpenAIStyleEmbeddingProvider` (for Grok/OpenAI-compatible embeddings) selectable via `.env` (`EMBEDDING_PROVIDER=tfidf | gemini | openai_compatible`).
   - **Hybrid Scoring**: Combine dense cosine similarity (when enabled) + sparse TF-IDF/BM25 via Reciprocal Rank Fusion (RRF), preventing both synonym misses (*"defective"* vs *"damaged"*) and exact SKU/number misses (*"LAMP-FLR"*, *"₹5,000"*).
2. **Rich Chunk Metadata on `policy_chunks`**:
   - Add columns: `chunk_type` (`"clause" | "rule" | "gap_advisory"`), `action_scope` (`"cancel" | "refund_eligibility" | "refund_approval_gate" | "general"`), `enforcement_status` (`"enforced" | "approval_fallback" | "unsupported"`), `linked_rule_keys_json`.
   - When the Support Agent calls `search_policy(query, scope=None)`, results include `enforcement_status` so the Support Agent never promises automated execution for an `advisory_only` or `approval_fallback` clause.
3. **Capability & Extension Vector Index (`search_capabilities`)**:
   - Index all entries from `capabilities.py` (fields, operators, outcomes, tools) plus a catalog of **known extension recipes** (`extension_catalog.yaml`).
   - Give the **Policy Builder Agent** a `search_capabilities(query)` tool so it can semantically check whether a clause in a newly uploaded policy maps to an existing primitive or requires an extension.
4. **Vector-Basis Tools Exposed to Agents**:
   - **Support Agent**:
     - `search_policy(query, scope=None, top_k=4)` — hybrid search with enforcement tags.
   - **Policy Builder Agent**:
     - `search_capabilities(query)` — finds matching supported fields, operators, outcomes, and tools.
     - `check_clause_implementability(clause_text)` — dry-run validator comparing a proposed rule against `CapabilityRegistry`.
     - `search_extension_recipes(gap_description)` — retrieves step-by-step developer blueprints for unsupported concepts.

---

### C. Policy Builder Agent: Clause Decomposition, Gap Detection & Admin Feedback (`app/agent/policy_agent.py`)

Refactor `PolicyBuilderAgent.build_from_document` and `chat` into a deterministic, transparent 3-stage workflow:

#### Stage 1: Atomic Clause Extraction
- Parse the uploaded policy document (or chat request) into discrete atomic policy clauses (`C1`, `C2`, ...), each with:
  - `clause_id`, `title`, `source_text`, `intent` (`refund_eligibility | cancel | approval_gate | outcome_type | evidence | informational`).

#### Stage 2: Capability Verification & Gap Detection
For each clause, the agent queries `search_capabilities` and attempts to construct a valid `PolicyRule` / `PolicySettings` change. Each clause is classified into one of three states:

1. **`IMPLEMENTABLE`**:
   - Compiles cleanly into `PolicyRule` / `PolicySettings` and passes Pydantic + `PolicyEngine` dry-run validation.
   - Example: *"Returns within 21 days with a 10% restocking fee"* -> `delivered_days_ago <= 21`, `refund_percent: 90.0`.
2. **`PARTIAL_FALLBACK`**:
   - Cannot be fully automated, but a safe partial rule can be compiled (e.g., routing matching cases to `require_approval` so a human admin decides, while indexing the full clause in `policy_chunks` as `approval_fallback`).
   - Example: *"Waive restocking fee if customer provides photo proof of minor cosmetic defect"* -> routes to `require_approval` with reason explaining human verification is needed.
3. **`UNIMPLEMENTABLE` (Capability Gap)**:
   - Cannot be expressed with current DB schema, `ALLOWED_FIELDS`, `ALLOWED_OPERATORS`, `RuleOutcome`, or execution tools.
   - The agent **must NOT silently ignore it** or invent fake fields. Instead, it emits a structured `CapabilityGapItem`:
     - `clause_id` & `source_text`
     - `gap_category`: `"missing_field" | "missing_operator" | "missing_outcome" | "missing_tool" | "missing_data_source"`
     - `missing_primitives`: e.g. `["item.category", "order_items.category column"]` or `["outcome.decision=store_credit", "issue_store_credit tool"]`
     - `impact`: What happens if activated without extending (e.g., *"Category-specific 7-day rule for Electronics cannot distinguish electronics from furniture"*)
     - `recommended_extension`: Concrete checklist of what needs to be added across:
       1. SQLite schema (`app/db/schema.sql`) + seed/order ingestion
       2. Capability registry (`app/policy/capabilities.py`) & `PolicyEngine` (`app/policy/engine.py`)
       3. Vector/Support tools (`app/agent/support_tools.py`)
       4. Policy Builder tools (`app/agent/policy_tools.py`)

#### Stage 3: Draft Persistence, Safe Activation Policy, & Admin Response
- **If 0 `UNIMPLEMENTABLE` clauses**: Persist new version, index `policy_chunks`, activate (if `activate=True`), and summarize compiled rules.
- **If `UNIMPLEMENTABLE` clauses exist**:
  - Save the parsed policy as an **inactive draft** (`is_active = 0`) + persist its `PolicyGapReport` in SQLite (`policy_gap_reports` table) so the live production policy stays untouched and safe.
  - Return a clear, structured report to the Admin showing:
    - What **was** compiled (`IMPLEMENTABLE`)
    - What **used a safe fallback** (`PARTIAL_FALLBACK`)
    - What **cannot be implemented yet** (`UNIMPLEMENTABLE`) and **exactly what needs to be extended** in the vector-basis tools, DB schema, or `PolicyEngine`.
  - Allow the Admin in `/admin` to either **Activate Supported Rules Only (Draft -> Active)**, **Keep Current Policy Active**, or apply the extension first.

---

## 4. Concrete Future Extension Blueprints (Catalog)

To make future extensions fast and repeatable, maintain `app/policy/extension_catalog.yaml` (indexed by `search_extension_recipes`) covering common e-commerce policy patterns:

| Policy Concept Requested in Doc | Gap Type | Required Extensions |
| :--- | :--- | :--- |
| **"Electronics have 7-day return; furniture 30-day"** | Missing Field | Add `category TEXT` to `order_items` (`schema.sql`), populate in `seed.py`, register `item.category` in `capabilities.py` & `ALLOWED_FIELDS`. |
| **"VIP customers get 60-day returns"** | Missing Field | Add `tier TEXT` to `customers`, join customer in `_fetch_customer_order`, register `customer.tier`. |
| **"Max 2 refunds per customer in 30 days"** | Missing Aggregate | Compute `customer.refunds_last_30d` in `support_tools.py`, register numeric field in `capabilities.py`. |
| **"Free returns if order subtotal >= ₹3,000"** | Missing Aggregate | Compute `order.items_total_paid` and `order.item_count` in context builder. |
| **"Issue store credit instead of refund after 30d"** | Missing Outcome & Tool | Add `store_credit` to `RuleOutcome.decision`, add `store_credits` table, add `issue_store_credit` tool in `support_tools.py`. |
| **"Deduct flat ₹199 return pickup fee"** | Missing Outcome Modifier | Add `flat_deduction: float = 0.0` to `RuleOutcome`, clamp `max(0, ...)` in `PolicyEngine.evaluate_refund`. |
| **"Require photo proof for damaged claims"** | Missing Evidence Tool | Add `evidence_url` / `attachments` table + `request_evidence` / `attach_evidence` tool + `evidence.provided` boolean field. |
| **"New reason like `late_delivery`"** | Fixed Reason Taxonomy | Move `reason_type` validation to `PolicySettings.allowed_reasons` + synonym map; update `check_refund_eligibility` / `submit_refund` schema dynamically. |

---

## 5. Database, API, and Admin UI Updates

### SQLite Schema Additions (`app/db/schema.sql`)
- `policy_chunks`: add `chunk_type TEXT`, `action_scope TEXT`, `enforcement_status TEXT`, `linked_rule_keys_json TEXT`, `dense_vector_json TEXT`.
- `policy_clauses`: `(id, version_id, clause_index, title, source_text, status ['implementable'|'partial_fallback'|'unimplementable'], linked_rule_keys_json, gap_details_json)`.
- `policy_gap_reports`: `(id, version_id, has_blocking_gaps INTEGER, summary TEXT, gaps_json TEXT, created_at TEXT)`.

### API Changes (`app/api/admin.py`)
- `GET /api/admin/policy/capabilities` — returns the live `CapabilityRegistry` (fields, operators, outcomes, reasons, tools) so admins can see what the engine supports before authoring.
- `POST /api/admin/policy/upload` & `POST /api/admin/policy/chat` — return:
  - `draft_version_number` / `activated` boolean
  - `clauses`: list of `{clause_id, title, status, linked_rule_keys}`
  - `gap_report`: `{has_blocking_gaps, summary, unsupported_items: [{source_text, gap_category, missing_primitives, recommended_extension}]}`
- `POST /api/admin/policy/versions/{version_number}/activate` — allows Admin to explicitly activate a partial draft after reviewing the Gap Report.

### Admin UI Updates (`app/templates/admin.html` -> **Policy Studio**)
1. **Capabilities Drawer / Reference Card**: Displays supported fields, operators, and outcome actions loaded from `GET /api/admin/policy/capabilities`.
2. **Policy Upload & Gap Report Panel**:
   - Color-coded clause coverage breakdown:
     - **Compiled Rules (Green)**
     - **Approval Fallbacks (Amber)**
     - **Unsupported / Extension Needed (Red)** with expandable technical extension steps.
   - Explicit **"Activate Supported Rules Anyway"** button when a new upload is held as a draft due to capability gaps.

---

## 6. Phased Implementation Roadmap

### Phase 0 (Priority): Reliable Chat & Failed-Turn Persistence
- Add `status` and `error_code` columns to `messages` (`schema.sql` + safe `ALTER TABLE` migration in `database.py`).
- Refactor `send_chat_message` (`app/api/chat.py`) and `admin_policy_chat` (`app/api/admin.py`) to persist the `user` message first, persist `assistant` error turns (`status='error'`) on `LLMConfigurationError` / provider exceptions, and filter `status='ok'` when constructing future LLM `history`.
- Surface failed-turn badges in `chat.html`, `admin.html` (**Customer Chats**), and `/api/admin/overview`.

### Phase 1: Capability Registry & Dynamic Reason Taxonomy
- Extract `ALLOWED_FIELDS`, `ALLOWED_OPERATORS`, and field resolvers into `app/policy/capabilities.py`.
- Replace hardcoded `reason_type` normalization in `app/policy/engine.py` with `PolicySettings.reason_aliases` & `allowed_reasons`.
- Add `GET /api/admin/policy/capabilities`.

### Phase 2: Hybrid Vector-Basis Tooling
- Refactor `app/policy/vector_store.py` behind `BaseEmbeddingProvider` (`TFIDFEmbeddingProvider` default + optional Gemini/OpenAI-compatible dense embeddings).
- Add metadata columns to `policy_chunks` (`chunk_type`, `action_scope`, `enforcement_status`) and update `search_policy` to filter by scope and return enforcement status.
- Index `CapabilityRegistry` + `extension_catalog.yaml` and expose `search_capabilities` and `search_extension_recipes` tools to `PolicyBuilderAgent`.

### Phase 3: Clause Decomposition & Gap Detection in Policy Builder Agent
- Add `policy_clauses` and `policy_gap_reports` tables.
- Update `PolicyBuilderAgent` prompt and `policy_tools.py` (`validate_policy_coverage`, `save_policy_draft_with_gap_report`) so every uploaded policy produces an explicit clause-by-clause coverage & gap report instead of silently dropping unsupported rules.
- Update **Policy Studio** UI in `admin.html` to render the Gap Report and draft-activation controls.

### Phase 4: First Wave of Extended Primitives (Validating End-to-End Extensibility)
- Implement `order.items_total_paid`, `item.category`, `RuleOutcome.flat_deduction`, and a `store_credit` outcome + tool as the reference implementation proving the extension workflow.

---

## 7. Verification Strategy
0. **Chat & Error Persistence Tests (`tests/test_ui_and_api.py`)**:
   - Send a customer chat with an empty `GEMINI_API_KEY`: verify HTTP `400` is returned **and** both the `user` message and the `assistant` error message (`status='error'`, `error_code='missing_api_key'`) are persisted in SQLite and visible in `GET /api/conversations/{id}/messages` and `GET /api/admin/chats`.
   - Simulate a mid-turn provider exception (mock provider raising `RuntimeError` after/during generation): verify the failure turn is persisted and excluded from subsequent LLM `history`.
   - Repeat for `POST /api/admin/policy/chat` when API key is missing.
1. **Capability Gap Detection Tests (`tests/test_policy_gap_detection.py`)**:
   - Upload a policy mixing supported rules (e.g. *"20-day standard window"*) with unsupported rules (e.g. *"VIP Gold members get store credit if photo uploaded"*).
   - Assert `PolicyBuilderAgent` classifies the supported clause as `IMPLEMENTABLE`, flags the VIP/store-credit/photo clauses as `UNIMPLEMENTABLE`, holds the version as an inactive draft (preserving the active policy), and outputs exact missing primitives (`customer.tier`, `store_credit` outcome/tool, `evidence` tool).
2. **Hybrid Vector Retrieval Tests (`tests/test_vector_store.py`)**:
   - Verify metadata-filtered `search_policy(query, scope="refund_eligibility")` and `search_capabilities("restocking fee")` return accurate ranked results with `enforcement_status`.
3. **Zero-Regression Tests**:
   - Ensure all 21 existing tests (`TH-1001`..`TH-1012`, isolation, admin overview/chats, hot-reload) continue to pass unchanged.
