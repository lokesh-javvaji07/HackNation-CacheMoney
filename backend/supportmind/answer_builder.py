"""Answer building from retrieval results, risk, and source hint."""

from __future__ import annotations

import math
from typing import Any

from .text_utils import normalize_space
from .types import (
    AnswerOption,
    AnswerResult,
    Citation,
    KnowledgeDocument,
    RiskAssessment,
)


# Max length for citation details: send full KB/script (cap for very large docs).
CITATION_DETAILS_MAX_LEN = 50_000


def _citation_details(doc: KnowledgeDocument, max_len: int = CITATION_DETAILS_MAX_LEN) -> str:
    """Build details string for a citation: resolution (ticket), purpose + script text (script), or full KB (KB)."""
    meta = doc.metadata or {}
    text = (doc.body or "").strip()
    if doc.source_type == "TICKET_RESOLUTION":
        resolution = (meta.get("resolution") or "").strip()
        content = resolution if resolution else text
        return normalize_space(content)[:max_len] if content else ""
    if doc.source_type == "SCRIPT":
        purpose = (meta.get("purpose") or "").strip()
        script_text = normalize_space(text)[:max_len] if text else ""
        parts = []
        if purpose:
            parts.append(f"Script purpose:\n{purpose}")
        if script_text:
            parts.append(f"Script text:\n{script_text}")
        return "\n\n".join(parts) if parts else ""
    if doc.source_type == "KB":
        return normalize_space(text)[:max_len] if text else ""
    return ""


def _citations(results: list, knowledge_index: Any) -> list[Citation]:
    """Build citations showing only KB or SCRIPT; resolve tickets to their linked script/KB."""
    citations: list[Citation] = []
    seen: set[tuple[str, str]] = set()
    docs_by_key = {(d.source_type, d.source_id): d for d in knowledge_index.docs}

    for item in results[:10]:
        doc = item.doc
        score = round(item.score, 3)
        if doc.source_type in ("KB", "SCRIPT"):
            key = (doc.source_type, doc.source_id)
            if key not in seen:
                seen.add(key)
                details = _citation_details(doc)
                citations.append(
                    Citation(
                        source_id=doc.source_id,
                        source_type=doc.source_type,
                        title=doc.title,
                        score=score,
                        details=details,
                    )
                )
        elif doc.source_type == "TICKET_RESOLUTION":
            meta = doc.metadata or {}
            script_id = (meta.get("script_id") or "").strip()
            kb_id = (meta.get("kb_article_id") or "").strip()
            gen_kb_id = (meta.get("generated_kb_article_id") or "").strip()
            for stype, sid in [("SCRIPT", script_id), ("KB", kb_id), ("KB", gen_kb_id)]:
                if not sid:
                    continue
                key = (stype, sid)
                if key in seen:
                    continue
                linked = docs_by_key.get(key)
                if linked is None:
                    continue
                seen.add(key)
                details = _citation_details(linked)
                citations.append(
                    Citation(
                        source_id=linked.source_id,
                        source_type=linked.source_type,
                        title=linked.title,
                        score=score,
                        details=details,
                    )
                )
        if len(citations) >= 5:
            break
    return citations[:5]


def _compose_answer_text(doc: KnowledgeDocument, options: list[AnswerOption]) -> str:
    if len(options) > 1:
        option_summary = "; ".join(
            f"{item.source_type}:{item.source_id} ({item.score:.3f})" for item in options
        )
        return normalize_space(
            "Multiple similar-confidence resources were found. "
            f"Present all options for analyst selection: {option_summary}."
        )
    if doc.source_type == "SCRIPT":
        purpose = doc.metadata.get("purpose", "")
        inputs = doc.metadata.get("inputs", "")
        text = (
            f"Use script {doc.source_id} ({doc.title}) as the approved Tier 3 path. "
            f"Purpose: {purpose}. Required inputs: {inputs}. "
            "Run under change-control policy and verify post-execution outcome before closure."
        )
        return normalize_space(text)
    if doc.source_type == "TICKET_RESOLUTION":
        snippet = normalize_space(doc.body)[:600]
        return normalize_space(
            f"Use ticket resolution {doc.source_id} ({doc.title}) as reference guidance. Summary: {snippet}"
        )
    snippet = normalize_space(doc.body)[:600]
    return normalize_space(
        f"Use knowledge article {doc.source_id} ({doc.title}). Summary: {snippet}"
    )


