# SupportMind AI Implementation Plan

## 1. Delivery Strategy

Implement in phases so the same codebase can move from local POC to enterprise deployment.

### Phase 1: Core Analysis Service

Scope:
- Dataset loader.
- Knowledge indexing and retrieval.
- Analysis API (`/analyze`).
- Deterministic answer with citations and confidence.

Deliverables:
- Runnable backend service.
- Baseline retrieval metrics.
- Health endpoint and config model.

Exit criteria:
- Can process input request and produce grounded answer.
- Can return `no_answer` with confidence reason.

### Phase 2: Risk and QA Engines

Scope:
- Compliance/safety rule checks.
- QA scoring output aligned to rubric structure.
- Block/escalate decision flow.

Deliverables:
- Risk flags with severity and policy code.
- Coaching summary and recommendation fields.

Exit criteria:
- Unsafe content can be blocked deterministically.
- QA response JSON is stable and parseable.

### Phase 3: Self-Learning Workflow

Scope:
- Knowledge-gap detection.
- Draft KB proposal generation.
- Lineage record creation.
- Approval queue state model.

Deliverables:
- `learning_event` object with review status.
- Auto-index update after approval simulation.
- Persistent SQLite store for events, lineage, audit, and published KB artifacts.

Exit criteria:
- Low-confidence interactions generate learning events.
- Learning event links to ticket/conversation provenance.

### Phase 4: Enterprise Hardening

Scope:
- External connectors (CRM/contact center).
- Persistent storage and queueing.
- Authentication/authorization.
- Metrics, tracing, and dashboards.

Deliverables:
- Deployment architecture spec.
- SLO dashboard definitions.
- Runbooks for incidents and replay.

Exit criteria:
- Meets non-functional targets and auditability requirements.

## 2. Workstreams

### A. Data Workstream
- Build workbook ingestion script from XLSX.
- Normalize into JSON artifacts for fast load.
- Add schema validation and drift checks.

### B. Intelligence Workstream
- Implement retrieval strategy and confidence scoring.
- Add deterministic answer synthesis with citations.
- Add fallback escalation and learning trigger.
- Benchmark retrieval with `Questions.Answer_Type + Target_ID` using hit@k, top1, and MRR.
- Add source-aware router and script disambiguation (placeholder + usage priors).
- Enforce explicit entity compatibility (for example `<LEASE_ID>`, `<UNIT>`) as hard constraints for script selection.

### C. Governance Workstream
- Implement rule-based risk policies.
- Implement QA scoring contract and versioning.
- Add provenance and audit event structure.

### D. Productization Workstream
- Define API request/response schemas.
- Add local run commands and sample inputs.
- Add replayable scenario scripts.

## 3. API Contracts (POC)

### `GET /health`
Returns service status and dataset/index readiness.

### `GET /qa/prompt`
Returns QA prompt load status, checksum, and tracking items extracted from workbook prompt text.

### `POST /analyze`
Request:
```json
{
  "question_text": "How should Tier 3 handle this certification workflow issue?",
  "conversation_id": "CONV-...",
  "ticket_number": "CS-...",
  "transcript": "optional transcript text",
  "answer_type_hint": "SCRIPT|KB|TICKET_RESOLUTION (optional)"
}
```

### `GET /learning/events`
Returns learning events, filterable by status:
- `status` (optional): `PendingReview|Approved|Rejected|NeedsRevision|Published`
- `limit` (optional): default `50`

### `GET /learning/events/{event_id}`
Returns full learning event detail plus audit trail.

### `POST /learning/events/{event_id}/review`
Request:
```json
{
  "decision": "approve|reject|request_changes",
  "reviewer_id": "qa_lead",
  "review_notes": "optional notes",
  "draft_title": "optional edited title",
  "draft_body": "optional edited body",
  "module": "optional override",
  "category": "optional override"
}
```

### `POST /learning/events/{event_id}/publish`
Request:
```json
{
  "publisher_id": "knowledge_admin",
  "publish_notes": "optional notes"
}
```
Behavior:
- Requires event status `Approved`.
- Creates managed KB document (`KB-GEN-*` or event-proposed ID).
- Rebuilds in-memory retrieval index immediately.
- Writes lineage and audit entries.

### `GET /learning/lineage`
Returns published lineage records from learning events.

### `GET /learning/audit`
Returns immutable audit entries (optionally filtered by `event_id`).

Response:
```json
{
  "request_id": "...",
  "answer": {
    "status": "answered|escalate|blocked",
    "text": "...",
    "citations": [{"source_id": "...", "source_type": "KB|SCRIPT|TICKET"}],
    "confidence": 0.0,
    "options": [
      {
        "source_id": "...",
        "source_type": "KB|SCRIPT|TICKET",
        "title": "...",
        "score": 0.0,
        "reason": "...",
        "reason_codes": ["..."],
        "confidence_band": "Low|Medium|High"
      }
    ],
    "selection_mode": "single|shortlist",
    "ambiguity_reason": "..."
  },
  "risk_assessment": {
    "decision": "allow|block|escalate",
    "flags": []
  },
  "learning_event": {
    "created": true,
    "event_id": "LEARN-...",
    "status": "PendingReview",
    "reason": "..."
  },
  "qa_summary": {
    "overall_weighted_score": "XX%",
    "leader_action_required": "Yes|No",
    "qa_recommendation": "...",
    "evaluation_mode": "Interaction|Case|Both",
    "qa_prompt_loaded": true,
    "qa_prompt_checksum": "...",
    "tracking_items": ["..."]
  }
}
```

## 4. Non-Functional Targets

- p95 latency <= 2.5s for `POST /analyze` on local dataset scale.
- Service startup <= 15s with dataset load and index build.
- 100% deterministic output schema compliance.
- Explicit decision for every request: `answered`, `escalate`, or `blocked`.

## 5. Metrics and KPIs

### Quality Metrics
- Retrieval hit rate at top-3.
- Answer confidence distribution.
- Citation coverage.

### Learning Metrics
- Gap detection rate.
- Draft-to-approved conversion rate.
- Time-to-publish for approved updates.

### Safety Metrics
- Policy flag rate by type.
- Block precision for known unsafe patterns.
- Escalation rate and resolution outcomes.

### Operational Metrics
- Request volume and latency percentiles.
- Error rate by stage (load/retrieval/risk/qa).
- Dataset refresh success rate.

## 6. Risks and Mitigations

- Risk: noisy retrieval from long script text.
  - Mitigation: chunking + module/category weighting.

- Risk: over-flagging due to strict regex.
  - Mitigation: severity tiers and reviewer override path.

- Risk: stale knowledge after updates.
  - Mitigation: versioned publish events + index refresh confirmation.

- Risk: schema drift in source systems.
  - Mitigation: schema validation and drift alerting before load.

## 7. Immediate Build Backlog

1. Improve strict `SCRIPT` Target_ID precision with additional disambiguation features.
2. Introduce async queue-backed workers for learning and QA processing.
3. Add external system connectors (case ingest/update webhooks).
4. Add observability dashboards and SLO alerting.
