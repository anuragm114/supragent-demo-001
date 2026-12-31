"""Lightweight zero-dependency local vector-like chunking and TF-IDF cosine search."""

from collections import Counter
import json
import math
import re
import sqlite3

from app.policy.models import PolicyRule, PolicySettings


_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "a",
    "an",
    "the",
    "is",
    "are",
    "to",
    "of",
    "and",
    "or",
    "for",
    "in",
    "on",
    "if",
    "it",
    "this",
    "that",
    "be",
    "can",
    "with",
    "by",
}


def tokenize(text: str) -> list[str]:
    """Tokenize text into lowercase unigrams plus adjacent bigrams for sharper phrase matching."""
    words = [tok for tok in _TOKEN_RE.findall(text.lower()) if tok not in _STOPWORDS]
    bigrams = [f"{words[i]}_{words[i + 1]}" for i in range(len(words) - 1)]
    return words + bigrams


def chunk_policy_content(
    raw_document: str,
    settings: PolicySettings,
    rules: list[PolicyRule],
) -> list[tuple[str, str]]:
    """Split raw policy document and structured rules into searchable semantic chunks."""
    chunks: list[tuple[str, str]] = []

    if raw_document.strip():
        lines = [line.strip() for line in raw_document.splitlines() if line.strip()]
        current_title = "Policy Overview"
        buffer: list[str] = []

        for line in lines:
            if line.startswith("#"):
                if buffer:
                    chunks.append((current_title, "\n".join(buffer)))
                    buffer = []
                current_title = line.lstrip("# ").strip() or "Policy Section"
            elif re.match(r"^\d+\.\s+", line):
                if buffer:
                    chunks.append((current_title, "\n".join(buffer)))
                    buffer = []
                chunks.append((f"{current_title} — Clause", line))
            else:
                buffer.append(line)

        if buffer:
            chunks.append((current_title, "\n".join(buffer)))

    chunks.append(
        (
            "Policy Global Settings",
            (
                f"Currency: {settings.currency}. "
                f"Auto-refund approval threshold: {settings.auto_refund_max_amount}. "
                f"Cancellable order statuses: {', '.join(settings.cancellable_statuses)}. "
                f"Refundable order statuses: {', '.join(settings.refundable_statuses)}."
            ),
        )
    )

    for rule in sorted(rules, key=lambda r: (r.action_scope, r.priority)):
        if not rule.enabled:
            continue
        cond_text = ", ".join(f"{c.field} {c.op} {c.value}" for c in rule.conditions) or "catch-all"
        chunks.append(
            (
                f"Rule: {rule.name} ({rule.action_scope})",
                (
                    f"Rule {rule.rule_key} (priority {rule.priority}): {rule.description} "
                    f"Conditions: {cond_text}. "
                    f"Outcome: {rule.outcome.decision}, include_shipping={rule.outcome.include_shipping}, "
                    f"refund_percent={rule.outcome.refund_percent}%. {rule.outcome.reason}"
                ),
            )
        )

    return chunks


def _l2_normalize(weights: dict[str, float]) -> dict[str, float]:
    norm = math.sqrt(sum(v * v for v in weights.values()))
    if norm == 0.0:
        return {}
    return {k: round(v / norm, 6) for k, v in weights.items()}


def build_chunk_vectors(chunks: list[tuple[str, str]]) -> list[dict[str, float]]:
    """Compute normalized TF-IDF vectors for a list of (title, content) chunks."""
    tokenized = [tokenize(f"{title} {content}") for title, content in chunks]
    num_docs = len(tokenized)
    if num_docs == 0:
        return []

    df: Counter[str] = Counter()
    for tokens in tokenized:
        df.update(set(tokens))

    vectors: list[dict[str, float]] = []
    for tokens in tokenized:
        tf = Counter(tokens)
        raw_weights: dict[str, float] = {}
        for term, count in tf.items():
            idf = math.log((num_docs + 1) / (df[term] + 1)) + 1.0
            raw_weights[term] = (1.0 + math.log(count)) * idf
        vectors.append(_l2_normalize(raw_weights))
    return vectors


def index_policy_chunks(
    conn: sqlite3.Connection,
    version_id: int,
    raw_document: str,
    settings: PolicySettings,
    rules: list[PolicyRule],
) -> int:
    """Replace and store TF-IDF chunks for a policy version in SQLite."""
    conn.execute("DELETE FROM policy_chunks WHERE version_id = ?", (version_id,))
    chunks = chunk_policy_content(raw_document, settings, rules)
    vectors = build_chunk_vectors(chunks)

    for idx, ((title, content), vec) in enumerate(zip(chunks, vectors)):
        conn.execute(
            """
            INSERT INTO policy_chunks (version_id, chunk_index, title, content, tfidf_vector_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (version_id, idx, title, content, json.dumps(vec)),
        )
    return len(chunks)


def search_policy_chunks(
    conn: sqlite3.Connection,
    version_id: int,
    query: str,
    top_k: int = 4,
) -> list[dict]:
    """Perform cosine similarity search over active policy_chunks in SQLite."""
    rows = conn.execute(
        """
        SELECT chunk_index, title, content, tfidf_vector_json
        FROM policy_chunks
        WHERE version_id = ?
        ORDER BY chunk_index
        """,
        (version_id,),
    ).fetchall()

    if not rows:
        return []

    query_tokens = tokenize(query)
    if not query_tokens:
        return [
            {"title": r["title"], "content": r["content"], "score": 0.0}
            for r in rows[:top_k]
        ]

    q_tf = Counter(query_tokens)
    q_vec = _l2_normalize({term: 1.0 + math.log(cnt) for term, cnt in q_tf.items()})

    scored: list[dict] = []
    for r in rows:
        doc_vec = json.loads(r["tfidf_vector_json"])
        score = sum(q_vec[t] * doc_vec.get(t, 0.0) for t in q_vec)
        scored.append(
            {
                "title": r["title"],
                "content": r["content"],
                "score": round(score, 4),
            }
        )

    scored.sort(key=lambda item: item["score"], reverse=True)
    positive = [item for item in scored if item["score"] > 0]
    return (positive or scored)[:top_k]
