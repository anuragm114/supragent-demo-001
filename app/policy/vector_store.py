"""Hybrid vector-basis policy indexing, metadata-filtered search, and capability retrieval."""

from abc import ABC, abstractmethod
from collections import Counter
import json
import math
import re
import sqlite3
from typing import Any

from app.policy.capabilities import (
    SUPPORTED_FIELDS,
    SUPPORTED_OPERATORS,
    SUPPORTED_OUTCOMES,
    load_extension_catalog,
)
from app.policy.models import PolicyClauseRecord, PolicyRule, PolicySettings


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


class BaseEmbeddingProvider(ABC):
    """Interface for optional dense embedding providers alongside sparse TF-IDF."""

    @abstractmethod
    def embed(self, text: str) -> list[float]:
        """Return a normalized dense embedding vector for text."""


class NullDenseEmbeddingProvider(BaseEmbeddingProvider):
    """Default zero-dependency mode using sparse TF-IDF cosine similarity."""

    def embed(self, text: str) -> list[float]:
        return []


def tokenize(text: str) -> list[str]:
    """Tokenize text into lowercase unigrams plus adjacent bigrams for sharper phrase matching."""
    words = [tok for tok in _TOKEN_RE.findall(text.lower()) if tok not in _STOPWORDS]
    bigrams = [f"{words[i]}_{words[i + 1]}" for i in range(len(words) - 1)]
    return words + bigrams


def _l2_normalize_sparse(weights: dict[str, float]) -> dict[str, float]:
    norm = math.sqrt(sum(v * v for v in weights.values()))
    if norm == 0.0:
        return {}
    return {k: round(v / norm, 6) for k, v in weights.items()}


