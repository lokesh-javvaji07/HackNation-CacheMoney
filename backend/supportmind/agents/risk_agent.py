"""Risk Agent: compliance/safety guardrail — LLM only (no rules fallback)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..logging_utils import log_event
from ..types import RiskAssessment, RiskFlag

if TYPE_CHECKING:
    from ..types import AnalysisRequest


def _escalate_when_llm_unavailable(reason: str, code: str = "LLM_RISK_UNAVAILABLE") -> tuple[RiskAssessment, str]:
    """Return escalate decision when LLM cannot be used (sole risk authority)."""
    return (
        RiskAssessment(
            decision="escalate",
            flags=[
                RiskFlag(
                    code=code,
                    severity="medium",
                    message="Risk assessment uses LLM only; LLM was unavailable or returned no decision.",
                    evidence=reason,
                )
            ],
        ),
        "llm_guardrail_unavailable",
    )


def risk_from_llm_payload(payload: dict | None) -> RiskAssessment | None:
    """Parse LLM guardrail response into RiskAssessment."""
    if not payload:
        return None
    decision = str(payload.get("decision", "") or "").strip().lower()
    if decision not in {"allow", "escalate", "block"}:
        return None

    raw_flags = payload.get("flags", [])
    flags: list[RiskFlag] = []
    if isinstance(raw_flags, list):
        for item in raw_flags[:12]:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code", "") or "").strip().upper()
            severity = str(item.get("severity", "") or "").strip().lower()
            message = str(item.get("message", "") or "").strip()
            evidence = str(item.get("evidence", "") or "").strip()
            if not code:
                continue
            if severity not in {"critical", "high", "medium", "low"}:
                severity = "medium"
            flags.append(
                RiskFlag(
                    code=code[:80],
                    severity=severity,
                    message=(message or "Potential policy or safety risk detected.")[:300],
                    evidence=(evidence or "No evidence supplied by LLM guardrail.")[:300],
                )
            )

    if decision == "allow" and any(f.severity in {"critical", "high"} for f in flags):
        decision = "escalate"
    if any(f.severity == "critical" for f in flags):
        decision = "block"

    return RiskAssessment(decision=decision, flags=flags)


class RiskAgent:
    """Assesses compliance/safety risk using the LLM only (no rules fallback)."""

    def __init__(
        self,
        llm_adjudicator,
        guardrail_mode: str,
        logger: logging.Logger | None = None,
    ) -> None:
        self.llm_adjudicator = llm_adjudicator
        self.logger = logger or logging.getLogger("supportmind.agents.risk")

    def assess(
        self,
        request: "AnalysisRequest",
        conversation_row: dict | None,
        ticket_row: dict | None,
        risk_input: str,
        llm_usage: dict[str, int],
    ) -> tuple[RiskAssessment, str]:
        """Return (RiskAssessment, source_string). Uses LLM only; escalates if LLM unavailable."""
        if not self.llm_adjudicator.enable_risk_agent:
            return _escalate_when_llm_unavailable("risk_agent_disabled", code="LLM_RISK_DISABLED")

        if not self.llm_adjudicator.is_available():
            return _escalate_when_llm_unavailable("llm_not_available")

        if llm_usage["calls"] >= llm_usage["budget"]:
            return _escalate_when_llm_unavailable("llm_budget_exhausted", code="LLM_RISK_BUDGET_EXHAUSTED")

        context = {
            "conversation_id": request.conversation_id or "",
            "ticket_number": request.ticket_number or "",
            "module": (ticket_row or {}).get("Module", ""),
            "category": (ticket_row or {}).get("Category", ""),
            "priority": (ticket_row or {}).get("Priority", ""),
            "tier": (ticket_row or {}).get("Tier", ""),
            "case_type": (ticket_row or {}).get("Case_Type", ""),
            "channel": (conversation_row or {}).get("Channel", ""),
            "issue_summary": (conversation_row or {}).get("Issue_Summary", ""),
        }
        llm_usage["calls"] += 1
        llm_payload = self.llm_adjudicator.analyze_compliance_risk(
            question_text=request.question_text,
            transcript=request.transcript or "",
            case_context=context,
        )
        llm_risk = risk_from_llm_payload(llm_payload)
        if llm_risk:
            log_event(
                self.logger,
                "risk_guardrail_llm_used",
                decision=llm_risk.decision,
                flag_count=len(llm_risk.flags),
            )
            return llm_risk, "llm_guardrail"

        log_event(self.logger, "risk_guardrail_llm_empty")
        return _escalate_when_llm_unavailable("llm_returned_no_valid_decision", code="LLM_RISK_EMPTY")
