from __future__ import annotations

import argparse
import json

from supportmind import SupportMindService


def main() -> None:
    parser = argparse.ArgumentParser(description="Run SupportMind AI analysis from CLI")
    parser.add_argument("--dataset", required=True, help="Path to workbook (.xlsx)")
    parser.add_argument("--question", required=True, help="Question text to analyze")
    parser.add_argument("--conversation-id", default="", help="Conversation ID")
    parser.add_argument("--ticket-number", default="", help="Ticket number")
    parser.add_argument("--transcript", default="", help="Optional transcript text")
    parser.add_argument(
        "--state-db",
        default="",
        help="Optional path to SQLite state DB for learning events/lineage/audit",
    )
    parser.add_argument(
        "--answer-type-hint",
        default="",
        help="Optional source hint: SCRIPT|KB|TICKET_RESOLUTION",
    )
    args = parser.parse_args()

    service = SupportMindService(
        dataset_path=args.dataset,
        state_db_path=args.state_db or None,
    )

    payload = {
        "question_text": args.question,
        "conversation_id": args.conversation_id,
        "ticket_number": args.ticket_number,
        "transcript": args.transcript,
        "answer_type_hint": args.answer_type_hint,
    }

    result = service.analyze(payload)
    print(json.dumps(result, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