def answer_path_view(answer: AnswerResult) -> dict[str, Any]:
    """Build path comparison view for an answer (pure RAG)."""
    top_source_id = ""
    top_source_type = ""
    if answer.options:
        top_source_id = answer.options[0].source_id
        top_source_type = answer.options[0].source_type
    elif answer.citations:
        top_source_id = answer.citations[0].source_id
        top_source_type = answer.citations[0].source_type
    return {
        "status": answer.status,
        "confidence": round(float(answer.confidence), 3),
        "selection_mode": answer.selection_mode,
        "top_source_id": top_source_id,
        "top_source_type": top_source_type,
        "option_count": len(answer.options),
        "ambiguity_reason": answer.ambiguity_reason or "",
    }


class AnswerBuilder:
    """Builds AnswerResult from retrieval results, risk, and context."""

    def __init__(
        self,
        knowledge_index: Any,
        learning_engine: Any,
        script_resolver: Any,
        similar_score_delta: float = 0.03,
    ) -> None:
        self.knowledge_index = knowledge_index
        self.learning_engine = learning_engine
        self.script_resolver = script_resolver
        self.similar_score_delta = max(0.0, similar_score_delta)

    def build_answer(
        self,
        retrieval_results: list,
        risk: RiskAssessment,
        query: str,
        module: str,
        category: str,
        source_hint: str | None,
    ) -> AnswerResult:
        options, selection_mode, ambiguity_reason = self._answer_options(
            results=retrieval_results,
            query=query,
            module=module,
            category=category,
            source_hint=source_hint,
        )

        if risk.decision == "block":
            return AnswerResult(
                status="blocked",
                text=(
                    "Response blocked due to high-severity compliance risk. "
                    "Escalate to compliance review before any customer guidance."
                ),
                confidence=0.0,
                citations=[],
                options=[],
                selection_mode="single",
                ambiguity_reason=None,
            )

        top = retrieval_results[0] if retrieval_results else None
        confidence = top.score if top else 0.0

        if risk.decision == "escalate":
            return AnswerResult(
                status="escalate",
                text=(
                    "Potential risk detected. Route to reviewer before releasing guidance. "
                    "Supporting references are included for analyst review."
                ),
                confidence=round(confidence, 3),
                citations=_citations(retrieval_results, self.knowledge_index),
                options=options,
                selection_mode=selection_mode,
                ambiguity_reason=ambiguity_reason,
            )

        create_learning, _ = self.learning_engine.should_create_event(retrieval_results)
        if create_learning:
            return AnswerResult(
                status="escalate",
                text=(
                    "No high-confidence grounded answer was found in approved knowledge. "
                    "Escalate and trigger knowledge review."
                ),
                confidence=round(confidence, 3),
                citations=_citations(retrieval_results, self.knowledge_index),
                options=options,
                selection_mode=selection_mode,
                ambiguity_reason=ambiguity_reason,
            )

        if source_hint == "SCRIPT" and selection_mode == "shortlist":
            return AnswerResult(
                status="escalate",
                text=(
                    "Multiple script candidates remain viable after deterministic checks. "
                    "Use shortlist with reason codes and confidence bands for final analyst selection."
                ),
                confidence=round(confidence, 3),
                citations=_citations(retrieval_results, self.knowledge_index),
                options=options,
                selection_mode=selection_mode,
                ambiguity_reason=ambiguity_reason
                or "Script candidates are close in deterministic score.",
            )

        assert top is not None
        response_text = _compose_answer_text(top.doc, options)
        return AnswerResult(
            status="answered",
            text=response_text,
            confidence=round(confidence, 3),
            citations=_citations(retrieval_results, self.knowledge_index),
            options=options,
            selection_mode=selection_mode,
            ambiguity_reason=ambiguity_reason,
        )

    def _answer_options(
        self,
        results: list,
        query: str,
        module: str,
        category: str,
        source_hint: str | None,
    ) -> tuple[list[AnswerOption], str, str | None]:
        if not results:
            return [], "single", None

        if source_hint == "SCRIPT":
            script_candidates = [item for item in results if item.doc.source_type == "SCRIPT"]
            resolution = self.script_resolver.resolve(
                query_text=query,
                script_candidates=script_candidates,
                module=module,
                category=category,
            )
            script_options: list[AnswerOption] = []
            for option in resolution.options:
                script_options.append(
                    AnswerOption(
                        source_id=option.source_id,
                        source_type="SCRIPT",
                        title=option.title,
                        score=round(option.deterministic_score / 100.0, 3),
                        reason=option.reason,
                        reason_codes=option.reason_codes,
                        confidence_band=option.confidence_band,
                    )
                )
            if script_options:
                selection_mode = "shortlist" if resolution.ambiguous else "single"
                if (
                    resolution.ambiguous
                    and len(script_options) < 3
                    and not resolution.hard_constraints_active
                ):
                    fallback = self._fallback_script_options(
                        existing_ids={item.source_id for item in script_options},
                        module=module,
                        category=category,
                        limit=3 - len(script_options),
                    )
                    script_options.extend(fallback)
                if not resolution.ambiguous:
                    script_options = script_options[:1]
                return script_options, selection_mode, resolution.ambiguity_reason

        top_score = results[0].score
        lower_bound = max(0.0, top_score - self.similar_score_delta)
        selected = [item for item in results if item.score >= lower_bound][:5]
        options: list[AnswerOption] = []
        for item in selected:
            options.append(
                AnswerOption(
                    source_id=item.doc.source_id,
                    source_type=item.doc.source_type,
                    title=item.doc.title,
                    score=round(item.score, 3),
                    reason=self._option_reason(item),
                    reason_codes=["RETRIEVAL_SCORE", "TERM_MATCH"],
                    confidence_band=self._confidence_band(item.score),
                )
            )
        selection_mode = "shortlist" if len(options) > 1 else "single"
        return options, selection_mode, None

    @staticmethod
    def _option_reason(result: Any) -> str:
        terms = ", ".join(result.matched_terms[:5]) if result.matched_terms else "semantic similarity"
        module = result.doc.module or "N/A"
        category = result.doc.category or "N/A"
        return f"Matched terms: {terms}. Module: {module}. Category: {category}."

    @staticmethod
    def _confidence_band(score: float) -> str:
        if score >= 0.8:
            return "High"
        if score >= 0.6:
            return "Medium"
        return "Low"

    def _fallback_script_options(
        self,
        existing_ids: set[str],
        module: str,
        category: str,
        limit: int,
    ) -> list[AnswerOption]:
        if limit <= 0:
            return []
        scored: list[tuple[float, AnswerOption]] = []
        for doc in self.knowledge_index.docs:
            if doc.source_type != "SCRIPT":
                continue
            if doc.source_id in existing_ids:
                continue
            usage_count = int(doc.metadata.get("usage_count", 0) or 0)
            context_usage_count = int(doc.metadata.get("context_usage_count", 0) or 0)
            score = 0.25
            reason_codes = ["FALLBACK_USAGE_PRIOR"]
            if module and doc.module and module.lower() == doc.module.lower():
                score += 0.20
                reason_codes.append("MODULE_EXACT_MATCH")
            if category and doc.category and category.lower() == doc.category.lower():
                score += 0.20
                reason_codes.append("CATEGORY_EXACT_MATCH")
            if context_usage_count > 0:
                score += min(0.20, 0.04 * math.log1p(context_usage_count))
                reason_codes.append("CONTEXT_USAGE_PRIOR")
            elif usage_count > 0:
                score += min(0.15, 0.03 * math.log1p(usage_count))
                reason_codes.append("GLOBAL_USAGE_PRIOR")
            score = max(0.0, min(1.0, score))
            reason = (
                f"fallback deterministic prior; module={doc.module or 'N/A'}; "
                f"category={doc.category or 'N/A'}; usage={usage_count}"
            )
            option = AnswerOption(
                source_id=doc.source_id,
                source_type="SCRIPT",
                title=doc.title,
                score=round(score, 3),
                reason=reason,
                reason_codes=reason_codes,
                confidence_band=self._confidence_band(score),
            )
            scored.append((score, option))
        scored.sort(key=lambda item: (item[0], item[1].source_id), reverse=True)
        return [option for _, option in scored[:limit]]
