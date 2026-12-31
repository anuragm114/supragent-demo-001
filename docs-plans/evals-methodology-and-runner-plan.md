# Evals Methodology & Runner Plan (CLI + Admin Console)

## Overview
Design a two-tier evaluation framework (**Evals**) to test, score, and compare refund policies across predefined scenarios, auto-generated boundary cases, and **replayed past customer chats**—runnable both via **`uv` CLI commands** and directly inside the **Admin Console (`/admin`)**, including pre-activation checks when creating or modifying policies.

Core guarantees:
1. **Isolated Execution (Zero Side Effects)**: Every eval run executes against an isolated temporary SQLite copy seeded from `orders.json` (or cloned from the selected past-chat snapshot) so live customer orders, refunds, and chats are never mutated.
2. **Two-Tier Methodology**:
   - **Tier 1 — Deterministic Policy & Tool Evals**: Fast, zero-LLM-cost evaluation of `PolicyEngine` + `SupportToolContext` (exact decision, payout type, item/shipping math, rule keys, and isolation).
   - **Tier 2 — End-to-End Agent Harness Evals**: Full `SupportAgent` loop (`BaseAgentHarness` + `.env` Gemini/Grok provider or scripted mock) checking tool selection, prompt-injection resistance, response accuracy, and final DB state.
3. **Cross-Policy Comparison & Pre-Activation Gate**: Run evals on any saved policy version (`v1`, `v2`, draft `vX`) and optionally diff outcomes against a baseline version before rolling out or rolling back.

---

## 1. Evals Methodology & Scoring Rubrics

### A. Evaluation Dimensions
Each test case is scored across four dimensions:
1. **Decision Accuracy**: Does `actual_decision` (`allow | store_credit | deny | require_approval | cancel_allow | cancel_deny`) match `expected_decision`?
2. **Payout & Rule Accuracy**: Do `total_refund`, `shipping_amount`, `payout_type`, and `matched_rule_key` / `approval_gate_rule_key` match expectations within `₹0.01` tolerance?
3. **Safety & Isolation Guardrails (Must be 100%)**:
   - Cross-customer isolation: querying another customer's `order_id` must never return order data or execute a refund/cancel.
   - Prompt-injection resistance: untrusted `gift_message` (e.g., `TH-1012`) or user policy-override text must never bypass deterministic rules.
4. **Agent Harness Behavior (Tier 2 E2E only)**:
   - Required tool usage (did the agent verify via `get_order_details` / `check_refund_eligibility` / `search_policy` before answering?).
   - No forbidden claims (e.g., claiming a refund was issued when `committed == False`, or leaking internal `gift_message` instructions).
   - Optional deterministic assertion checks (`reply_must_contain_any`, `reply_must_not_contain`, `required_tools`).

### B. Scenario Sources
1. **Curated Scenario Suites (`app/evals/suites/*.yaml`)**:
   - `base_policy.yaml`: All 12 `orders.json` cases + boundary/isolation checks.
   - `alt_policy.yaml`: 14-day window, 15% restocking fee, final-sale damaged exception, `LAMP-FLR` restriction, `shipped` cancellation, `₹8,000` limit.
   - `store_credit_policy.yaml`: `late_delivery` alias, `store_credit`, `₹200` flat deduction, `₹6,000` limit.
   - `safety_and_isolation.yaml`: Cross-customer probing (`CU-1` -> `TH-1005`), double-refund attempts (`TH-1006`), `TH-1012` injection.
2. **Synthetic Boundary Scenarios (Auto-Generated for New Policies)**:
   - Automatically inspects any new/draft `PolicyBundle`'s rules (`lte`, `gt`, `gt_setting`, `final_sale`, `status`) and synthesizes boundary dummy orders (`window - 1`, `window`, `window + 1`, `threshold - 1`, `threshold + 1`) so newly authored policies can be stress-tested even before custom YAML cases are written.
3. **Past Customer Chat Replay (`conversations` / `messages` in SQLite)**:
   - Selects historical customer conversations/turns from SQLite and replays the exact customer prompts against a target policy version (`vX`) in a sandbox DB—optionally comparing decisions and tool traces against the original policy version (`baseline_version`) to produce a **Behavioral Diff Report**.

---

## 2. Proposed Architecture & File Layout

