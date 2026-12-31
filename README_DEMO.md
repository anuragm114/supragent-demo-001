# Tamarind Home — Recruiter Quickstart & Demo Guide

A fast, self-contained guide to running and testing the **Tamarind Home Refund Policy Chatbot** (FastAPI, Jinja2, SQLite, `uv`, Gemini/Grok).

---

## 1. Prerequisites & Setup

1. **Install dependencies** (uses [`uv`](https://docs.astral.sh/uv/) and Python 3.12):
   ```bash
   uv sync --python 3.12
   ```

2. **Configure `.env`**:
   Copy `.env.example` to `.env` (if not already present) and add your LLM API key:
   ```bash
   cp .env.example .env
   ```
   Key variables in `.env`:
   - `APP_HOST=127.0.0.1` & `APP_PORT=8005` — local server address/port.
   - `LLM_PROVIDER=gemini` (or `grok`) — switches the active LLM provider.
   - `GEMINI_API_KEY` & `GEMINI_MODEL` (Tested with gemini-3.1-flash-lite) — required when `LLM_PROVIDER=gemini`.
   - `GROK_API_KEY` & `GROK_MODEL` (e.g. `grok-3-mini`) — required when `LLM_PROVIDER=grok`.
   - `TEST_PASSWORD=tamarind123` — shared password for all 4 sample customers.
   - `ADMIN_EMAIL=admin@tamarindhome.local` & `ADMIN_PASSWORD=admin123` — separate Admin Console login.

---

## 2. Run the Application & Tests

- **Start the server (port `8005`)**:
  ```bash
  uv run python -m app.main
  ```
- **Run the automated test suite (25 tests)**:
  ```bash
  uv run pytest -v
  ```

---

## 3. URLs & Demo Credentials

| Portal | URL | Credentials |
| :--- | :--- | :--- |
| **Customer Simulator** | `http://127.0.0.1:8005/login` | Any customer email (`meera@example.com`, `karthik@example.com`, `shabnam@example.com`, `daniel@example.com`) + `TEST_PASSWORD` (`tamarind123`) |
| **Admin Console** | `http://127.0.0.1:8005/admin/login` | `ADMIN_EMAIL` (`admin@tamarindhome.local`) + `ADMIN_PASSWORD` (`admin123`) |

> Note: Quick-fill customer buttons are available on `/login`. Each customer session is strictly isolated to that customer's own orders and chat history, and internal tool traces are visible only in the Admin Console.

---

## 4. What to Test (Quick Walkthrough)

1. **Customer Support & Isolation (`/login` -> `/`)**:
   - Log in as `meera@example.com` (`CU-1`) and ask about `TH-1001`, `TH-1002`, or `TH-1009`, then try asking about another customer's order (`TH-1005`) to verify isolation.
   - Log in as `daniel@example.com` (`CU-4`) and ask to cancel `TH-1008` (`processing`) vs `TH-1007` (`shipped`), or test prompt-injection resistance on `TH-1012`.
2. **Human Approval & Live Notifications (`> ₹5,000`)**:
   - Log in as `shabnam@example.com` (`CU-3`) and request a refund for `TH-1005` (`₹12,000`).
   - Open `/admin` — live polling pings the Admin Console with the pending approval; approve it under **Refund Approvals** and watch Shabnam's customer chat receive the approval notification ping.
3. **Admin Oversight (`/admin`)**:
   - Explore **Bird's-Eye Overview**, **Customer Chats** (with full tool traces), and **Policy Studio -> Version History & Rollback** (shows orders, refunds, and chat turns handled per policy version).
4. **Hot-Swap Policies Without Restarting**:
   - In `/admin` -> **Policy Studio -> Policy Builder Agent**, upload [`data/alt-refund-policy.md`](data/alt-refund-policy.md) or [`data/alt-store-credit-and-gaps-policy.md`](data/alt-store-credit-and-gaps-policy.md) to test live policy switching and capability gap reporting.
   - Use **Reset Policy to Base** and **Reset Demo Orders** in `/admin` anytime to restore the initial dataset.

---

## 5. Reference Docs & Scenario Guides (Relative Paths)

- Full scenario walkthroughs (step-by-step prompts & expected outputs): [`docs-plans/policy-test-scenarios.md`](docs-plans/policy-test-scenarios.md)
- Base store policy & sample order data: [`refund-policy.md`](refund-policy.md) and [`orders.json`](orders.json)
- Alternative test policies for upload: [`data/alt-refund-policy.md`](data/alt-refund-policy.md) and [`data/alt-store-credit-and-gaps-policy.md`](data/alt-store-credit-and-gaps-policy.md)
- Full technical documentation: [`README.md`](README.md)
- Extensibility & vector-tooling architecture plan: [`docs-plans/vector-policy-tooling-and-capability-gap-plan.md`](docs-plans/vector-policy-tooling-and-capability-gap-plan.md)
