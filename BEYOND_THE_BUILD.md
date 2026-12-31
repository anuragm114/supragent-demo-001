# Beyond the Build: 100 Shops, 10,000 Conversations a Day

No code here. Just trying to think through what happens when we take what we have built so far (single SQLite file, one store, local TF-IDF, 5s UI polling) and try to scale it to 100 different shops with around 10,000 conversations every day.

At 10k conversations/day, assuming 3-4 user turns per conversation and 2-3 tool calls per turn, we are roughly looking at 35k user messages, 100k+ LLM calls and 300k+ DB reads/writes every day.

And obviously, traffic won't be evenly distributed. Most of the load will probably come in evening spikes, especially after deliveries go out.

So let's understand what will break first, what we should monitor, and how we can divide the work.

---

## 1. What is likely to break first (in order)

### 1. SQLite write locks (`database is locked`)

Currently everything is going into one `data/superagent.db` file, and we are using synchronous `sqlite3` calls inside `async def` FastAPI routes.

This is fine for what we have right now, but with 100 shops things will start getting interesting.

- Every chat turn writes a `user` row, `assistant` row, `agent_traces`, and sometimes a `refunds` row.
- At the same time, 100 shops might be editing policies, running evaluations and approving refunds.
- All these writes will eventually start waiting behind SQLite's single-writer lock.

So what happens is that requests start getting delayed, the event loop gets blocked because of synchronous DB calls, and eventually we start seeing `database is locked` errors.

Solution - Since this was demo, for production we can use Postgresql and if there is still scaling needed we can go with master write and read replicas that should be enough to handle our loads. Even further, we can so with Aurora db, autoscaling from aws.


I think this is probably one of the first infrastructure problems we will encounter.

### 2. No proper tenant isolation (`shop_id` doesn't exist yet)

This is actually more important than scaling.

Right now the entire database assumes there is only one shop, which is `Tamarind Home`.

For example:

- `get_active_policy(conn)` assumes there is only one active policy using `WHERE is_active = 1`.
- `orders`, `customers`, `refunds`, `conversations` and `eval_runs` don't have `shop_id`.
- There is no actual boundary between different shops.

Now imagine we onboard Shop #2.

Shop A's admin might be able to see Shop B's customer conversations or pending refund approvals. Changing the active policy for one shop might also change it for all the others.

So before even thinking about scaling, we need to solve multi-tenancy properly.

This is not something we can patch later. The data model itself needs to understand that every shop is an independent tenant.

Solution : We can follow standard row wise tenant isolation that should be enough for our use case. But we need strong test cases so things don't become overlapping or overexposing of data from one tenant to another.

### 3. LLM rate limits, latency and cost

Currently `BaseAgentHarness` makes serial LLM calls for every turn.

Something like:

`list_my_orders` -> `check_refund_eligibility` -> `submit_refund` -> final reply.

Also, `SupportAgent.build_system_prompt` injects the entire active policy document every time.

Now multiply this with 100k+ LLM calls every day.

A sudden traffic spike can easily hit provider `429` rate limits.

Some other things we are currently missing:

- Proper retry mechanism with exponential backoff and jitter.
- Provider fallback, for example Gemini to Grok if one provider starts degrading.
- Per-shop rate limits and spending limits.
- Token usage tracking at shop and conversation level.

The biggest concern here is that one shop, or even one agent stuck in a loop, can consume the API quota and affect everyone else.

We need to make sure that failures or excessive usage from one tenant don't become problems for other tenants.

### 4. The 5-second notification polling problem

Currently both `chat.html` and `admin.html` are polling every 5 seconds:

- `/api/notifications`
- `/api/admin/notifications`

Now imagine 1,000 customer tabs and 100 admin tabs are open.

That's around 220 database queries every second, just to check whether something new has happened.

And most of these requests will probably return nothing.

Polling is perfectly fine for a demo and even for a small deployment. But at this scale, we are unnecessarily putting pressure on the database.

We should probably move towards SSE or Redis-backed notification delivery, or at least implement adaptive polling.

### 5. Heavy jobs running inside web requests

Currently:

- `POST /api/admin/policy/upload`
- `POST /api/admin/evals/run`

