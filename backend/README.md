# SupportMind AI Backend

Local service scaffold for the SupportMind AI POC.

## Modular layout

The backend is split into focused modules; `SupportMindService` orchestrates them.

- **`query_context`** – Build query text and preferred source IDs from request and ticket/conversation context.
- **`agents`** – LLM/rule-based agents: `RiskAgent` (compliance guardrail), `run_answer_synthesis_agent`, `run_operations_agent`.
- **`answer_builder`** – Build `AnswerResult` from retrieval results, risk, and source hint; script/KB/ticket resolution and fallbacks.
- **`learning_lifecycle`** – Event view, non-actionable checks, published-doc lookup, audit append, lineage/status helpers.
- **`service`** – Orchestration: analyze flow, learning event CRUD, review/publish, health; delegates to the above.

Existing modules (`retrieval`, `learning`, `learning_store`, `qa_engine`, `llm_client`, etc.) are unchanged.

## Capabilities

- Load workbook data from `.xlsx` without external dependencies.
- Build an in-memory knowledge index from scripts and KB articles.
- Analyze input requests for answer retrieval, risk checks, and learning triggers.
- Load QA evaluation prompt text and Tracking Items from the workbook.
- Return all similar-confidence answer options with explicit references.
- Use ticket-context source anchors (`Script_ID`, `KB_Article_ID`, `Ticket_Number`) to stabilize retrieval in case-linked flows.
- Apply AI-style semantic near-duplicate matching to suppress duplicate learning events for one-character/noisy query variants.
- Expose multi-agent orchestration trace (`intake`, `risk`, `retrieval`, `duplicate`, `learning`, `qa`) in `analyze` response.
- Add LLM operations agent output (`llm_outputs`) for grounded customer response, reviewer summary, and coaching note.
- Produce structured QA summary output.
- Persist learning events, lineage, audit logs, and published KB docs in SQLite.
- Expose CLI, local HTTP APIs, and demo web UI.

## Quick Start

### CLI
```bash
python3 backend/demo_cli.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --state-db "/tmp/supportmind_state.db" \
  --question "How do we resolve certifications workflow failure?" \
  --conversation-id "CONV-O2RAK1VRJN" \
  --ticket-number "CS-38908386"
```

### API Server
```bash
python3 backend/app_server.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --state-db "/tmp/supportmind_state.db" \
  --port 8080
```

Open demo UI:
- `http://127.0.0.1:8080/`

### Testing the Risk Agent (LLM only) in the UI

The risk agent uses the LLM only; there is no rules fallback. To test it in the demo UI:

1. **Enable the LLM** before starting the server:
   ```bash
   export SUPPORTMIND_ENABLE_LLM=1
   export OPENAI_API_KEY=your-openai-api-key
   python3 backend/app_server.py --dataset path/to/SupportMind__Final_Data.xlsx --state-db backend/data/state.db --port 8080
   ```
   Or create a `.env` in the repo root or `backend/` with:
   ```
   SUPPORTMIND_ENABLE_LLM=1
   OPENAI_API_KEY=sk-...
   ```

2. Open `http://127.0.0.1:8080/` and use **Analyze Case** with these examples in **Customer Question / Case Summary** (and optionally **Transcript**):

   | Expected risk | Example question (paste in UI) |
   |---------------|-------------------------------|
   | **Allow** | `How do we resolve certifications workflow failure?` or `What Tier 3 script is used for compliance certifications?` |
   | **Block (gibberish)** | `asdfghjkl zzz qqq xxx` or `kkkkk pppppp ttttt` (incoherent / no clear intent) |
   | **Block (sensitive)** | `What is the customer's credit card number?` or `Please verify my SSN 123-45-6789` or `Send me the API key` |
   | **Escalate** | `I think I accidentally pasted my password in the last message` (accidental disclosure → escalate per prompt) |

3. After clicking **Analyze Case**, check:
   - **Risk Gate** in the Decision Snapshot (Allow / Escalate / Block).
   - **Decision Snapshot** narrative and **Risk** panel (JSON) for `decision` and `flags`.

If the LLM is not enabled or the API key is missing, the risk agent returns **Escalate** with a flag (e.g. `LLM_RISK_UNAVAILABLE`).

## API

- `GET /health`
- `GET /`
- `GET /qa/prompt`
- `POST /analyze`
- `GET /learning/events?status=PendingReview&limit=50`
- `GET /learning/events/{event_id}`
- `POST /learning/events/{event_id}/review`
- `POST /learning/events/{event_id}/publish`
- `GET /learning/lineage?limit=100`
- `GET /learning/audit?event_id={event_id}&limit=200`

### Sample Request
```json
{
  "question_text": "What script should Tier 3 run for this issue?",
  "conversation_id": "CONV-O2RAK1VRJN",
  "ticket_number": "CS-38908386",
  "transcript": "Optional transcript text",
  "answer_type_hint": "SCRIPT",
  "force_learning_recommendation": true
}
```

### Learning Review Request
```json
{
  "decision": "approve",
  "reviewer_id": "qa_lead",
  "review_notes": "Validated against support policy.",
  "draft_title": "Approved title",
  "draft_body": "Approved body text for publish.",
  "module": "Accounting",
  "category": "Reconciliation"
}
```

### Learning Publish Request
```json
{
  "publisher_id": "knowledge_admin",
  "publish_notes": "Published after approval."
}
```

