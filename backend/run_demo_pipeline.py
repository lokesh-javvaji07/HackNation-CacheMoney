from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from supportmind import SupportMindService


def run_command(cmd: list[str]) -> None:
    process = subprocess.run(cmd, capture_output=True, text=True)
    if process.returncode != 0:
        raise RuntimeError(
            f"Command failed ({' '.join(cmd)}):\nSTDOUT:\n{process.stdout}\nSTDERR:\n{process.stderr}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run end-to-end demo pipeline and export summary artifacts")
    parser.add_argument("--dataset", required=True, help="Path to workbook (.xlsx)")
    parser.add_argument(
        "--state-db",
        default="/tmp/supportmind_demo_state.db",
        help="SQLite state DB path for the pipeline run",
    )
    parser.add_argument(
        "--out-dir",
        default="backend/scenarios",
        help="Output directory for generated scenario and report artifacts",
    )
    parser.add_argument("--per-type", type=int, default=6, help="Scenarios per answer type")
    parser.add_argument("--hit-k", type=int, default=3, help="Hit@k for replay report")
    parser.add_argument(
        "--reset-state-db",
        action="store_true",
        help="Delete pipeline state DB before starting",
    )
    args = parser.parse_args()

    dataset_path = Path(args.dataset)
    if not dataset_path.exists():
        raise FileNotFoundError(f"Dataset file not found: {dataset_path}")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    state_db = Path(args.state_db)
    if args.reset_state_db and state_db.exists():
        state_db.unlink()
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{state_db}{suffix}")
            if sidecar.exists():
                sidecar.unlink()

    generated_scenarios = out_dir / "generated_scenarios.json"
    replay_report = out_dir / "replay_report.json"
    pipeline_summary = out_dir / "demo_pipeline_summary.json"

    python_bin = sys.executable

    run_command(
        [
            python_bin,
            "backend/generate_scenarios.py",
            "--dataset",
            str(dataset_path),
            "--per-type",
            str(args.per_type),
            "--out",
            str(generated_scenarios),
        ]
    )

    run_command(
        [
            python_bin,
            "backend/replay_scenarios.py",
            "--dataset",
            str(dataset_path),
            "--scenarios",
            str(generated_scenarios),
            "--state-db",
            str(state_db),
            "--hit-k",
            str(args.hit_k),
            "--out",
            str(replay_report),
        ]
    )

    service = SupportMindService(dataset_path=str(dataset_path), state_db_path=str(state_db))
    baseline = service.analyze({"question_text": "qwertyuiopasdfghjkl"})
    learning_event = baseline.get("learning_event", {})
    event_id = str(learning_event.get("event_id", "")).strip()
    if not event_id:
        raise RuntimeError("Pipeline expected a learning event but none was created.")

    reviewed = service.review_learning_event(
        event_id,
        {
            "decision": "approve",
            "reviewer_id": "pipeline_reviewer",
            "review_notes": "Approved in demo pipeline.",
        },
    )
    published = service.publish_learning_event(
        event_id,
        {
            "publisher_id": "pipeline_publisher",
            "publish_notes": "Published in demo pipeline.",
        },
    )
    post_publish = service.analyze(
        {
            "question_text": "qwertyuiopasdfghjkl",
            "answer_type_hint": "KB",
        }
    )

    with replay_report.open("r", encoding="utf-8") as f:
        replay_payload = json.load(f)

    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset_path": str(dataset_path),
        "state_db_path": str(state_db),
        "artifacts": {
            "generated_scenarios": str(generated_scenarios),
            "replay_report": str(replay_report),
            "pipeline_summary": str(pipeline_summary),
        },
        "replay_overall": replay_payload.get("overall", {}),
        "learning_demo": {
            "event_id": event_id,
            "review_status": reviewed.get("status"),
            "publish_status": published.get("event", {}).get("status"),
            "published_kb_article_id": published.get("event", {}).get("published_kb_article_id"),
            "post_publish_answer_status": post_publish.get("answer", {}).get("status"),
            "post_publish_top_citation": (
                (post_publish.get("answer", {}).get("citations") or [{}])[0].get("source_id", "")
            ),
        },
        "health": service.health(),
    }

    with pipeline_summary.open("w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=True, indent=2)

    print(json.dumps(summary, ensure_ascii=True, indent=2))
    print(f"wrote {pipeline_summary}")


if __name__ == "__main__":
    main()