Both execute synchronously inside FastAPI request handlers.

Also, evals are creating temporary SQLite copies for individual cases.

Now suppose 10 admins decide to run E2E evaluations or upload large policy documents at the same time.

These operations can block web workers, and suddenly even normal customer chat requests start timing out.

These are not really operations that should be tied to the lifecycle of an HTTP request.

We should introduce background workers and proper job management.

### 6. Duplicate refund race conditions

This is another important one because it directly involves money.

Currently `submit_refund` checks `already_refunded` in Python through `_resolve_item_and_already_refunded`, and then inserts into `refunds`.

But think about two requests coming at almost the same time.

Both requests can check the refund status before either one commits the transaction.

Both see that the item has not been refunded, and both proceed.

Now we have two refunds for the same item.

This can happen because of double clicks, retries or parallel requests.

We should not depend on application-level checks alone for financial operations. The database itself should enforce the required constraints.

---

## 2. What I would monitor in production

I don't think we need to start with 50 different dashboards and graphs.

I would rather monitor the things that immediately tell us whether money is leaking, tenant isolation is broken, or customers are getting stuck.

### Money and Policy Safety

- **Auto-refund volume and amount per shop:** Compare hourly numbers with the previous 7-day baseline. Suppose an admin publishes a broken policy or someone discovers a loophole in the prompt/logic and auto-refunds suddenly increase 5x within 15 minutes. We should immediately know about it and have the ability to roll back that policy version.

- **Duplicate refund / over-refund anomalies:** Monitor whether any `(order_id, sku)` has more than one non-rejected refund, and whether any refund amount exceeds `paid + shipping_paid`.

- **Pending approval backlog:** Track the number of `pending_approval` rows and their oldest pending age per shop. Otherwise, if admins stop checking approvals, customer SLAs will silently start deteriorating.

- **Safety evaluation pass rate:** This should remain 100% for every rollout, especially for the `safety_and_isolation` suite. No compromises here.

### Isolation and Security

- **Cross-tenant and cross-customer access attempts:** Monitor spikes in `401`, `403` and `404` responses on `/api/orders`, `/api/admin/*` and `get_order_details` (especially the "not found for your account" cases).

- **Prompt injection attempts:** Track suspicious `gift_message` values and user overrides. More importantly, verify that `PolicyEngine` never interprets these as instructions to grant shipping benefits or bypass existing policies.

### LLM and Agent Health

- **Failed turn rate:** Monitor `messages.status = 'error'` grouped by `error_code`. This will help us distinguish between missing API keys, incorrect shop configurations, provider `429` errors and provider timeouts/5xx errors.

- **Max tool steps hit rate:** Monitor `harness.max_tool_steps`. If this suddenly increases, it probably means the model is looping or getting confused by a newly updated policy.

- **P95 turn latency and token cost per conversation per shop:** This will help us identify which shop's policy or prompt is increasing token consumption and response latency.

### Policy Builder Gaps

- **Most frequent missing primitives in `PolicyGapReport` across shops:** This is also useful from a product development perspective.

For example, if 35 out of 100 shops upload policies that require something like `exchange` or `item.category`, then we know these are common requirements and should probably prioritise them in the roadmap.

So monitoring is not just about infrastructure health. It should also help us understand what the product is missing.

---

## 3. Dividing the work between two junior developers

I think the cleanest way to divide this is to keep their responsibilities relatively independent so that they don't end up modifying the same files and creating unnecessary conflicts.

One person can focus on Data/Infra/Tenancy, while the other can focus on LLM/Policy/Admin UX.

### Junior Dev 1 — Multi-tenancy, Postgres migration and background jobs

**Scope:** `app/db/`, `app/auth/`, `app/api/orders.py`, `app/api/chat.py`, worker queue.

Tasks:

1. Move from SQLite to Postgres. Introduce an async driver, connection pooling and proper schema migrations.

2. Introduce a `shops` table and add `shop_id` to all relevant tables:
   - `customers`
   - `orders`
   - `order_items`
   - `refunds`
   - `conversations`
   - `policy_versions`
   - `eval_runs`

   Also update session cookies so that every customer/admin session is associated with `(shop_id, role, actor_id)`.

