from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime, timezone

from supportmind.dataset_loader import WorkbookLoader
from supportmind.retrieval import KnowledgeIndex, build_knowledge_documents
from supportmind.text_utils import normalize_space

VALID_ANSWER_TYPES = {"SCRIPT", "KB", "TICKET_RESOLUTION"}


def canonical_answer_type(value: str) -> str:
    normalized = (value or "").strip().upper()
    return normalized if normalized in VALID_ANSWER_TYPES else "UNKNOWN"


def percent(numerator: float, denominator: float) -> float:
    if denominator <= 0:
        return 0.0
    return round((numerator / denominator) * 100.0, 2)


def build_question_query(row: dict[str, str]) -> str:
    parts = [
        row.get("Question_Text", ""),
        row.get("Product", ""),
        row.get("Module", ""),
        row.get("Category", ""),
        row.get("Target_Title", ""),
    ]
    return normalize_space(" ".join(part for part in parts if part))


def empty_bucket() -> dict[str, float]:
    return {
        "total": 0,
        "covered_total": 0,
        "top1": 0,
        "hit_k": 0,
        "mrr_sum": 0.0,
        "covered_top1": 0,
        "covered_hit_k": 0,
        "covered_mrr_sum": 0.0,
        "missing_target": 0,
    }


def summarize_bucket(bucket: dict[str, float], top_k: int) -> dict[str, float]:
    total = int(bucket["total"])
    covered_total = int(bucket["covered_total"])

    return {
        "total": total,
        "covered_total": covered_total,
        "missing_target": int(bucket["missing_target"]),
        "coverage_rate": percent(covered_total, total),
        "top1_accuracy": percent(bucket["top1"], total),
        f"hit@{top_k}": percent(bucket["hit_k"], total),
        "mrr": round((bucket["mrr_sum"] / total) if total else 0.0, 4),
        "covered_top1_accuracy": percent(bucket["covered_top1"], covered_total),
        f"covered_hit@{top_k}": percent(bucket["covered_hit_k"], covered_total),
        "covered_mrr": round((bucket["covered_mrr_sum"] / covered_total) if covered_total else 0.0, 4),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate retrieval against Questions.Answer_Type + Target_ID")
    parser.add_argument("--dataset", required=True, help="Path to workbook (.xlsx)")
    parser.add_argument("--top-k", type=int, default=3, help="K for hit@k metrics")
    parser.add_argument(
        "--rank-window",
        type=int,
        default=10,
        help="How many results to search when computing rank/MRR",
    )
    parser.add_argument(
        "--max-failures",
        type=int,
        default=25,
        help="Max failure samples to include in report",
    )
    parser.add_argument(
        "--use-answer-type-hint",
        action="store_true",
        help="Pass expected Answer_Type as source hint to the retriever",
    )
    parser.add_argument("--out", default="", help="Optional JSON output file")
    args = parser.parse_args()

    top_k = max(1, args.top_k)
    rank_window = max(top_k, args.rank_window)

    dataset = WorkbookLoader(args.dataset).load()
    questions = dataset.table("Questions")
    knowledge_articles = dataset.table("Knowledge_Articles")
    scripts_master = dataset.table("Scripts_Master")
    tickets = dataset.table("Tickets")
    conversations = dataset.table("Conversations")

    docs = build_knowledge_documents(
        knowledge_articles=knowledge_articles,
        scripts_master=scripts_master,
        tickets=tickets,
        conversations=conversations,
    )
    index = KnowledgeIndex(docs)

    inventory: dict[str, set[str]] = defaultdict(set)
    for doc in docs:
        inventory[doc.source_type].add(doc.source_id)

    by_type: dict[str, dict[str, float]] = defaultdict(empty_bucket)
    overall = empty_bucket()
    skipped = 0
    failures: list[dict[str, object]] = []

    for row in questions:
        question_id = row.get("Question_ID", "")
        expected_type = canonical_answer_type(row.get("Answer_Type", ""))
        target_id = (row.get("Target_ID", "") or "").strip()

        if expected_type == "UNKNOWN" or not target_id:
            skipped += 1
            continue

        query = build_question_query(row)
        module = row.get("Module", "")
        category = row.get("Category", "")

        source_hint = expected_type if args.use_answer_type_hint else None
        results = index.search(
            query=query,
            module=module,
            category=category,
            top_k=rank_window,
            source_hint=source_hint,
        )

        bucket = by_type[expected_type]
        bucket["total"] += 1
        overall["total"] += 1

        covered = target_id in inventory.get(expected_type, set())
        if covered:
            bucket["covered_total"] += 1
            overall["covered_total"] += 1
        else:
            bucket["missing_target"] += 1
            overall["missing_target"] += 1

        match_rank = 0
        for idx, item in enumerate(results, start=1):
            if item.doc.source_type == expected_type and item.doc.source_id == target_id:
                match_rank = idx
                break

        if match_rank == 1:
            bucket["top1"] += 1
            overall["top1"] += 1
            if covered:
                bucket["covered_top1"] += 1
                overall["covered_top1"] += 1

        if 0 < match_rank <= top_k:
            bucket["hit_k"] += 1
            overall["hit_k"] += 1
            if covered:
                bucket["covered_hit_k"] += 1
                overall["covered_hit_k"] += 1

        if match_rank > 0:
            reciprocal_rank = 1.0 / match_rank
            bucket["mrr_sum"] += reciprocal_rank
            overall["mrr_sum"] += reciprocal_rank
            if covered:
                bucket["covered_mrr_sum"] += reciprocal_rank
                overall["covered_mrr_sum"] += reciprocal_rank

        if (match_rank == 0 or match_rank > top_k) and len(failures) < max(0, args.max_failures):
            failures.append(
                {
                    "question_id": question_id,
                    "difficulty": row.get("Difficulty", ""),
                    "expected_type": expected_type,
                    "expected_target_id": target_id,
                    "covered_in_index": covered,
                    "match_rank": match_rank if match_rank > 0 else None,
                    "query_excerpt": query[:260],
                    "top_predictions": [
                        {
                            "rank": idx,
                            "source_id": item.doc.source_id,
                            "source_type": item.doc.source_type,
                            "score": round(item.score, 4),
                            "title": item.doc.title,
                        }
                        for idx, item in enumerate(results[: min(5, top_k)], start=1)
                    ],
                }
            )

    report = {
        "dataset_path": args.dataset,
        "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
        "config": {
            "top_k": top_k,
            "rank_window": rank_window,
            "max_failures": args.max_failures,
            "use_answer_type_hint": args.use_answer_type_hint,
        },
        "inventory": {
            "KB": len(inventory.get("KB", set())),
            "SCRIPT": len(inventory.get("SCRIPT", set())),
            "TICKET_RESOLUTION": len(inventory.get("TICKET_RESOLUTION", set())),
        },
        "counts": {
            "questions_total": len(questions),
            "questions_evaluated": int(overall["total"]),
            "questions_skipped": skipped,
        },
        "overall": summarize_bucket(overall, top_k),
        "by_answer_type": {
            answer_type: summarize_bucket(by_type[answer_type], top_k)
            for answer_type in sorted(by_type.keys())
        },
        "failure_samples": failures,
    }

    body = json.dumps(report, ensure_ascii=True, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(body)

    print(body)


if __name__ == "__main__":
    main()
