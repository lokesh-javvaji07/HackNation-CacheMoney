# SupportMind AI POC

This repository contains a proof of concept for a **self-learning support intelligence system** designed to evolve into an enterprise deployment with minimal re-architecture.

## Objectives

- Analyze support interactions and ticket context.
- Detect compliance and safety risks before guidance is delivered.
- Retrieve grounded support answers from approved knowledge sources.
- Trigger a learning workflow when no reliable answer exists.
- Produce QA/coaching outputs aligned to a structured rubric.

## Repository Layout

- `docs/01_Enterprise_POC_Blueprint.md` - architecture, layers, tech stack, and enterprise controls.
- `docs/02_Implementation_Plan.md` - phased plan, KPIs, and delivery checklist.
- `docs/03_Demo_Runbook.md` - demo flow and execution steps.
- `backend/` - API and service scaffold for the POC.

## Current Stage

- [x] Problem and architecture documented.
- [x] POC implementation plan documented.
- [x] Backend API supports analysis + learning review/publish lifecycle.
- [x] Demo UI for analyze, review/publish, lineage, and QA prompt visibility.
- [ ] External system connectors.

## Next Immediate Build Targets

1. Improve retrieval quality and reranking for stronger `SCRIPT` precision under strict Target_ID scoring.
2. Add async worker pipeline for high-volume learning/review tasks.
3. Add external connectors (CRM/contact center ingestion + ticket update sync).