3. Introduce a DB-level partial unique index on `refunds(shop_id, order_id, sku)` where status is `completed` or `pending_approval`.

   This will prevent duplicate refunds even when two requests execute concurrently.

4. Move evaluation runs and policy document parsing into background jobs instead of executing everything inside HTTP request handlers.

5. Replace the current 5-second polling mechanism with Redis/SSE-based notification delivery or implement longer adaptive polling where real-time updates are not necessary.

### Junior Dev 2 — LLM reliability, vector tooling and Admin UX

**Scope:** `app/llm/`, `app/policy/vector_store.py`, `app/agent/`, `app/templates/admin.html`.

Tasks:

1. Implement proper LLM reliability:
   - Retries with exponential backoff and jitter.
   - Strict timeouts for individual calls.
   - Provider fallback (Gemini <-> Grok).
   - Per-shop token and cost tracking.

2. Upgrade `BaseEmbeddingProvider` to use actual dense embeddings, probably with `pgvector`, and support sparse + dense hybrid search.

   All retrieval should be scoped by `(shop_id, version_id)` so that one shop never retrieves another shop's policy information.

3. Improve Policy Studio by introducing policy diff and mandatory evaluation gates before rollout.

   Admins should be able to see a side-by-side comparison between the existing policy and the new version before making it active.

4. Make the Admin Console shop-aware.

   We need proper separation between super-admin and shop-admin views, per-shop filters, and asynchronous job status for policy uploads and evaluation runs.

---

## 4. What I would personally review in every PR

I am okay with junior developers implementing the features and handling the happy paths.

But there are certain areas where even a small mistake can result in financial loss or expose another shop's data.

These are the things I would personally review in every PR.

### 1. Every `shop_id` and `customer_id` boundary

I would check every SQL query, every tool in `support_tools.py`, and every ID-based endpoint.

For example:

- `GET /api/admin/chats/{id}`
- `POST /api/admin/approvals/{id}/decide`
- `POST /api/notifications/{id}/ack`

One missing `AND shop_id = ?` can allow Shop A to read or approve Shop B's refund.

Ideally, we should also introduce Postgres Row-Level Security (RLS), so that the database itself enforces tenant boundaries even if someone accidentally misses a condition in a query.

### 2. Money-moving code and transaction safety

I would carefully inspect:

- `submit_refund`
- `decide_refund_approval`
- `cancel_order`
- `PolicyEngine` calculations.

Especially the calculations around `paid` vs `list_price`, `shipping_refunded` caps and rounding.

We need to make sure that DB transactions, locks and constraints are properly handling concurrent requests.

For financial operations, application-level validation is not enough.

### 3. Policy activation and rollback safety

A few things I would specifically verify:

- `UNIQUE(shop_id) WHERE is_active = 1` should ensure that only one policy is active per shop.
- `PolicyBuilderAgent` should never auto-activate a policy if `has_blocking_gaps = true`.
- Activating a policy must trigger deterministic safety and isolation evaluations first.
- We should always have a reliable rollback mechanism to the previous policy version.

Policy updates are effectively changes to how the agent behaves, so we should treat them like production deployments.

### 4. Data leakage and secret hygiene

Finally, I would check that internal information never accidentally becomes part of customer-facing responses.

For example:

- `agent_traces`
- Raw `PolicyGapReport` internals.
- Suspicious `gift_message` content and prompt injection attempts.

These should never leak into customer responses.

Also, if we eventually allow shops to bring their own LLM API keys, those keys must be encrypted at rest and must never appear in `messages.content`, logs or error traces.

---

## Final thought

I think the important thing here is that scaling this from one shop to 100 shops is not simply about making the existing APIs faster.

We are essentially moving from a single-store agent application to a multi-tenant platform where agents are making decisions, accessing customer data and potentially moving money.

That changes the engineering requirements quite significantly.

We need to think about tenant isolation, financial correctness, policy versioning, agent reliability and observability as core parts of the architecture, not things to add later when we start getting more traffic.

The goal should be that even if one shop has a bad policy, one agent starts looping, or one provider goes down, the rest of the platform continues working normally.
