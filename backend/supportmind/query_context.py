"""Query and context building for analysis requests."""

from __future__ import annotations

from .text_utils import normalize_space
from .types import AnalysisRequest


def build_query_text(
    request: AnalysisRequest,
    conversation_row: dict[str, str] | None,
    ticket_row: dict[str, str] | None,
) -> str:
    """Build search query from request and ticket/conversation context."""
    parts = [request.question_text]

    if request.transcript:
        parts.append(request.transcript)

    if conversation_row:
        parts.extend(
            [
                conversation_row.get("Issue_Summary", ""),
                conversation_row.get("Category", ""),
                conversation_row.get("Product", ""),
            ]
        )

    if ticket_row:
        parts.extend(
            [
                ticket_row.get("Module", ""),
                ticket_row.get("Category", ""),
                ticket_row.get("Priority", ""),
            ]
        )

    return normalize_space(" ".join(part for part in parts if part))


def preferred_source_ids(ticket_row: dict[str, str] | None) -> dict[str, str]:
    """Extract preferred source IDs from ticket for retrieval boosting."""
    if not ticket_row:
        return {}

    anchors: dict[str, str] = {}
    script_id = (ticket_row.get("Script_ID", "") or "").strip()
    if script_id:
        anchors["SCRIPT"] = script_id

    kb_id = (ticket_row.get("KB_Article_ID", "") or "").strip()
    generated_kb_id = (ticket_row.get("Generated_KB_Article_ID", "") or "").strip()
    if kb_id:
        anchors["KB"] = kb_id
    elif generated_kb_id:
        anchors["KB"] = generated_kb_id

    ticket_number = (ticket_row.get("Ticket_Number", "") or "").strip()
    if ticket_number:
        anchors["TICKET_RESOLUTION"] = ticket_number

    return anchors
