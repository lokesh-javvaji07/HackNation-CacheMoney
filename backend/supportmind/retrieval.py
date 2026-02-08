from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

from .text_utils import cosine_like_overlap, term_frequencies, tokenize
from .types import KnowledgeDocument, RetrievalResult

VALID_SOURCE_HINTS = {"SCRIPT", "KB", "TICKET_RESOLUTION"}
SCRIPT_INTENT_TERMS = (
    "tier 3",
    "script",
    "runbook",
    "sql",
    "process should support run",
    "remediation script",
)
KB_INTENT_TERMS = (
    "knowledge article",
    "kb article",
    "kb",
    "documentation",
    "knowledge base",
)
TICKET_INTENT_TERMS = (
    "similar case",
    "similar cases",
    "ticket resolution",
    "previous case",
    "what was the resolution",
    "case history",
)
PLACEHOLDER_PATTERN = re.compile(r"<([A-Z0-9_]+)>")
SCRIPT_SIGNAL_STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "that",
    "this",
    "what",
    "where",
    "when",
    "how",
    "issue",
    "problem",
    "error",
    "support",
    "customer",
    "case",
    "workflow",
    "data",
    "backend",
    "module",
    "category",
    "propertysuite",
    "affordable",
    "script",
    "tier",
    "run",
    "process",
    "apply",
    "correct",
    "repair",
    "resolve",
    "resolution",
    "observed",
    "message",
}


