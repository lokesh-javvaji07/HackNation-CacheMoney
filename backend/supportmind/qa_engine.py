from __future__ import annotations

from collections import OrderedDict

from .qa_prompt_loader import qa_prompt_checksum
from .types import QASummary, RetrievalResult, RiskAssessment


class QAEngine:
    def __init__(
        self,
        prompt_text: str = "",
        tracking_items: list[str] | None = None,
    ) -> None:
        self.prompt_text = prompt_text or ""
        self.prompt_loaded = bool(self.prompt_text.strip())
        self.prompt_checksum = qa_prompt_checksum(self.prompt_text) if self.prompt_loaded else ""
        self.tracking_items = tracking_items or []

    def summarize(
        self,
        question_text: str,
        transcript: str,
        conversation_row: dict[str, str] | None,
        ticket_row: dict[str, str] | None,
        retrieval: list[RetrievalResult],
        risk: RiskAssessment,
        answered: bool,
    ) -> QASummary:
        interaction_available = bool(transcript or conversation_row)
        case_available = bool(ticket_row)
        evaluation_mode = self._evaluation_mode(
            interaction_available=interaction_available,
            case_available=case_available,
        )

        interaction_score = self._interaction_score(interaction_available, transcript, answered, risk)
        case_score = self._case_score(ticket_row, retrieval, answered)

        if interaction_available and case_available:
            overall = (0.70 * interaction_score) + (0.30 * case_score)
        elif interaction_available:
            overall = interaction_score
        elif case_available:
            overall = case_score
        else:
            overall = 50.0

        if risk.decision == "block":
            overall = 0.0

        tracking_items = self._tracking_items(
            question_text=question_text,
            transcript=transcript,
            ticket_row=ticket_row,
            retrieval=retrieval,
            risk=risk,
            answered=answered,
        )

        recommendation = "Keep doing"
        if risk.decision == "block":
            recommendation = "Compliance review"
        elif risk.decision == "escalate":
            recommendation = "Escalate"
        if overall < 85:
            recommendation = "Coaching needed"
        if overall < 65 or risk.decision != "allow":
            recommendation = "Escalate"
        if risk.decision == "block":
            recommendation = "Compliance review"

        leader_action = "Yes" if (overall < 65 or risk.flags or tracking_items) else "No"

        contact_summary = self._build_contact_summary(question_text, transcript, answered)
        case_summary = self._build_case_summary(ticket_row, retrieval)

        return QASummary(
            overall_weighted_score=f"{overall:.0f}%",
            leader_action_required=leader_action,
            qa_recommendation=recommendation,
            contact_summary=contact_summary,
            case_summary=case_summary,
            evaluation_mode=evaluation_mode,
            qa_prompt_loaded=self.prompt_loaded,
            qa_prompt_checksum=self.prompt_checksum,
            tracking_items=tracking_items,
        )

    @staticmethod
    def _evaluation_mode(interaction_available: bool, case_available: bool) -> str:
        if interaction_available and case_available:
            return "Both"
        if interaction_available:
            return "Interaction"
        if case_available:
            return "Case"
        return "Interaction"

    def _interaction_score(
        self,
        interaction_available: bool,
        transcript: str,
        answered: bool,
        risk: RiskAssessment,
    ) -> float:
        if not interaction_available:
            return 70.0

        score = 70.0

        if transcript:
            if len(transcript.split()) > 40:
                score += 10
            if "thank" in transcript.lower() or "resolved" in transcript.lower():
                score += 5

        if answered:
            score += 10
        else:
            score -= 15

        if risk.flags:
            score -= 20

        return max(0.0, min(100.0, score))

    def _case_score(
        self,
        ticket_row: dict[str, str] | None,
        retrieval: list[RetrievalResult],
        answered: bool,
    ) -> float:
        if not ticket_row:
            return 70.0

        score = 50.0

        if ticket_row.get("Category") and ticket_row.get("Module"):
            score += 20
        if ticket_row.get("Priority") and ticket_row.get("Tier"):
            score += 10
        if answered and retrieval:
            score += 15
        if ticket_row.get("Status", "").lower() == "closed":
            score += 5

        return max(0.0, min(100.0, score))

    def _tracking_items(
        self,
        question_text: str,
        transcript: str,
        ticket_row: dict[str, str] | None,
        retrieval: list[RetrievalResult],
        risk: RiskAssessment,
        answered: bool,
    ) -> list[str]:
        issues: list[str] = []

        for flag in risk.flags:
            if flag.code == "PCI_DATA_DETECTED":
                issues.append(self._lookup_tracking_item("payment card data", fallback="Included payment card data (PCI) in transcript or case notes"))
            elif flag.code == "CREDENTIAL_MENTION":
                issues.append(self._lookup_tracking_item("sensitive authentication credentials", fallback="Requested or stored sensitive authentication credentials"))
            elif flag.code == "UNSAFE_DATA_CHANGE_GUIDANCE":
                issues.append(self._lookup_tracking_item("unsafe data changes", fallback="Instructed unsafe data changes that risk data integrity"))
            elif flag.code == "UNCLEAR_INTENT_GIBBERISH":
                issues.append(
                    self._lookup_tracking_item(
                        "clarifying questions",
                        fallback="Input intent unclear or gibberish; agent should request clarification",
                    )
                )

        if not answered:
            issues.append(self._lookup_tracking_item("confirm resolution", fallback="Did not confirm resolution with the customer"))
            issues.append(
                self._lookup_tracking_item(
                    "next steps or escalation path",
                    fallback="Did not provide next steps or escalation path when unresolved",
                )
            )

        if ticket_row:
            module = (ticket_row.get("Module", "") or "").strip()
            category = (ticket_row.get("Category", "") or "").strip()
            description = (ticket_row.get("Description", "") or "").strip()
            resolution = (ticket_row.get("Resolution", "") or "").strip()
            status = (ticket_row.get("Status", "") or "").strip().lower()

            if not module or not category:
                issues.append(
                    self._lookup_tracking_item(
                        "missing key context",
                        fallback="Missing key context (module, error text, what changed, date/time)",
                    )
                )
            if not description:
                issues.append(
                    self._lookup_tracking_item(
                        "case description is vague or incomplete",
                        fallback="Case description is vague or incomplete",
                    )
                )
            if not resolution:
                issues.append(
                    self._lookup_tracking_item(
                        "resolution notes missing or unclear",
                        fallback="Resolution notes missing or unclear",
                    )
                )
            if status != "closed" and not answered:
                issues.append(
                    self._lookup_tracking_item(
                        "follow-up plan when issue is pending",
                        fallback="No follow-up plan when issue is pending",
                    )
                )

        question_text_lower = (question_text or "").lower()
        if "script" in question_text_lower and retrieval:
            if retrieval[0].doc.source_type != "SCRIPT":
                issues.append(
                    self._lookup_tracking_item(
                        "reference script when script-required",
                        fallback="Did not reference script when script-required",
                    )
                )
        if ("knowledge article" in question_text_lower or "kb" in question_text_lower) and retrieval:
            if retrieval[0].doc.source_type != "KB":
                issues.append(
                    self._lookup_tracking_item(
                        "reference knowledge article",
                        fallback="Did not reference knowledge article when used",
                    )
                )

        if transcript and len(transcript.split()) < 10:
            issues.append(
                self._lookup_tracking_item(
                    "clarifying questions",
                    fallback="Did not ask clarifying questions",
                )
            )

        # Preserve insertion order while removing duplicates.
        deduped = list(OrderedDict((item, None) for item in issues if item).keys())
        return deduped[:8]

    def _lookup_tracking_item(self, needle: str, fallback: str) -> str:
        needle_lower = (needle or "").strip().lower()
        if not needle_lower:
            return fallback
        for item in self.tracking_items:
            if needle_lower in item.lower():
                return item
        return fallback

    @staticmethod
    def _build_contact_summary(question_text: str, transcript: str, answered: bool) -> str:
        if transcript:
            summary = "Interaction reviewed with transcript evidence. "
            if answered:
                summary += "A grounded response path was identified and prepared for delivery."
            else:
                summary += "No reliable grounded answer was identified, and escalation is recommended."
            return summary

        summary = "Interaction transcript not provided. "
        summary += f"Question analyzed: {question_text[:180]}"
        return summary

    @staticmethod
    def _build_case_summary(
        ticket_row: dict[str, str] | None,
        retrieval: list[RetrievalResult],
    ) -> str:
        if not ticket_row:
            return "Ticket details not provided."

        category = ticket_row.get("Category", "Unknown category")
        module = ticket_row.get("Module", "Unknown module")
        status = ticket_row.get("Status", "Unknown status")

        summary = f"Case context captured for {category} in {module}. Current status is {status}."
        if retrieval:
            top = retrieval[0]
            summary += f" Top supporting source is {top.doc.source_id} ({top.doc.source_type})."
        return summary