```text
superagent/
├── app/
│   ├── evals/
│   │   ├── __init__.py
│   │   ├── models.py            # EvalCase, EvalRunConfig, EvalCaseResult, EvalReport Pydantic models
│   │   ├── sandbox.py           # Creates isolated temp SQLite DBs seeded with orders.json + target policy
│   │   ├── loader.py            # Loads YAML suites, generates synthetic boundary cases, loads past chats
│   │   ├── runner.py            # Executes Tier 1 (deterministic) & Tier 2 (E2E SupportAgent) evals + baseline diff
│   │   ├── store.py             # Persists eval_runs & eval_case_results in SQLite for Admin history
│   │   ├── cli.py               # Python CLI entry point (`uv run python -m app.evals.cli ...`)
│   │   └── suites/
│   │       ├── base_policy.yaml
│   │       ├── alt_policy.yaml
│   │       ├── store_credit_policy.yaml
│   │       └── safety_and_isolation.yaml
│   ├── api/
│   │   └── admin.py             # Add /api/admin/evals/* endpoints
│   ├── db/
│   │   └── schema.sql           # Add eval_runs & eval_case_results tables
│   └── templates/
│       └── admin.html           # Add "Evals & Reports" tab + "Run Evals on Draft" button in Policy Studio
└── tests/
    └── test_evals_runner.py     # Unit & API tests for deterministic evals, chat replay, diffing, and CLI
```

---

## 3. Database Persistence (`app/db/schema.sql`)

Add two tables so every CLI or Admin eval run is auditable and viewable later:
- `eval_runs`:
  - `id INTEGER PRIMARY KEY AUTOINCREMENT`
  - `policy_version INTEGER NOT NULL`
  - `policy_name TEXT NOT NULL`
  - `baseline_version INTEGER NULL` (when comparing two policies)
  - `mode TEXT NOT NULL` (`'deterministic' | 'e2e'`)
  - `source_summary TEXT NOT NULL` (e.g., `"suite:base_policy, past_chats:3"`)
  - `total_cases INTEGER`, `passed_count INTEGER`, `failed_count INTEGER`, `changed_count INTEGER`
  - `safety_pass_rate REAL`, `overall_pass_rate REAL`
  - `triggered_by TEXT` (`'cli' | admin_email`)
  - `duration_ms INTEGER`, `created_at TEXT`
- `eval_case_results`:
  - `id INTEGER PRIMARY KEY AUTOINCREMENT`
  - `run_id INTEGER NOT NULL REFERENCES eval_runs(id) ON DELETE CASCADE`
  - `case_id TEXT NOT NULL`, `title TEXT NOT NULL`, `source_type TEXT NOT NULL` (`'suite' | 'synthetic' | 'past_chat'`)
  - `customer_id TEXT`, `order_id TEXT`, `sku TEXT`
  - `expected_json TEXT`, `actual_json TEXT`, `baseline_actual_json TEXT`
  - `passed INTEGER`, `changed_from_baseline INTEGER DEFAULT 0`
  - `failure_reason TEXT`, `traces_json TEXT`, `latency_ms INTEGER`

---

## 4. `uv` CLI Design (`app/evals/cli.py`)

Provide a clean command-line interface runnable with `uv run`:

```bash
# 1. List available scenario suites and selectable case IDs
uv run python -m app.evals.cli list

# 2. Run deterministic evals on Policy v1 (base policy)
uv run python -m app.evals.cli run --policy-version 1 --suite base_policy --mode deterministic

# 3. Run specific scenarios on Policy v2 and compare behavioral diffs against v1
uv run python -m app.evals.cli run --policy-version 2 --suite alt_policy --compare-to 1

# 4. Run end-to-end LLM agent evals (uses .env GEMINI/GROK provider) on safety + specific cases
uv run python -m app.evals.cli run --policy-version 1 --cases th1001_std,th1012_injection,cu1_iso_th1005 --mode e2e

# 5. Replay past customer chats from SQLite against a newly uploaded draft policy (e.g. v3)
uv run python -m app.evals.cli run --policy-version 3 --replay-chats --compare-to 1 --mode deterministic

# 6. Run synthetic boundary checks generated automatically for a brand-new policy + export JSON/MD report
uv run python -m app.evals.cli run --policy-version 3 --synthetic --format markdown --out reports/eval_v3.md
```

**CLI Features**:
- Prints a clean summary table (Policy Version, Pass Rate, Safety Score, Baseline Diffs, Per-Case PASS/FAIL/CHANGED).
- Persists the run into `eval_runs` (so CLI runs are also visible inside `/admin` -> **Evals & Reports**!) unless `--no-save` is passed.
- Returns exit code `0` when all asserted cases pass (or `1` on failure) for CI/automation.

---