class KnowledgeIndex:
    def __init__(self, docs: list[KnowledgeDocument]) -> None:
        self.docs = docs
        self.doc_terms: dict[str, Counter[str]] = {}
        self.idf: dict[str, float] = {}
        self.script_profiles: dict[str, dict[str, object]] = {}
        self._build()

    def _build(self) -> None:
        document_frequency: dict[str, int] = defaultdict(int)

        for doc in self.docs:
            parts = [doc.title, doc.body, doc.module, doc.category]
            if doc.source_type == "KB" and (doc.metadata or {}).get("origin") == "LEARNING_EVENT":
                meta = doc.metadata or {}
                canonical = (meta.get("canonical_question") or "").strip()
                if canonical:
                    parts.append(canonical)
                conv_summary = (meta.get("conversation_summary") or "").strip()
                if conv_summary:
                    parts.append(conv_summary)
                resolution = (meta.get("resolution") or "").strip()
                if resolution:
                    parts.append(resolution)
            text = " ".join(parts)
            terms = term_frequencies(tokenize(text))
            self.doc_terms[doc.source_id] = terms
            if doc.source_type == "SCRIPT":
                inputs = str(doc.metadata.get("inputs", ""))
                purpose = str(doc.metadata.get("purpose", ""))
                script_text = " ".join([doc.title, doc.module, doc.category, inputs, purpose, doc.body[:800]])
                self.script_profiles[doc.source_id] = {
                    "placeholders": extract_placeholders(inputs + " " + doc.body),
                    "signal_terms": script_signal_terms(script_text),
                    "usage_count": int(doc.metadata.get("usage_count", 0) or 0),
                    "context_usage_count": int(doc.metadata.get("context_usage_count", 0) or 0),
                }

            for term in terms.keys():
                document_frequency[term] += 1

        doc_count = max(1, len(self.docs))
        self.idf = {
            term: math.log((doc_count + 1) / (df + 1)) + 1.0
            for term, df in document_frequency.items()
        }

    def search(
        self,
        query: str,
        module: str = "",
        category: str = "",
        top_k: int = 5,
        source_hint: str | None = None,
        preferred_source_ids: dict[str, str] | None = None,
        diversify: bool = True,
    ) -> list[RetrievalResult]:
        query_counter = term_frequencies(tokenize(query))
        scored: list[RetrievalResult] = []
        query_lower = (query or "").lower()
        normalized_hint = canonical_source_hint(source_hint) or infer_source_hint(query)
        anchors = {
            key: (value or "").strip()
            for key, value in (preferred_source_ids or {}).items()
            if (value or "").strip()
        }

        for doc in self.docs:
            base_score = cosine_like_overlap(
                query_terms=query_counter,
                doc_terms=self.doc_terms.get(doc.source_id, Counter()),
                idf=self.idf,
            )

            if base_score <= 0.0:
                continue

            score = base_score
            score += self._structured_bonus(doc, module, category, normalized_hint)
            score += self._intent_bonus(doc.source_type, normalized_hint)
            score += self._query_signal_bonus(doc.source_type, query_lower)
            score += self._anchor_bonus(
                doc=doc,
                anchors=anchors,
                source_hint=normalized_hint,
            )
            score += self._same_question_bonus(doc, query_counter)
            score = max(0.0, min(1.0, score))

            matched_terms = sorted(
                set(query_counter.keys()).intersection(self.doc_terms.get(doc.source_id, Counter()).keys())
            )
            scored.append(RetrievalResult(doc=doc, score=score, matched_terms=matched_terms[:20]))

        scored.sort(key=lambda item: item.score, reverse=True)
        if normalized_hint == "SCRIPT":
            scored = self._apply_script_disambiguation(scored, query=query)
        scored = self._rerank_for_hint(scored, normalized_hint)
        if diversify:
            scored = self._diversify(scored, top_k=top_k)
        return scored[:top_k]

    @staticmethod
    def _anchor_bonus(
        doc: KnowledgeDocument,
        anchors: dict[str, str],
        source_hint: str | None,
    ) -> float:
        if not anchors:
            return 0.0

        expected_id = anchors.get(doc.source_type, "")
        if not expected_id:
            return 0.0

        if doc.source_id == expected_id:
            return 0.35 if source_hint == doc.source_type else 0.25

        # Mild penalty for same-source alternatives when case context already points to a source ID.
        if source_hint == doc.source_type:
            return -0.05
        return -0.02

    @staticmethod
    def _same_question_bonus(doc: KnowledgeDocument, query_counter: Counter[str]) -> float:
        """Boost score to 1.0 when this doc came from a learning event and the query matches title or canonical question."""
        if (doc.metadata or {}).get("origin") != "LEARNING_EVENT":
            return 0.0
        query_terms = set(query_counter.keys())
        if not query_terms:
            return 0.0

        def _terms(s: str) -> set:
            return set(term_frequencies(tokenize((s or "").strip())).keys())

        def _is_same_question(phrase_terms: set, phrase_len: int) -> bool:
            if not phrase_terms:
                return False
            return query_terms <= phrase_terms and phrase_len <= max(10, 2 * len(query_terms))

        title_terms = _terms(doc.title or "")
        if _is_same_question(title_terms, len(title_terms)):
            return 0.35
        canonical = (doc.metadata or {}).get("canonical_question", "") or ""
        canonical_terms = _terms(canonical)
        if _is_same_question(canonical_terms, len(canonical_terms)):
            return 0.35
        return 0.0

    @staticmethod
    def _structured_bonus(
        doc: KnowledgeDocument,
        module: str,
        category: str,
        source_hint: str | None,
    ) -> float:
        bonus = 0.0
        module_match = bool(module and doc.module and module.lower() == doc.module.lower())
        category_match = bool(category and doc.category and category.lower() == doc.category.lower())
        script_focused = doc.source_type == "SCRIPT" and source_hint == "SCRIPT"

        if module_match:
            bonus += 0.12 if script_focused else 0.07
        if category_match:
            bonus += 0.10 if script_focused else 0.05
        return bonus

    @staticmethod
    def _intent_bonus(source_type: str, source_hint: str | None) -> float:
        if not source_hint:
            return 0.0
        if source_type == source_hint:
            return 0.14

        if source_hint == "SCRIPT" and source_type == "KB":
            return -0.08
        if source_hint == "SCRIPT" and source_type == "TICKET_RESOLUTION":
            return -0.04
        if source_hint == "KB" and source_type == "SCRIPT":
            return -0.04
        if source_hint == "TICKET_RESOLUTION" and source_type != "TICKET_RESOLUTION":
            return -0.06
        return 0.0

    @staticmethod
    def _query_signal_bonus(source_type: str, query_lower: str) -> float:
        bonus = 0.0
        has_script_signal = any(term in query_lower for term in SCRIPT_INTENT_TERMS)
        has_kb_signal = any(term in query_lower for term in KB_INTENT_TERMS)
        has_ticket_signal = any(term in query_lower for term in TICKET_INTENT_TERMS)

        if has_script_signal:
            if source_type == "SCRIPT":
                bonus += 0.08
            elif source_type == "KB":
                bonus -= 0.04

        if has_kb_signal:
            if source_type == "KB":
                bonus += 0.06
            elif source_type == "SCRIPT":
                bonus -= 0.03

        if has_ticket_signal:
            if source_type == "TICKET_RESOLUTION":
                bonus += 0.09
            elif source_type == "KB":
                bonus -= 0.03

        return bonus

    def _apply_script_disambiguation(
        self,
        scored: list[RetrievalResult],
        query: str,
    ) -> list[RetrievalResult]:
        if not scored:
            return scored

        query_placeholders = extract_placeholders(query)
        query_terms = script_signal_terms(query)
        adjusted: list[RetrievalResult] = []

        for item in scored:
            if item.doc.source_type != "SCRIPT":
                adjusted.append(item)
                continue

            profile = self.script_profiles.get(item.doc.source_id, {})
            placeholders = profile.get("placeholders", set())
            signal_terms = profile.get("signal_terms", set())
            usage_count = int(profile.get("usage_count", 0) or 0)
            context_usage_count = int(profile.get("context_usage_count", 0) or 0)

            bonus = 0.0

            if query_placeholders:
                overlap = query_placeholders.intersection(placeholders)
                if overlap:
                    bonus += min(0.20, 0.05 * len(overlap))
                else:
                    bonus -= 0.03

            if query_terms:
                overlap_terms = query_terms.intersection(signal_terms)
                if overlap_terms:
                    bonus += min(0.10, 0.02 * len(overlap_terms))

            if context_usage_count > 0:
                bonus += min(0.07, 0.02 * math.log1p(context_usage_count))
            elif usage_count > 0:
                bonus += min(0.04, 0.01 * math.log1p(usage_count))

            adjusted_score = max(0.0, min(1.0, item.score + bonus))
            adjusted.append(
                RetrievalResult(
                    doc=item.doc,
                    score=adjusted_score,
                    matched_terms=item.matched_terms,
                )
            )

        adjusted.sort(key=lambda item: item.score, reverse=True)
        return adjusted

    @staticmethod
    def _rerank_for_hint(
        scored: list[RetrievalResult],
        source_hint: str | None,
    ) -> list[RetrievalResult]:
        if not scored or not source_hint:
            return scored
        if scored[0].doc.source_type == source_hint:
            return scored

        best_idx = -1
        for idx, item in enumerate(scored):
            if item.doc.source_type == source_hint:
                best_idx = idx
                break

        if best_idx < 0:
            return scored

        leader = scored[0]
        candidate = scored[best_idx]
        promote_margin = 0.08 if source_hint == "SCRIPT" else 0.05
        if candidate.score + promote_margin >= leader.score:
            return [candidate] + scored[:best_idx] + scored[best_idx + 1 :]
        return scored

    @staticmethod
    def _diversify(scored: list[RetrievalResult], top_k: int) -> list[RetrievalResult]:
        if top_k <= 1:
            return scored[:top_k]

        selected: list[RetrievalResult] = []
        overflow: list[RetrievalResult] = []
        seen_groups: set[str] = set()

        for item in scored:
            key = f"{item.doc.source_type}:{title_signature(item.doc.title)}"
            if key not in seen_groups:
                selected.append(item)
                seen_groups.add(key)
            else:
                overflow.append(item)
            if len(selected) >= top_k:
                return selected

        for item in overflow:
            selected.append(item)
            if len(selected) >= top_k:
                break

        return selected


