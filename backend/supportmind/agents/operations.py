"""Operations Agent: LLM generates customer response, reviewer summary, coaching note."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..logging_utils import log_event

if TYPE_CHECKING:
    from ..types import AnalysisRequest, AnswerResult, RiskAssessment


def run_operations_agent(
    request: "AnalysisRequest",
    answer: "AnswerResult",
    risk: "RiskAssessment",
    qa,
    llm_usage: dict[str, int],
    llm_adjudicator,
    logger: logging.Logger | None = None,
) -> dict:
    """Run Operations Agent. Returns dict with customer_response, reviewer_summary, coaching_note, confidence."""
    log = logger or logging.getLogger("supportmind.agents.operations")

    if not llm_adjudicator.is_available():
        log_event(log, "llm_ops_skipped", reason="llm_unavailable")
        return {}
    if llm_usage["calls"] >= llm_usage["budget"]:
        log_event(
            log,
            "llm_ops_skipped",
            reason="budget_exhausted",
            calls_used=llm_usage["calls"],
            calls_budget=llm_usage["budget"],
        )
        return {}
    if answer.status not in {"answered", "escalate", "blocked"}:
        log_event(log, "llm_ops_skipped", reason="answer_status_not_supported", answer_status=answer.status)
        return {}
    if not llm_adjudicator.enable_response_agent and not llm_adjudicator.enable_coaching_agent:
        log_event(log, "llm_ops_skipped", reason="all_llm_agents_disabled")
        return {}

    citations: list[dict] = []
    for item in answer.citations[:5]:
        citations.append({
            "source_id": item.source_id,
            "source_type": item.source_type,
            "title": item.title,
            "score": item.score,
        })
    if not citations:
        for item in answer.options[:5]:
            citations.append({
                "source_id": item.source_id,
                "source_type": item.source_type,
                "title": item.title,
                "score": item.score,
            })

    llm_usage["calls"] += 1
    raw = llm_adjudicator.build_operations_brief(
        question_text=request.question_text,
        answer_status=answer.status,
        answer_text=answer.text,
        risk_decision=risk.decision,
        qa_recommendation=str(getattr(qa, "qa_recommendation", "")),
        citations=citations,
        tracking_items=list(getattr(qa, "tracking_items", []) or []),
    )
    if not raw:
        log_event(log, "llm_ops_empty", answer_status=answer.status)
        return {}

    outputs: dict = {"confidence": raw.get("confidence", 0.0)}
    if llm_adjudicator.enable_response_agent:
        outputs["customer_response"] = raw.get("customer_response", "")
        outputs["reviewer_summary"] = raw.get("reviewer_summary", "")
    if llm_adjudicator.enable_coaching_agent:
        outputs["coaching_note"] = raw.get("coaching_note", "")
    log_event(log, "llm_ops_generated", answer_status=answer.status, confidence=outputs.get("confidence", 0.0))
    return outputs
