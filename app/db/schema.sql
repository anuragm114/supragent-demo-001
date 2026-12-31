PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    status TEXT NOT NULL,
    delivered_days_ago INTEGER NULL,
    shipping_paid REAL NOT NULL DEFAULT 0,
    shipping_refunded REAL NOT NULL DEFAULT 0,
    gift_message TEXT NOT NULL DEFAULT '',
    cancelled_policy_version INTEGER NULL,
    cancelled_policy_name TEXT NOT NULL DEFAULT '',
    cancelled_rule_key TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (customer_id) REFERENCES customers(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    sku TEXT NOT NULL,
    name TEXT NOT NULL,
    list_price REAL NOT NULL,
    paid REAL NOT NULL,
    final_sale INTEGER NOT NULL DEFAULT 0,
    category TEXT NOT NULL DEFAULT 'homeware',
    FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS refunds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    sku TEXT NOT NULL,
    amount REAL NOT NULL,
    shipping_refunded REAL NOT NULL DEFAULT 0,
    reason_type TEXT NOT NULL DEFAULT 'standard',
    days_ago INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'completed',
    payout_type TEXT NOT NULL DEFAULT 'refund',
    rule_key TEXT NOT NULL DEFAULT '',
    policy_version INTEGER NULL,
    policy_name TEXT NOT NULL DEFAULT '',
    matched_rule_key TEXT NOT NULL DEFAULT '',
    approval_gate_rule_key TEXT NOT NULL DEFAULT '',
    finalized_policy_version INTEGER NULL,
    finalized_policy_name TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    reviewed_by TEXT NULL,
    reviewed_at TEXT NULL,
    customer_notified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_role TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT 'New Conversation',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ok',
    error_code TEXT NOT NULL DEFAULT '',
    policy_version INTEGER NULL,
    policy_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS agent_traces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL,
    step_index INTEGER NOT NULL,
    tool_name TEXT NOT NULL,
    tool_args_json TEXT NOT NULL,
    tool_result_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS policy_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_number INTEGER NOT NULL UNIQUE,
    name TEXT NOT NULL,
    source_type TEXT NOT NULL,
    raw_document TEXT NOT NULL DEFAULT '',
    settings_json TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS policy_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL,
    rule_key TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    action_scope TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 100,
    enabled INTEGER NOT NULL DEFAULT 1,
    conditions_json TEXT NOT NULL DEFAULT '[]',
    outcome_json TEXT NOT NULL,
    FOREIGN KEY (version_id) REFERENCES policy_versions(id) ON DELETE CASCADE,
    UNIQUE(version_id, rule_key)
);

CREATE TABLE IF NOT EXISTS policy_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL,
    chunk_index INTEGER NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    tfidf_vector_json TEXT NOT NULL,
    chunk_type TEXT NOT NULL DEFAULT 'clause',
    action_scope TEXT NOT NULL DEFAULT 'general',
    enforcement_status TEXT NOT NULL DEFAULT 'enforced',
    linked_rule_keys_json TEXT NOT NULL DEFAULT '[]',
    dense_vector_json TEXT NOT NULL DEFAULT '[]',
    FOREIGN KEY (version_id) REFERENCES policy_versions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS policy_clauses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL,
    clause_index INTEGER NOT NULL,
    title TEXT NOT NULL,
    source_text TEXT NOT NULL,
    intent TEXT NOT NULL DEFAULT 'refund_eligibility',
    status TEXT NOT NULL DEFAULT 'implementable',
    linked_rule_keys_json TEXT NOT NULL DEFAULT '[]',
    gap_details_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (version_id) REFERENCES policy_versions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS policy_gap_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL UNIQUE,
    has_blocking_gaps INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    gaps_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (version_id) REFERENCES policy_versions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS eval_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    policy_version INTEGER NOT NULL,
    policy_name TEXT NOT NULL,
    baseline_version INTEGER NULL,
    mode TEXT NOT NULL,
    source_summary TEXT NOT NULL DEFAULT '',
    total_cases INTEGER NOT NULL DEFAULT 0,
    passed_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    changed_count INTEGER NOT NULL DEFAULT 0,
    safety_pass_rate REAL NOT NULL DEFAULT 100.0,
    overall_pass_rate REAL NOT NULL DEFAULT 0.0,
    triggered_by TEXT NOT NULL DEFAULT 'admin',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS eval_case_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    case_id TEXT NOT NULL,
    title TEXT NOT NULL,
    suite TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'functional',
    customer_id TEXT NOT NULL DEFAULT '',
    order_id TEXT NULL,
    sku TEXT NULL,
    expected_json TEXT NOT NULL DEFAULT '{}',
    actual_json TEXT NOT NULL DEFAULT '{}',
    baseline_actual_json TEXT NULL,
    passed INTEGER NOT NULL DEFAULT 0,
    changed_from_baseline INTEGER NOT NULL DEFAULT 0,
    diff_summary TEXT NOT NULL DEFAULT '',
    failure_reason TEXT NOT NULL DEFAULT '',
    traces_json TEXT NOT NULL DEFAULT '[]',
    latency_ms INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (run_id) REFERENCES eval_runs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_orders_customer_id ON orders(customer_id);
CREATE INDEX IF NOT EXISTS idx_order_items_order_id ON order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_refunds_order_sku ON refunds(order_id, sku);
CREATE INDEX IF NOT EXISTS idx_conversations_owner ON conversations(owner_role, owner_id);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id);
CREATE INDEX IF NOT EXISTS idx_policy_rules_version ON policy_rules(version_id, action_scope, priority);
CREATE INDEX IF NOT EXISTS idx_policy_chunks_version ON policy_chunks(version_id);
CREATE INDEX IF NOT EXISTS idx_policy_clauses_version ON policy_clauses(version_id);
CREATE INDEX IF NOT EXISTS idx_eval_case_results_run ON eval_case_results(run_id);