def canonical_source_hint(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().upper()
    return normalized if normalized in VALID_SOURCE_HINTS else None


def infer_source_hint(query: str) -> str | None:
    text = (query or "").lower()
    votes = {
        "SCRIPT": sum(1 for term in SCRIPT_INTENT_TERMS if term in text),
        "KB": sum(1 for term in KB_INTENT_TERMS if term in text),
        "TICKET_RESOLUTION": sum(1 for term in TICKET_INTENT_TERMS if term in text),
    }

    ranked = sorted(votes.items(), key=lambda item: item[1], reverse=True)
    if not ranked or ranked[0][1] == 0:
        return None
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None
    return ranked[0][0]


def title_signature(value: str) -> str:
    text = (value or "").lower()
    text = re.sub(r"\s+", " ", text).strip()
    # Remove repetitive numeric noise to improve de-dup for synthetic variants.
    text = re.sub(r"\d+", "", text)
    return text[:120]


def extract_placeholders(value: str) -> set[str]:
    text = value or ""
    return {match.group(1).upper() for match in PLACEHOLDER_PATTERN.finditer(text)}


def script_signal_terms(value: str) -> set[str]:
    terms = set()
    for token in tokenize(value):
        if len(token) < 4:
            continue
        if token in SCRIPT_SIGNAL_STOPWORDS:
            continue
        if token.isdigit():
            continue
        terms.add(token)
    return terms


def build_knowledge_documents(
    knowledge_articles: list[dict[str, str]],
    scripts_master: list[dict[str, str]],
    tickets: list[dict[str, str]] | None = None,
    conversations: list[dict[str, str]] | None = None,
) -> list[KnowledgeDocument]:
    docs: list[KnowledgeDocument] = []
    ticket_rows = tickets or []
    conversation_rows = conversations or []
    usage_by_script: Counter[str] = Counter()
    usage_by_script_context: Counter[tuple[str, str, str]] = Counter()

    for row in ticket_rows:
        script_id = (row.get("Script_ID", "") or "").strip()
        if not script_id:
            continue
        usage_by_script[script_id] += 1
        usage_by_script_context[
            (
                script_id,
                (row.get("Module", "") or "").strip().lower(),
                (row.get("Category", "") or "").strip().lower(),
            )
        ] += 1

    for row in knowledge_articles:
        status = row.get("Status", "")
        if status and status.lower() != "active":
            continue

        doc = KnowledgeDocument(
            source_id=row.get("KB_Article_ID", ""),
            source_type="KB",
            title=row.get("Title", ""),
            body=(row.get("Body", "") or "")[:4000],
            module=row.get("Module", ""),
            category=row.get("Category", ""),
            status=status or "Active",
            metadata={
                "created_at": row.get("Created_At", ""),
                "updated_at": row.get("Updated_At", ""),
                "origin": row.get("Source_Type", ""),
            },
        )
        if doc.source_id:
            docs.append(doc)

    for row in scripts_master:
        script_id = (row.get("Script_ID", "") or "").strip()
        script_purpose = row.get("Script_Purpose", "") or ""
        script_inputs = row.get("Script_Inputs", "") or ""
        module = row.get("Module", "") or ""
        category = row.get("Category", "") or ""
        context_key = (script_id, module.strip().lower(), category.strip().lower())

        doc = KnowledgeDocument(
            source_id=script_id,
            source_type="SCRIPT",
            title=row.get("Script_Title", ""),
            body=(row.get("Script_Text_Sanitized", "") or "")[:4000],
            module=module,
            category=category,
            status="Active",
            metadata={
                "purpose": script_purpose,
                "inputs": script_inputs,
                "usage_count": usage_by_script.get(script_id, 0),
                "context_usage_count": usage_by_script_context.get(context_key, 0),
            },
        )
        if doc.source_id:
            docs.append(doc)

    conversation_by_ticket: dict[str, dict[str, str]] = {}

    for row in conversation_rows:
        ticket_number = row.get("Ticket_Number", "")
        if ticket_number and ticket_number not in conversation_by_ticket:
            conversation_by_ticket[ticket_number] = row

    for row in ticket_rows:
        ticket_number = row.get("Ticket_Number", "")
        if not ticket_number:
            continue

        linked_conversation = conversation_by_ticket.get(ticket_number, {})
        title = row.get("Subject", "") or f"Ticket resolution for {ticket_number}"
        body_parts = [
            row.get("Description", ""),
            row.get("Resolution", ""),
            row.get("Root_Cause", ""),
            linked_conversation.get("Issue_Summary", ""),
            linked_conversation.get("Transcript", ""),
        ]
        body = " ".join(part for part in body_parts if part).strip()
        if not body:
            continue

        resolution_text = (row.get("Resolution", "") or "").strip()
        doc = KnowledgeDocument(
            source_id=ticket_number,
            source_type="TICKET_RESOLUTION",
            title=title,
            body=body[:5000],
            module=row.get("Module", ""),
            category=row.get("Category", ""),
            status=row.get("Status", "") or "Closed",
            metadata={
                "resolution": resolution_text,
                "priority": row.get("Priority", ""),
                "tier": row.get("Tier", ""),
                "script_id": row.get("Script_ID", ""),
                "kb_article_id": row.get("KB_Article_ID", ""),
                "generated_kb_article_id": row.get("Generated_KB_Article_ID", ""),
            },
        )
        docs.append(doc)

    return docs
