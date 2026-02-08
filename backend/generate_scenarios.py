from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from supportmind.dataset_loader import WorkbookLoader

VALID_ANSWER_TYPES = ("SCRIPT", "KB", "TICKET_RESOLUTION")
DIFFICULTY_ORDER = ("HARD", "MEDIUM", "EASY")
PLACEHOLDER_PATTERN = re.compile(r"<([A-Z0-9_]+)>")


def canonical_answer_type(value: str) -> str:
    normalized = (value or "").strip().upper()
    if normalized in VALID_ANSWER_TYPES:
        return normalized
    return "UNKNOWN"


def canonical_difficulty(value: str) -> str:
    normalized = (value or "").strip().upper()
    if normalized in {"EASY", "MEDIUM", "HARD"}:
        return normalized
    return "UNKNOWN"


def stable_index(seed: str, size: int) -> int:
    if size <= 0:
        return 0
    checksum = sum(ord(ch) for ch in seed)
    return checksum % size


def group_tickets_by_context(tickets: list[dict[str, str]]) -> dict[tuple[str, str], list[dict[str, str]]]:
    grouped: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in tickets:
        module = (row.get("Module", "") or "").strip().lower()
        category = (row.get("Category", "") or "").strip().lower()
        if not module or not category:
            continue
        if not row.get("Ticket_Number"):
            continue
        grouped[(module, category)].append(row)

    for key in grouped:
        grouped[key].sort(key=lambda item: (item.get("Ticket_Number", ""), item.get("Conversation_ID", "")))
    return grouped


def select_rows(
    rows: list[dict[str, str]],
    per_type: int,
) -> list[dict[str, str]]:
    unique_context_total = len(
        {
            (
                (row.get("Module", "") or "").strip().lower(),
                (row.get("Category", "") or "").strip().lower(),
            )
            for row in rows
        }
    )
    by_difficulty: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        difficulty = canonical_difficulty(row.get("Difficulty", ""))
        by_difficulty[difficulty].append(row)

    for bucket in by_difficulty.values():
        bucket.sort(key=lambda item: item.get("Question_ID", ""))

    selected: list[dict[str, str]] = []
    used_context: set[tuple[str, str]] = set()
    pointers = {key: 0 for key in by_difficulty}

    while len(selected) < per_type:
        progressed = False
        for difficulty in DIFFICULTY_ORDER:
            bucket = by_difficulty.get(difficulty, [])
            if not bucket:
                continue

            pointer = pointers.get(difficulty, 0)
            while pointer < len(bucket):
                candidate = bucket[pointer]
                pointer += 1
                module = (candidate.get("Module", "") or "").strip().lower()
                category = (candidate.get("Category", "") or "").strip().lower()
                context_key = (module, category)
                if context_key in used_context and len(used_context) < unique_context_total:
                    continue
                selected.append(candidate)
                used_context.add(context_key)
                progressed = True
                break
            pointers[difficulty] = pointer
            if len(selected) >= per_type:
                break

        if progressed:
            continue

        # Fallback fill when unique context is exhausted.
        flattened = sorted(rows, key=lambda item: item.get("Question_ID", ""))
        for candidate in flattened:
            if candidate in selected:
                continue
            selected.append(candidate)
            if len(selected) >= per_type:
                break
        break

    return selected[:per_type]


def build_scenarios(
    questions: list[dict[str, str]],
    tickets_by_context: dict[tuple[str, str], list[dict[str, str]]],
    per_type: int,
) -> list[dict[str, object]]:
    by_type: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in questions:
        answer_type = canonical_answer_type(row.get("Answer_Type", ""))
        if answer_type in VALID_ANSWER_TYPES:
            by_type[answer_type].append(row)

    selected_rows: list[dict[str, str]] = []
    for answer_type in VALID_ANSWER_TYPES:
        selected_rows.extend(select_rows(by_type.get(answer_type, []), per_type=per_type))

    selected_rows.sort(key=lambda item: item.get("Question_ID", ""))

    scenarios: list[dict[str, object]] = []
    for idx, row in enumerate(selected_rows, start=1):
        question_id = row.get("Question_ID", "")
        module = row.get("Module", "")
        category = row.get("Category", "")
        context_key = (module.strip().lower(), category.strip().lower())

        payload: dict[str, object] = {
            "question_text": row.get("Question_Text", ""),
            "answer_type_hint": canonical_answer_type(row.get("Answer_Type", "")),
        }

        context_candidates = tickets_by_context.get(context_key, [])
        if context_candidates:
            ticket = context_candidates[stable_index(question_id, len(context_candidates))]
            payload["ticket_number"] = ticket.get("Ticket_Number", "")
            payload["conversation_id"] = ticket.get("Conversation_ID", "")

        question_text = row.get("Question_Text", "") or ""
        placeholders = sorted(
            {match.group(1).upper() for match in PLACEHOLDER_PATTERN.finditer(question_text.upper())}
        )

        scenarios.append(
            {
                "scenario_id": f"SCN-{idx:03d}",
                "question_id": question_id,
                "difficulty": canonical_difficulty(row.get("Difficulty", "")),
                "source": row.get("Source", ""),
                "product": row.get("Product", ""),
                "module": module,
                "category": category,
                "expected": {
                    "answer_type": canonical_answer_type(row.get("Answer_Type", "")),
                    "target_id": row.get("Target_ID", ""),
                    "target_title": row.get("Target_Title", ""),
                },
                "tags": {
                    "placeholders": placeholders,
                    "has_explicit_placeholders": bool(placeholders),
                },
                "request_payload": payload,
            }
        )

    return scenarios


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate deterministic scenario packs from Questions table")
    parser.add_argument("--dataset", required=True, help="Path to workbook (.xlsx)")
    parser.add_argument("--per-type", type=int, default=8, help="Scenarios per answer type")
    parser.add_argument(
        "--out",
        default="backend/scenarios/generated_scenarios.json",
        help="Output JSON path",
    )
    args = parser.parse_args()

    per_type = max(1, min(100, args.per_type))
    dataset = WorkbookLoader(args.dataset).load()
    questions = dataset.table("Questions")
    tickets = dataset.table("Tickets")
    tickets_by_context = group_tickets_by_context(tickets)
    scenarios = build_scenarios(
        questions=questions,
        tickets_by_context=tickets_by_context,
        per_type=per_type,
    )

    by_type_count: dict[str, int] = defaultdict(int)
    for item in scenarios:
        answer_type = str(item.get("expected", {}).get("answer_type", "UNKNOWN"))
        by_type_count[answer_type] += 1

    output = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset_path": args.dataset,
        "strategy": {
            "per_type": per_type,
            "answer_types": list(VALID_ANSWER_TYPES),
            "difficulty_order": list(DIFFICULTY_ORDER),
            "ticket_context_linking": "module+category deterministic mapping",
        },
        "counts": {
            "total_scenarios": len(scenarios),
            "by_answer_type": dict(sorted(by_type_count.items())),
        },
        "scenarios": scenarios,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=True, indent=2)

    print(json.dumps(output["counts"], ensure_ascii=True, indent=2))
    print(f"wrote {out_path}")


if __name__ == "__main__":
    main()
