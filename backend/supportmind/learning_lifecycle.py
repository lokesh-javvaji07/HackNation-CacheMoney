"""Learning event lifecycle helpers: view, publish, audit, non-actionable checks."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from .text_utils import normalize_space
from .types import KnowledgeDocument

NON_ACTIONABLE_NOTE_MARKERS = (
    "gibberish",
    "irrelevant",
    "irrevalent",
    "nonsense",
    "random text",
    "unclear intent",
    "invalid query",
    "spam",
    "not a real issue",
)


def event_public_view(event: dict[str, Any]) -> dict[str, Any]:
    """Return a public view of a learning event."""
    keys = [
        "event_id",
        "status",
        "created_at_utc",
        "reason",
        "question_text",
        "module",
        "category",
        "proposed_kb_article_id",
        "draft_title",
        "draft_body",
        "draft_summary",
        "resolution",
        "conversation_summary",
        "published_kb_article_id",
        "reviewed_by",
        "reviewed_at_utc",
        "published_by",
        "published_at_utc",
    ]
    return {key: event.get(key, "") for key in keys}


def text_has_non_actionable_marker(text: str) -> bool:
    normalized = normalize_space(text).lower()
    if not normalized:
        return False
    return any(marker in normalized for marker in NON_ACTIONABLE_NOTE_MARKERS)


def looks_like_gibberish_question(text: str) -> bool:
    normalized = normalize_space(text).lower()
    if not normalized:
        return True
    token = "".join(ch for ch in normalized if ch.isalpha())
    if not token:
        return False
    if " " not in normalized and len(token) >= 6:
        return True
    return False


def is_event_non_actionable(
    event: dict | None,
    *,
    get_event: Any = None,
) -> bool:
    """Check if event is marked or inferred as non-actionable."""
    if not event:
        return False
    review_notes = str(event.get("review_notes", "") or "")
    reason = str(event.get("reason", "") or "")
    question_text = str(event.get("question_text", "") or "")
    if text_has_non_actionable_marker(review_notes):
        return True
    if text_has_non_actionable_marker(reason):
        return True
    if looks_like_gibberish_question(question_text):
        return True
    return False


def get_published_doc_for_event(
    event: dict[str, Any],
    published_kb_docs: dict[str, KnowledgeDocument],
    learning_store: Any,
    *,
    is_non_actionable: Any,
) -> KnowledgeDocument | None:
    """Resolve published KB document for a learning event."""
    if is_non_actionable(event):
        return None
    event_id = str(event.get("event_id", "")).strip()
    kb_id = str(event.get("published_kb_article_id", "")).strip()
    if not kb_id:
        kb_id = str(event.get("proposed_kb_article_id", "")).strip()
    if kb_id and kb_id in published_kb_docs:
        return published_kb_docs[kb_id]
    if event_id:
        for doc in published_kb_docs.values():
            source_event = str((doc.metadata or {}).get("learning_event_id", "")).strip()
            if source_event and source_event == event_id:
                return doc
    return None


def is_published_doc_suppressed(
    doc: KnowledgeDocument,
    learning_store: Any,
    *,
    is_non_actionable: Any,
) -> bool:
    """Check if a published doc should be suppressed (source event non-actionable)."""
    event_id = str((doc.metadata or {}).get("learning_event_id", "")).strip()
    if not event_id:
        return False
    event = learning_store.get_event(event_id)
    if not event:
        return False
    return is_non_actionable(event)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def append_audit(
    learning_store: Any,
    event_id: str,
    action: str,
    actor: str,
    details: dict[str, Any],
) -> None:
    """Append an audit record."""
    learning_store.append_audit({
        "audit_id": f"AUD-{uuid4().hex[:10].upper()}",
        "event_id": event_id,
        "action": action,
        "actor": actor,
        "details": deepcopy(details),
        "timestamp_utc": utc_now(),
    })


def map_dataset_event_status(value: str) -> str:
    """Map dataset Final_Status to internal status."""
    v = (value or "").strip().lower()
    if v in {"approved", "approve", "published", "publish"}:
        return "Approved"
    if v in {"rejected", "reject"}:
        return "Rejected"
    if v in {"needs_revision", "needs revision", "revise"}:
        return "NeedsRevision"
    return "PendingReview"


def normalize_lineage_source_type(value: str) -> str:
    v = (value or "").strip().upper()
    if v in {"LEARNING_EVENT", "LEARNING EVENT", "EVENT"}:
        return "LEARNING_EVENT"
    if v in {"IMPORT", "MANUAL"}:
        return v
    return "LEARNING_EVENT"


def stable_lineage_id(seed: str) -> str:
    import hashlib
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest().upper()[:10]
    return f"LIN-IMP-{digest}"
