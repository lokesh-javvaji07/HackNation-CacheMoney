from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from .types import LearningEvent, RetrievalResult


class LearningEngine:
    def __init__(self, confidence_threshold: float = 0.70) -> None:
        self.confidence_threshold = confidence_threshold

    def should_create_event(self, results: list[RetrievalResult]) -> tuple[bool, str]:
        if not results:
            return True, "No retrieval result available from approved knowledge."

        if results[0].score < self.confidence_threshold:
            return (
                True,
                f"Top retrieval score {results[0].score:.3f} below threshold {self.confidence_threshold:.3f}.",
            )

        return False, ""

    def create_event(
        self,
        question_text: str,
        conversation_id: str | None,
        ticket_number: str | None,
        reason: str,
    ) -> LearningEvent:
        now = datetime.now(timezone.utc)
        seed = "|".join([
            question_text or "",
            conversation_id or "",
            ticket_number or "",
            now.isoformat(),
        ])
        digest = hashlib.sha1(seed.encode("utf-8")).hexdigest().upper()[:10]
        event_id = f"LEARN-{digest}"
        proposed_kb = f"KB-SYN-{digest}"

        draft_summary = (
            "Knowledge gap detected from support request. "
            "Create or update an approved article with verified resolution steps, "
            "required inputs, and validation checks before customer-facing guidance."
        )

        return LearningEvent(
            created=True,
            event_id=event_id,
            status="PendingReview",
            reason=reason,
            proposed_kb_article_id=proposed_kb,
            draft_summary=draft_summary,
        )

    @staticmethod
    def none() -> LearningEvent:
        return LearningEvent(created=False)
