from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from supportmind import SupportMindService

VALID_ANSWER_TYPES = {"SCRIPT", "KB", "TICKET_RESOLUTION"}


def pct(numerator: float, denominator: float) -> float:
    if denominator <= 0:
        return 0.0
    return round((numerator / denominator) * 100.0, 2)


def canonical_answer_type(value: str) -> str:
    normalized = (value or "").strip().upper()
    if normalized in VALID_ANSWER_TYPES:
        return normalized
    return "UNKNOWN"


def dedupe_candidates(answer: dict[str, object]) -> list[tuple[str, str]]:
    candidates: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for item in answer.get("options", []):
        source_id = str(item.get("source_id", "")).strip()
        source_type = canonical_answer_type(str(item.get("source_type", "")))
        key = (source_type, source_id)
        if source_id and key not in seen:
            candidates.append(key)
            seen.add(key)

    for item in answer.get("citations", []):
        source_id = str(item.get("source_id", "")).strip()
        source_type = canonical_answer_type(str(item.get("source_type", "")))
        key = (source_type, source_id)
        if source_id and key not in seen:
            candidates.append(key)
            seen.add(key)

    return candidates


def summarize_bucket(bucket: dict[str, float], hit_k: int) -> dict[str, float]:
    total = int(bucket["total"])
    return {
        "total": total,
        "answered_rate": pct(bucket["answered"], total),
        "escalate_rate": pct(bucket["escalate"], total),
        "blocked_rate": pct(bucket["blocked"], total),
        "top1_accuracy": pct(bucket["top1"], total),
        f"hit@{hit_k}": pct(bucket["hit_k"], total),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay scenario pack and score retrieval outcomes")
    parser.add_argument("--dataset", required=True, help="Path to workbook (.xlsx)")
    parser.add_argument(
        "--scenarios",
        default="backend/scenarios/generated_scenarios.json",
        help="Scenario JSON file from generate_scenarios.py",
    )
    parser.add_argument(
        "--state-db",
        default="/tmp/supportmind_replay_state.db",
        help="SQLite state DB path for replay run",
    )
    parser.add_argument(
        "--reset-state-db",
        action="store_true",
        help="Delete state DB before replay to keep run isolated",
    )
    parser.add_argument("--hit-k", type=int, default=3, help="K for hit@k")
    parser.add_argument("--out", default="backend/scenarios/replay_report.json", help="Output report path")
    args = parser.parse_args()

    scenario_path = Path(args.scenarios)
    if not scenario_path.exists():
        raise FileNotFoundError(f"Scenario file not found: {scenario_path}")

    state_db_path = Path(args.state_db)
    if args.reset_state_db and state_db_path.exists():
        state_db_path.unlink()
        sidecar_shm = Path(f"{state_db_path}-shm")
        sidecar_wal = Path(f"{state_db_path}-wal")
        if sidecar_shm.exists():
            sidecar_shm.unlink()
        if sidecar_wal.exists():
            sidecar_wal.unlink()

    with scenario_path.open("r", encoding="utf-8") as f:
        scenario_doc = json.load(f)

    scenarios = scenario_doc.get("scenarios", [])
    if not isinstance(scenarios, list):
        raise ValueError("scenarios file is invalid: scenarios must be a list")

    hit_k = max(1, min(10, args.hit_k))
    service = SupportMindService(dataset_path=args.dataset, state_db_path=str(state_db_path))

    overall = defaultdict(float)
    by_type: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    results: list[dict[str, object]] = []

    for item in scenarios:
        scenario_id = str(item.get("scenario_id", ""))
        expected = item.get("expected", {})
        request_payload = item.get("request_payload", {})
        if not isinstance(expected, dict) or not isinstance(request_payload, dict):
            continue

        expected_type = canonical_answer_type(str(expected.get("answer_type", "")))
        expected_target_id = str(expected.get("target_id", "")).strip()
        if expected_type == "UNKNOWN" or not expected_target_id:
            continue

        response = service.analyze(request_payload)
        answer = response.get("answer", {})
        status = str(answer.get("status", ""))
        candidates = dedupe_candidates(answer)

        top1_match = False
        hit_k_match = False
        if candidates:
            first = candidates[0]
            top1_match = first == (expected_type, expected_target_id)
            hit_k_match = (expected_type, expected_target_id) in candidates[:hit_k]

        row = {
            "scenario_id": scenario_id,
            "question_id": item.get("question_id", ""),
            "expected_type": expected_type,
            "expected_target_id": expected_target_id,
            "answer_status": status,
            "confidence": answer.get("confidence", 0.0),
            "top1_match": top1_match,
            f"hit@{hit_k}_match": hit_k_match,
            "top_candidates": [
                {"source_type": source_type, "source_id": source_id}
                for source_type, source_id in candidates[: max(hit_k, 5)]
            ],
            "risk_decision": response.get("risk_assessment", {}).get("decision", "allow"),
            "learning_event_created": bool(response.get("learning_event", {}).get("created", False)),
        }
        results.append(row)

        bucket = by_type[expected_type]
        overall["total"] += 1
        bucket["total"] += 1

        if status == "answered":
            overall["answered"] += 1
            bucket["answered"] += 1
        elif status == "blocked":
            overall["blocked"] += 1
            bucket["blocked"] += 1
        else:
            overall["escalate"] += 1
            bucket["escalate"] += 1

        if top1_match:
            overall["top1"] += 1
            bucket["top1"] += 1
        if hit_k_match:
            overall["hit_k"] += 1
            bucket["hit_k"] += 1

    report = {
        "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset_path": args.dataset,
        "scenario_file": str(scenario_path),
        "state_db_path": str(state_db_path),
        "config": {
            "hit_k": hit_k,
            "reset_state_db": bool(args.reset_state_db),
        },
        "counts": {
            "scenarios_total": len(scenarios),
            "scenarios_evaluated": len(results),
        },
        "overall": summarize_bucket(overall, hit_k=hit_k),
        "by_answer_type": {
            answer_type: summarize_bucket(bucket, hit_k=hit_k)
            for answer_type, bucket in sorted(by_type.items())
        },
        "results": results,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=True, indent=2)

    print(json.dumps(report["overall"], ensure_ascii=True, indent=2))
    print(f"wrote {out_path}")


if __name__ == "__main__":
    main()