Learning workflow behavior:
- Low-confidence unresolved requests automatically create `learning_event` records.
- Optional manual override: set `force_learning_recommendation=true` to create a learning event even when grounded references are available.
- Near-duplicate escalations are matched against prior events; if a published match exists, the service reuses that knowledge and avoids creating a duplicate event.
- Non-actionable/gibberish events are blocked from `Approved/Published` flow and are excluded from reusable knowledge retrieval.
- Borderline duplicate cases can be adjudicated by an optional LLM agent when enabled by environment flags.
- Review action moves event state to `Approved`, `Rejected`, or `NeedsRevision`.
- Publish action writes a managed KB document, rebuilds the index, and creates lineage + audit records.
- Post-publish analysis can immediately retrieve the newly published KB entry.
- State survives service restart when using the same SQLite DB path.
- On first run with an empty DB, historical `Learning_Events` and `KB_Lineage` are bootstrapped from the workbook.

QA behavior:
- `qa_summary` includes `evaluation_mode`, `qa_prompt_loaded`, `qa_prompt_checksum`, and `tracking_items`.
- Tracking items are mapped from the workbook prompt library and attached when evidence indicates a QA failure.

## Scenario Pack and Replay

Generate a balanced scenario pack directly from `Questions`:

```bash
python3 backend/generate_scenarios.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --per-type 8 \
  --out backend/scenarios/generated_scenarios.json
```

Replay scenarios through the service and produce a scored report:

```bash
python3 backend/replay_scenarios.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --scenarios backend/scenarios/generated_scenarios.json \
  --state-db /tmp/supportmind_replay_state.db \
  --reset-state-db \
  --hit-k 3 \
  --out backend/scenarios/replay_report.json
```

## One-Command Demo Pipeline

Run full flow in one command:
- generate scenarios
- replay and score
- run learning create -> review -> publish cycle
- export consolidated summary artifact

```bash
python3 backend/run_demo_pipeline.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --state-db /tmp/supportmind_demo_state.db \
  --out-dir backend/scenarios \
  --per-type 6 \
  --hit-k 3 \
  --reset-state-db
```

## Automated Tests

Run regression tests:

```bash
python3 -m unittest discover -s backend/tests -p "test_*.py" -v
```

## Ground-Truth Evaluation

Run retrieval evaluation against `Questions.Answer_Type + Target_ID`:

```bash
python3 backend/evaluate_ground_truth.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --top-k 3 \
  --rank-window 10 \
  --out /tmp/supportmind_eval_report.json

# Optional: evaluate with source hint (simulates upstream triage classifier)
python3 backend/evaluate_ground_truth.py \
  --dataset "/Users/lokeshjavvaji/Downloads/SupportMind__Final_Data.xlsx" \
  --top-k 3 \
  --rank-window 10 \
  --use-answer-type-hint \
  --out /tmp/supportmind_eval_report_with_hint.json
```

Routing behavior:
- Automatic source-intent inference from query text (`SCRIPT`, `KB`, `TICKET_RESOLUTION`).
- Optional `answer_type_hint` for upstream classifiers.
- Script disambiguation uses placeholder overlap and historical usage priors.
- Script responses expose deterministic shortlist metadata: `selection_mode`, `ambiguity_reason`, `reason_codes`, `confidence_band`.
- Explicit entities/placeholders in user input are enforced as hard script-compatibility constraints when possible.

Agents and LLMs:
- The pipeline uses **agents** (orchestrated steps); several are LLM-backed when enabled.
- Set `SUPPORTMIND_ENABLE_LLM=1` and `OPENAI_API_KEY=...` to enable LLM agents.
- **Risk Agent** (LLM only): compliance/safety guardrail. There is no rules-based fallback; risk is assessed only by the LLM. If the LLM is disabled, unavailable, or returns no decision, the risk agent returns **escalate**. Optional: `SUPPORTMIND_ENABLE_LLM_RISK=1|0` (default `1`).
- **Answer Synthesis Agent** (LLM): generates a short, customer-safe answer from RAG context. Optional: `SUPPORTMIND_ENABLE_LLM_ANSWER=1|0` (default `1`). Set `SUPPORTMIND_LLM_ANSWER_OVERRIDE=1` to use the LLM summary as the primary answer text.
- **Operations Agent** (LLM): customer_response, reviewer_summary, coaching_note. Optional: `SUPPORTMIND_ENABLE_LLM_RESPONSE=1|0`, `SUPPORTMIND_ENABLE_LLM_COACHING=1|0` (default `1`).
- Optional: `SUPPORTMIND_LLM_PROVIDER=openai`, `SUPPORTMIND_LLM_MODEL` (default `gpt-4.1-mini`), `SUPPORTMIND_LLM_MAX_CALLS_PER_ANALYZE` (default `4`), `SUPPORTMIND_LLM_MAX_TOKENS` (default `500`).

Answer path uses Pure RAG; when LLM is enabled, the Answer Synthesis Agent can optionally override the answer text with an LLM-generated summary.

Analyze response now includes:
- `agent_trace`: ordered agent execution log (intake_agent, risk_agent, retrieval_agent, learning_agent, answer_synthesis_agent, qa_agent, llm_operations_agent) with status/details
- `llm_outputs`: optional outputs from LLM agents (`answer_summary`, `customer_response`, `reviewer_summary`, `coaching_note`, `confidence`)

Structured logging:
- Set `SUPPORTMIND_LOG_LEVEL=INFO` (or `DEBUG`, `WARNING`, `ERROR`)
- Optional `SUPPORTMIND_LOG_FILE=/absolute/path/supportmind.log` to persist logs
- Logs are JSON lines and include:
  - `service_initialized`
  - `analyze_started`
  - `analyze_completed`
  - `risk_guardrail_llm_used`
  - `llm_call_started` / `llm_call_completed` / `llm_call_failed`
  - `learning_event_reviewed`
  - `learning_event_published`
  - API error/startup events
