# SupportMind AI Demo Runbook

## 1. Demo Objective

Demonstrate a full support intelligence cycle:

- Input support question + context
- AI analysis and grounded response
- Risk/compliance evaluation
- Knowledge-gap detection and learning event creation
- QA/coaching summary output

## 2. Demo Setup

Prerequisites:
- Python 3.10+
- Provided dataset file path

Core commands:
```bash
python3 backend/demo_cli.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --state-db "/tmp/supportmind_state.db" \
  --question "What Tier 3 script should we use for certifications failure in Compliance / Certifications?" \
  --conversation-id "CONV-O2RAK1VRJN" \
  --ticket-number "CS-38908386"
```

Generate scenario pack from dataset:
```bash
python3 backend/generate_scenarios.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --per-type 8 \
  --out backend/scenarios/generated_scenarios.json
```

Optional API mode:
```bash
python3 backend/app_server.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --state-db "/tmp/supportmind_state.db" \
  --port 8080
```

Demo UI:
- Open `http://127.0.0.1:8080/`
- Use UI panels for Analyze, Learning Queue, Review/Publish, Lineage, and QA prompt metadata.
- First run with a fresh state DB auto-imports historical learning/lineage records from the workbook for realistic queue context.

## 3. Suggested Demo Scenarios

### Scenario A: High-confidence answer
Expected:
- `answer.status = answered`
- citations from script/KB
- no learning event created

### Scenario B: Knowledge gap
Use a question outside indexed topics.
Expected:
- `answer.status = escalate`
- `learning_event.created = true`
- draft summary generated

### Scenario C: Compliance risk
Use transcript text containing sensitive payment credentials.
Expected:
- `risk_assessment.decision = block`
- `answer.status = blocked`
- explicit risk flags

## 4. Talking Track

1. Show input payload with conversation/ticket identifiers.
2. Trigger analysis request.
3. Walk through returned sections in order:
   - `answer`
   - `risk_assessment`
   - `learning_event`
   - `qa_summary`
   - QA prompt metadata (`/qa/prompt`) showing loaded prompt checksum and tracking library count
4. Explain how the same flow scales with queue-backed services and managed indexes.

### Learning Loop Demo Extension

After a low-confidence `learning_event` is created:
1. Call `GET /learning/events` to show queue visibility.
2. Call `POST /learning/events/{event_id}/review` with `decision=approve`.
3. Call `POST /learning/events/{event_id}/publish` to create approved KB.
4. Re-run `POST /analyze` and show retrieval/citation of the published KB.
5. Show `GET /learning/lineage` and `GET /learning/audit` for traceability.

## 5. Evaluation Alignment

- Learning Capability: demonstrated via `learning_event` generation.
- Compliance & Safety Value: demonstrated via block/escalate decisions.
- Accuracy & Consistency: demonstrated via citations + confidence.
- Automation & Scalability: demonstrated via service contract and async-ready flow.
- Clarity of Demo: demonstrated via deterministic JSON outputs.
- Enterprise Readiness: demonstrated via architecture and controls in blueprint.

## 6. Failure Handling During Demo

- If retrieval misses: show learning-event fallback path.
- If policy triggers: explain block behavior as safety guardrail, not a failure.
- If dataset path is wrong: validate startup log and rerun with corrected path.

## 7. Objective Evaluation Step

Run objective retrieval scoring using workbook ground truth:

```bash
python3 backend/evaluate_ground_truth.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --top-k 3 \
  --rank-window 10 \
  --out /tmp/supportmind_eval_report.json
```

Use this report to present:
- overall top1/hit@k/MRR
- per-type performance (`SCRIPT`, `KB`, `TICKET_RESOLUTION`)
- coverage gaps where expected targets are missing from index

Replay scenario-pack scoring:
```bash
python3 backend/replay_scenarios.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --scenarios backend/scenarios/generated_scenarios.json \
  --state-db /tmp/supportmind_replay_state.db \
  --reset-state-db \
  --hit-k 3 \
  --out backend/scenarios/replay_report.json
```

End-to-end bundle generation:
```bash
python3 backend/run_demo_pipeline.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --state-db /tmp/supportmind_demo_state.db \
  --out-dir backend/scenarios \
  --per-type 6 \
  --hit-k 3 \
  --reset-state-db
```