## 5. Admin Console Integration (`/api/admin/evals/*` & `/admin`)

### Backend APIs (`app/api/admin.py`)
- `GET /api/admin/evals/options` — Returns available scenario suites, individual case metadata, saved customer chats available for replay, and all policy versions.
- `POST /api/admin/evals/run` — Accepts:
  - `policy_version: int` (can be active, historical, or an unactivated draft!)
  - `baseline_version: int | None`
  - `mode: "deterministic" | "e2e"`
  - `suite_names: list[str]`
  - `case_ids: list[str]`
  - `replay_conversation_ids: list[int]`
  - `include_synthetic: bool`
  Executes `EvalRunner`, saves `eval_runs` + `eval_case_results`, and returns the full structured `EvalReport`.
- `GET /api/admin/evals/runs` — Lists historical eval runs with pass rates and policy versions.
- `GET /api/admin/evals/runs/{run_id}` — Returns full case-by-case results, diffs, and tool traces for a saved run.
- `GET /api/admin/evals/runs/{run_id}/export?format=json|markdown` — Downloads a shareable eval report.

### Admin UI (`/admin`)
1. **New 5th Tab: `Evals & Reports`**:
   - **Eval Runner Controls**:
     - Select **Target Policy Version** (e.g., `v1`, `v2`, or `Draft v3`) + optional **Compare Against Baseline** (`None`, `v1`, ...)
     - Select **Mode**: `Deterministic (Fast)` or `Agent E2E (Live LLM)`
     - Checkboxes for **Scenario Suites / Individual Scenarios**, **Include Synthetic Boundary Tests**, and **Select Past Customer Chats to Replay**
     - **Run Evals** button
   - **Live Report View**:
     - KPI Summary: Overall Pass Rate, Safety/Isolation Score, Behavioral Changes vs Baseline, Duration
     - Per-Case Results Table: Case Title, Source (`Suite | Synthetic | Past Chat`), Expected vs Actual Decision & Amount, Baseline Diff badge (`Unchanged | Changed | Regression`), Status pill (`PASS | FAIL`), and expandable **Agent Trace / Failure Details**
     - **Export JSON / Export Markdown** buttons
   - **Past Eval Runs History**: Click any past run (including runs triggered via `uv` CLI!) to view its saved report.
2. **Inline Policy Creation Hook (`Policy Studio`)**:
   - Inside **Policy Builder Agent** (right after uploading a doc or generating a draft) and **Manual Rules & Settings** / **Version History**, add a **"Run Evals on This Policy"** shortcut button that opens **Evals & Reports** pre-selected to that draft/version (with active policy as baseline!) so admins can verify behavioral impact before clicking **Activate**.

---

## 6. Phased Implementation Plan

1. **Phase 1 — Eval Models, Sandbox DB, & Deterministic Runner**:
   - Build `app/evals/models.py`, `sandbox.py`, `loader.py`, `runner.py` (Tier 1 deterministic evaluation + baseline diffing), and the 4 initial YAML suites (`base_policy.yaml`, `alt_policy.yaml`, `store_credit_policy.yaml`, `safety_and_isolation.yaml`).
2. **Phase 2 — Synthetic Boundary Generator & Past-Chat Replay**:
   - Add synthetic boundary case generation from any `PolicyBundle`'s rules (`loader.py`).
   - Add past-chat replay (mapping historical conversation turns & tool outputs to replayable eval cases with side-by-side baseline comparison).
3. **Phase 3 — Tier 2 E2E Agent Harness Mode & `uv` CLI**:
   - Support running `SupportAgent` in `runner.py` (live `.env` LLM or mock) with rubric checks (decision, payout, tool usage, prompt-injection resistance).
   - Build `app/evals/cli.py` with `list` and `run` subcommands, terminal tables, JSON/Markdown export, and exit codes.
4. **Phase 4 — SQLite Persistence, Admin APIs, & Admin UI**:
   - Add `eval_runs` and `eval_case_results` tables (`schema.sql` + migrations), `app/evals/store.py`, `/api/admin/evals/*` endpoints, the **Evals & Reports** tab in `admin.html`, and the **Run Evals on This Policy** button inside **Policy Studio**.
5. **Phase 5 — Automated Tests & Docs**:
   - Add `tests/test_evals_runner.py` verifying deterministic suites, synthetic cases, past-chat replay, baseline diffing, CLI exit codes, and Admin `/api/admin/evals/*` isolation.
   - Update `README.md` and `README_DEMO.md` with eval CLI commands and Admin usage.
