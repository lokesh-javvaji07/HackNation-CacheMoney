"""Answer Synthesis Agent: LLM generates short answer from RAG context."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..types import AnalysisRequest, AnswerResult, RiskAssessment


def run_answer_synthesis_agent(
    request: "AnalysisRequest",
    answer: "AnswerResult",
    retrieval_results: list,
    risk: "RiskAssessment",
    llm_usage: dict[str, int],
    llm_adjudicator,
) -> dict | None:
    """Run Answer Synthesis Agent. Returns {'answer_summary': {...}} or None."""
    if answer.status != "answered":
        return None
    if not llm_adjudicator.is_available() or not llm_adjudicator.enable_answer_agent:
        return None
    if llm_usage["calls"] >= llm_usage["budget"]:
        return None
    if not retrieval_results:
        return None

    context_snippets: list[dict] = []
    for item in retrieval_results[:5]:
        context_snippets.append({
            "source_id": item.doc.source_id,
            "source_type": item.doc.source_type,
            "title": item.doc.title,
            "text": (item.doc.body or "")[:500],
        })
    if not context_snippets:
        return None

    llm_usage["calls"] += 1
    raw = llm_adjudicator.synthesize_answer(
        question_text=request.question_text,
        context_snippets=context_snippets,
        risk_decision=risk.decision,
    )
    if not raw:
        return None
    return {"answer_summary": raw}