def _cosine_dense(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _infer_scope(text: str) -> str:
    lower = text.lower()
    if "cancel" in lower:
        return "cancel"
    if "approval" in lower or "person" in lower or "human" in lower or "threshold" in lower:
        return "refund_approval_gate"
    if "refund" in lower or "return" in lower or "final sale" in lower or "damaged" in lower:
        return "refund_eligibility"
    return "general"


def chunk_policy_content(
    raw_document: str,
    settings: PolicySettings,
    rules: list[PolicyRule],
    clauses: list[PolicyClauseRecord] | None = None,
) -> list[dict[str, Any]]:
    """Split policy document, clauses, and structured rules into metadata-tagged chunks."""
    chunks: list[dict[str, Any]] = []

    if clauses:
        status_to_enforcement = {
            "implementable": "enforced",
            "partial_fallback": "approval_fallback",
            "unimplementable": "unsupported",
        }
        for cl in clauses:
            chunks.append(
                {
                    "title": cl.title,
                    "content": cl.source_text,
                    "chunk_type": "clause",
                    "action_scope": cl.intent if cl.intent in ("cancel", "refund_eligibility", "refund_approval_gate") else _infer_scope(cl.source_text),
                    "enforcement_status": status_to_enforcement.get(cl.status, "enforced"),
                    "linked_rule_keys": cl.linked_rule_keys,
                }
            )
    elif raw_document.strip():
        lines = [line.strip() for line in raw_document.splitlines() if line.strip()]
        current_title = "Policy Overview"
        buffer: list[str] = []

        for line in lines:
            if line.startswith("#"):
                if buffer:
                    body = "\n".join(buffer)
                    chunks.append(
                        {
                            "title": current_title,
                            "content": body,
                            "chunk_type": "clause",
                            "action_scope": _infer_scope(body),
                            "enforcement_status": "enforced",
                            "linked_rule_keys": [],
                        }
                    )
                    buffer = []
                current_title = line.lstrip("# ").strip() or "Policy Section"
            elif re.match(r"^\d+\.\s+", line):
                if buffer:
                    body = "\n".join(buffer)
                    chunks.append(
                        {
                            "title": current_title,
                            "content": body,
                            "chunk_type": "clause",
                            "action_scope": _infer_scope(body),
                            "enforcement_status": "enforced",
                            "linked_rule_keys": [],
                        }
                    )
                    buffer = []
                chunks.append(
                    {
                        "title": f"{current_title} — Clause",
                        "content": line,
                        "chunk_type": "clause",
                        "action_scope": _infer_scope(line),
                        "enforcement_status": "enforced",
                        "linked_rule_keys": [],
                    }
                )
            else:
                buffer.append(line)

        if buffer:
            body = "\n".join(buffer)
            chunks.append(
                {
                    "title": current_title,
                    "content": body,
                    "chunk_type": "clause",
                    "action_scope": _infer_scope(body),
                    "enforcement_status": "enforced",
                    "linked_rule_keys": [],
                }
            )

    chunks.append(
        {
            "title": "Policy Global Settings",
            "content": (
                f"Currency: {settings.currency}. "
                f"Auto-refund approval threshold: {settings.auto_refund_max_amount}. "
                f"Allowed reasons: {', '.join(settings.allowed_reasons)}. "
                f"Cancellable order statuses: {', '.join(settings.cancellable_statuses)}. "
                f"Refundable order statuses: {', '.join(settings.refundable_statuses)}."
            ),
            "chunk_type": "settings",
            "action_scope": "general",
            "enforcement_status": "enforced",
            "linked_rule_keys": [],
        }
    )

    for rule in sorted(rules, key=lambda r: (r.action_scope, r.priority)):
        if not rule.enabled:
            continue
        cond_text = ", ".join(f"{c.field} {c.op} {c.value}" for c in rule.conditions) or "catch-all"
        chunks.append(
            {
                "title": f"Rule: {rule.name} ({rule.action_scope})",
                "content": (
                    f"Rule {rule.rule_key} (priority {rule.priority}): {rule.description} "
                    f"Conditions: {cond_text}. "
                    f"Outcome: {rule.outcome.decision}, include_shipping={rule.outcome.include_shipping}, "
                    f"refund_percent={rule.outcome.refund_percent}%, flat_deduction={rule.outcome.flat_deduction}. "
                    f"{rule.outcome.reason}"
                ),
                "chunk_type": "rule",
                "action_scope": rule.action_scope,
                "enforcement_status": (
                    "approval_fallback" if rule.outcome.decision == "require_approval" else "enforced"
                ),
                "linked_rule_keys": [rule.rule_key],
            }
        )

    return chunks


def build_chunk_vectors(chunks: list[dict[str, Any]]) -> list[dict[str, float]]:
    """Compute normalized TF-IDF vectors for metadata-tagged chunks."""
    tokenized = [tokenize(f"{c['title']} {c['content']}") for c in chunks]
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
        vectors.append(_l2_normalize_sparse(raw_weights))
    return vectors


def index_policy_chunks(
    conn: sqlite3.Connection,
    version_id: int,
    raw_document: str,
    settings: PolicySettings,
    rules: list[PolicyRule],
    clauses: list[PolicyClauseRecord] | None = None,
    embedding_provider: BaseEmbeddingProvider | None = None,
) -> int:
    """Replace and store hybrid TF-IDF + metadata chunks for a policy version in SQLite."""
    conn.execute("DELETE FROM policy_chunks WHERE version_id = ?", (version_id,))
    chunks = chunk_policy_content(raw_document, settings, rules, clauses=clauses)
    vectors = build_chunk_vectors(chunks)
    embedder = embedding_provider or NullDenseEmbeddingProvider()

    for idx, (chunk, vec) in enumerate(zip(chunks, vectors)):
        dense = embedder.embed(f"{chunk['title']}\n{chunk['content']}")
        conn.execute(
            """
            INSERT INTO policy_chunks (
                version_id, chunk_index, title, content, tfidf_vector_json,
                chunk_type, action_scope, enforcement_status, linked_rule_keys_json, dense_vector_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version_id,
                idx,
                chunk["title"],
                chunk["content"],
                json.dumps(vec),
                chunk["chunk_type"],
                chunk["action_scope"],
                chunk["enforcement_status"],
                json.dumps(chunk["linked_rule_keys"]),
                json.dumps(dense),
            ),
        )
    return len(chunks)


def _rank_hybrid_documents(
    docs: list[dict[str, Any]],
    query: str,
    top_k: int,
    embedding_provider: BaseEmbeddingProvider | None = None,
) -> list[dict[str, Any]]:
    """Score a set of in-memory or DB documents with TF-IDF and optional dense RRF fusion."""
    if not docs:
        return []

    query_tokens = tokenize(query)
    q_tf = Counter(query_tokens)
    q_sparse = _l2_normalize_sparse({term: 1.0 + math.log(cnt) for term, cnt in q_tf.items()})

    embedder = embedding_provider or NullDenseEmbeddingProvider()
    q_dense = embedder.embed(query)

    sparse_scored: list[tuple[int, float]] = []
    dense_scored: list[tuple[int, float]] = []

    for idx, doc in enumerate(docs):
        sparse_vec = doc["tfidf_vector"]
        s_score = sum(q_sparse[t] * sparse_vec.get(t, 0.0) for t in q_sparse) if q_sparse else 0.0
        sparse_scored.append((idx, s_score))

        dense_vec = doc.get("dense_vector") or []
        d_score = _cosine_dense(q_dense, dense_vec) if q_dense and dense_vec else 0.0
        dense_scored.append((idx, d_score))

    sparse_order = [idx for idx, _ in sorted(sparse_scored, key=lambda x: x[1], reverse=True)]
    dense_order = [idx for idx, _ in sorted(dense_scored, key=lambda x: x[1], reverse=True)]

    sparse_map = dict(sparse_scored)
    dense_map = dict(dense_scored)
    has_dense = any(v > 0 for _, v in dense_scored)

    results: list[dict[str, Any]] = []
    for idx, doc in enumerate(docs):
        s_val = sparse_map[idx]
        d_val = dense_map[idx]
        if has_dense:
            s_rank = sparse_order.index(idx) + 1
            d_rank = dense_order.index(idx) + 1
            score = round((1.0 / (60 + s_rank)) + (1.0 / (60 + d_rank)), 5)
        else:
            score = round(s_val, 4)
        results.append({**doc["payload"], "score": score, "_raw_sparse": s_val, "_raw_dense": d_val})

    results.sort(key=lambda item: item["score"], reverse=True)
    positive = [r for r in results if r["_raw_sparse"] > 0 or r["_raw_dense"] > 0]
    chosen = (positive or results)[:top_k]
    for item in chosen:
        item.pop("_raw_sparse", None)
        item.pop("_raw_dense", None)
    return chosen


def search_policy_chunks(
    conn: sqlite3.Connection,
    version_id: int,
    query: str,
    scope: str | None = None,
    top_k: int = 4,
    embedding_provider: BaseEmbeddingProvider | None = None,
) -> list[dict[str, Any]]:
    """Hybrid metadata-filtered search over active policy_chunks in SQLite."""
    sql = """
        SELECT chunk_index, title, content, tfidf_vector_json, chunk_type,
               action_scope, enforcement_status, linked_rule_keys_json, dense_vector_json
        FROM policy_chunks
        WHERE version_id = ?
    """
    params: list[Any] = [version_id]
    if scope and scope in ("cancel", "refund_eligibility", "refund_approval_gate", "general"):
        sql += " AND action_scope IN (?, 'general')"
        params.append(scope)
    sql += " ORDER BY chunk_index"

    rows = conn.execute(sql, tuple(params)).fetchall()
    if not rows:
        return []

    docs = [
        {
            "tfidf_vector": json.loads(r["tfidf_vector_json"]),
            "dense_vector": json.loads(r["dense_vector_json"]) if r["dense_vector_json"] else [],
            "payload": {
                "title": r["title"],
                "content": r["content"],
                "chunk_type": r["chunk_type"],
                "action_scope": r["action_scope"],
                "enforcement_status": r["enforcement_status"],
                "linked_rule_keys": json.loads(r["linked_rule_keys_json"] or "[]"),
            },
        }
        for r in rows
    ]
    return _rank_hybrid_documents(docs, query=query, top_k=top_k, embedding_provider=embedding_provider)


def search_capabilities_index(query: str, top_k: int = 6) -> list[dict[str, Any]]:
    """Vector-like search across supported fields, operators, and outcomes."""
    raw_items: list[dict[str, Any]] = []
    for f in SUPPORTED_FIELDS:
        raw_items.append(
            {
                "title": f"Field: {f.path} ({f.value_type})",
                "content": f"{f.path} {f.value_type} {f.description}",
                "kind": "field",
                "identifier": f.path,
            }
        )
    for op in SUPPORTED_OPERATORS:
        raw_items.append(
            {
                "title": f"Operator: {op.name}",
                "content": f"{op.name} {op.description}",
                "kind": "operator",
                "identifier": op.name,
            }
        )
    for out in SUPPORTED_OUTCOMES:
        raw_items.append(
            {
                "title": f"Outcome: {out.decision}",
                "content": f"{out.decision} {out.description} tool={out.tool_name} modifiers={','.join(out.modifiers)}",
                "kind": "outcome",
                "identifier": out.decision,
            }
        )

    vectors = build_chunk_vectors(raw_items)
    docs = [
        {"tfidf_vector": vec, "dense_vector": [], "payload": item}
        for item, vec in zip(raw_items, vectors)
    ]
    return _rank_hybrid_documents(docs, query=query, top_k=top_k)


def search_extension_recipes_index(query: str, top_k: int = 3) -> list[dict[str, Any]]:
    """Vector-like search over known developer extension recipes for unsupported concepts."""
    catalog = load_extension_catalog()
    if not catalog:
        return []
    raw_items = [
        {
            "title": entry["title"],
            "content": f"{entry['title']} {entry.get('keywords', '')} {entry.get('recommended_extension', '')}",
            "key": entry["key"],
            "gap_category": entry["gap_category"],
            "missing_primitives": entry.get("missing_primitives", []),
            "recommended_extension": entry.get("recommended_extension", ""),
        }
        for entry in catalog
    ]
    vectors = build_chunk_vectors(raw_items)
    docs = [
        {"tfidf_vector": vec, "dense_vector": [], "payload": item}
        for item, vec in zip(raw_items, vectors)
    ]
    return _rank_hybrid_documents(docs, query=query, top_k=top_k)
