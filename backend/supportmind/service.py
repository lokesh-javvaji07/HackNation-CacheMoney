from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import logging
import os
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from .agents import RiskAgent, run_answer_synthesis_agent, run_operations_agent
from .answer_builder import AnswerBuilder, answer_path_view
from .dataset_loader import WorkbookLoader
from .learning import LearningEngine
from .learning_lifecycle import (
    append_audit as lifecycle_append_audit,
    event_public_view as lifecycle_event_public_view,
    is_event_non_actionable as lifecycle_is_event_non_actionable,
    is_published_doc_suppressed as lifecycle_is_published_doc_suppressed,
    map_dataset_event_status as lifecycle_map_dataset_event_status,
    normalize_lineage_source_type as lifecycle_normalize_lineage_source_type,
    stable_lineage_id as lifecycle_stable_lineage_id,
    utc_now as lifecycle_utc_now,
)
from .learning_store import LearningStore
from .llm_client import DuplicateLLMAdjudicator
from .logging_utils import configure_logging, log_event
from .qa_engine import QAEngine
from .qa_prompt_loader import extract_tracking_items, load_qa_prompt_text, qa_prompt_checksum
from .query_context import build_query_text, preferred_source_ids
from .retrieval import KnowledgeIndex, build_knowledge_documents, canonical_source_hint, infer_source_hint
from .script_resolver import ScriptResolver
from .text_utils import normalize_space
from .types import (
    AnalysisRequest,
    AnalysisResponse,
    AnswerResult,
    KnowledgeDocument,
    LearningEvent,
    RiskAssessment,
    RetrievalResult,
)


class SupportMindService:
    NON_ACTIONABLE_NOTE_MARKERS = (
        "gibberish",
        "irrelevant",
        "irrevalent",
        "nonsense",
        "random text",
        "unclear intent",
        "invalid query",
        "spam",
        "not a real issue",
    )

    def __init__(
        self,
        dataset_path: str,
        confidence_threshold: float = 0.70,
        similar_score_delta: float = 0.03,
        state_db_path: str | None = None,
    ) -> None:
        configure_logging()
        self.logger = logging.getLogger("supportmind.service")
        self.dataset_path = dataset_path
        self.loader = WorkbookLoader(dataset_path)
        self.dataset = self.loader.load()
        self.similar_score_delta = max(0.0, similar_score_delta)
        self.state_db_path = state_db_path or self._default_state_db_path()
        self.learning_store = LearningStore(self.state_db_path)

        self.conversations = self.dataset.table("Conversations")
        self.tickets = self.dataset.table("Tickets")
        self.knowledge_articles = self.dataset.table("Knowledge_Articles")
        self.scripts_master = self.dataset.table("Scripts_Master")
        self.kb_lineage_rows = self.dataset.table("KB_Lineage")
        self.learning_events_rows = self.dataset.table("Learning_Events")

        self.conversation_by_id = {
            row.get("Conversation_ID", ""): row
            for row in self.conversations
            if row.get("Conversation_ID")
        }
        self.ticket_by_number = {
            row.get("Ticket_Number", ""): row
            for row in self.tickets
            if row.get("Ticket_Number")
        }

        self.base_docs = build_knowledge_documents(
            knowledge_articles=self.knowledge_articles,
            scripts_master=self.scripts_master,
            tickets=self.tickets,
            conversations=self.conversations,
        )
        self._bootstrap_state_from_dataset_if_empty()
        persisted_docs = self.learning_store.list_published_kb_docs()
        suppressed_published_docs = 0
        self.published_kb_docs: dict[str, KnowledgeDocument] = {}
        for doc in persisted_docs:
            if not doc.source_id:
                continue
            if lifecycle_is_published_doc_suppressed(
                doc, self.learning_store, is_non_actionable=lifecycle_is_event_non_actionable
            ):
                suppressed_published_docs += 1
                continue
            self.published_kb_docs[doc.source_id] = doc
        self.knowledge_index = KnowledgeIndex(self._current_docs())

        self.learning_engine = LearningEngine(confidence_threshold=confidence_threshold)
        self.qa_prompt_text = load_qa_prompt_text(self.dataset_path)
        self.qa_tracking_items = extract_tracking_items(self.qa_prompt_text)
        self.qa_prompt_hash = qa_prompt_checksum(self.qa_prompt_text) if self.qa_prompt_text else ""
        self.qa_engine = QAEngine(
            prompt_text=self.qa_prompt_text,
            tracking_items=self.qa_tracking_items,
        )
        self.llm_adjudicator = DuplicateLLMAdjudicator()
        self.script_resolver = ScriptResolver()
        self.guardrail_mode = (
            os.environ.get("SUPPORTMIND_GUARDRAIL_MODE", "llm_first") or "llm_first"
        ).strip().lower()
        if self.guardrail_mode not in {"llm_first", "llm_only", "rules_only"}:
            self.guardrail_mode = "llm_first"
        self.risk_agent = RiskAgent(
            self.llm_adjudicator,
            guardrail_mode=self.guardrail_mode,
            logger=self.logger,
        )
        self.answer_builder = AnswerBuilder(
            self.knowledge_index,
            self.learning_engine,
            self.script_resolver,
            similar_score_delta=self.similar_score_delta,
        )
        log_event(
            self.logger,
            "service_initialized",
            dataset_path=self.dataset_path,
            state_db_path=self.state_db_path,
            index_documents=len(self.knowledge_index.docs),
            llm_available=self.llm_adjudicator.is_available(),
            suppressed_published_docs=suppressed_published_docs,
            guardrail_mode=self.guardrail_mode,
        )

    def health(self) -> dict[str, object]:
        state_counts = self.learning_store.counts()
        return {
            "status": "ok",
            "dataset_path": self.dataset_path,
            "state_db_path": self.state_db_path,
            "tables": self.dataset.counts(),
            "index_documents": len(self.knowledge_index.docs),
            "published_kb_documents": state_counts["published_kb"],
            "learning_events_active": state_counts["learning_events"],
            "learning_lineage_records": state_counts["lineage_records"],
            "learning_audit_records": state_counts["audit_records"],
            "qa_prompt_loaded": bool(self.qa_prompt_text),
            "qa_prompt_checksum": self.qa_prompt_hash,
            "qa_tracking_items": len(self.qa_tracking_items),
            "state_schema_version": self.learning_store.schema_version(),
            "agent_orchestration": True,
            "llm_duplicate_adjudicator": self.llm_adjudicator.health(),
            "guardrail_mode": self.guardrail_mode,
        }

    def qa_prompt_info(self) -> dict[str, object]:
        prompt_text = self.qa_prompt_text or ""
        return {
            "loaded": bool(prompt_text.strip()),
            "checksum": self.qa_prompt_hash,
            "length": len(prompt_text),
            "tracking_items_count": len(self.qa_tracking_items),
            "tracking_items": self.qa_tracking_items[:50],
            "prompt_excerpt": prompt_text[:1800],
        }

    def analyze(self, payload: dict[str, object]) -> dict[str, object]:
        agent_trace: list[dict[str, object]] = []
        llm_outputs: dict[str, object] = {}
        request = AnalysisRequest(
            question_text=str(payload.get("question_text", "")).strip(),
            conversation_id=self._optional_text(payload.get("conversation_id")),
            ticket_number=self._optional_text(payload.get("ticket_number")),
            transcript=self._optional_text(payload.get("transcript")),
            answer_type_hint=self._optional_text(payload.get("answer_type_hint")),
            force_learning_recommendation=self._optional_bool(
                payload.get("force_learning_recommendation"),
                default=False,
            ),
            module=self._optional_text(payload.get("module")),
            category=self._optional_text(payload.get("category")),
            resolution=self._optional_text(payload.get("resolution")),
        )

        if not request.question_text:
            raise ValueError("question_text is required")

        request_id = f"REQ-{uuid4().hex[:12].upper()}"
        llm_usage = {"calls": 0, "budget": self.llm_adjudicator.max_calls_per_analyze}
        log_event(
            self.logger,
            "analyze_started",
            request_id=request_id,
            question_length=len(request.question_text),
            has_conversation_id=bool(request.conversation_id),
            has_ticket_number=bool(request.ticket_number),
            answer_type_hint=request.answer_type_hint or "",
            force_learning_recommendation=request.force_learning_recommendation,
        )
        self._trace_step(
            agent_trace,
            agent="intake_agent",
            status="ok",
            summary="Parsed intake payload and request context.",
            details={
                "request_id": request_id,
                "has_conversation_id": bool(request.conversation_id),
                "has_ticket_number": bool(request.ticket_number),
                "answer_type_hint": request.answer_type_hint or "",
                "force_learning_recommendation": request.force_learning_recommendation,
            },
        )

        conversation_row = self.conversation_by_id.get(request.conversation_id or "")
        ticket_row = self.ticket_by_number.get(request.ticket_number or "")

        if not ticket_row and conversation_row and conversation_row.get("Ticket_Number"):
            ticket_row = self.ticket_by_number.get(conversation_row.get("Ticket_Number", ""))

        query = build_query_text(request, conversation_row, ticket_row)
        module = (request.module or "").strip() or (ticket_row or {}).get("Module", "")
        category = (request.category or "").strip() or (ticket_row or {}).get("Category", "")
        source_hint = canonical_source_hint(request.answer_type_hint) or infer_source_hint(query)
        anchors = preferred_source_ids(ticket_row)

        risk_input = "\n".join(
            x
            for x in [request.question_text, request.transcript or ""]
            if x
        )
        risk, risk_source = self.risk_agent.assess(
            request=request,
            conversation_row=conversation_row,
            ticket_row=ticket_row,
            risk_input=risk_input,
            llm_usage=llm_usage,
        )
        self._trace_step(
            agent_trace,
            agent="risk_agent",
            status="ok",
            summary=f"Risk decision: {risk.decision}",
            details={
                "risk_decision": risk.decision,
                "risk_source": risk_source,
                "risk_flag_count": len(risk.flags),
                "risk_flags": [flag.code for flag in risk.flags],
            },
        )

        retrieval_results = self.knowledge_index.search(
            query=query,
            module=module,
            category=category,
            top_k=25 if source_hint == "SCRIPT" else 5,
            source_hint=source_hint,
            preferred_source_ids=anchors,
        )
        self._trace_step(
            agent_trace,
            agent="retrieval_agent",
            status="ok",
            summary=f"Retrieved {len(retrieval_results)} candidates.",
            details={
                "source_hint": source_hint or "",
                "module": module,
                "category": category,
                "top_sources": [
                    {
                        "source_id": item.doc.source_id,
                        "source_type": item.doc.source_type,
                        "score": round(item.score, 3),
                    }
                    for item in retrieval_results[:5]
                ],
            },
        )
        answer = self.answer_builder.build_answer(
            retrieval_results=retrieval_results,
            risk=risk,
            query=query,
            module=module,
            category=category,
            source_hint=source_hint,
        )
        learning_event = self._build_learning_event(
            request_id=request_id,
            answer_status=answer.status,
            request=request,
            retrieval_results=retrieval_results,
            module=module,
            category=category,
            force_learning_recommendation=request.force_learning_recommendation,
            conversation_row=conversation_row,
            ticket_row=ticket_row,
            llm_adjudicator=self.llm_adjudicator,
        )
        self._trace_step(
            agent_trace,
            agent="learning_agent",
            status="ok",
            summary=(
                f"Learning event created: {learning_event.event_id}"
                if learning_event.created
                else "No new learning event required."
            ),
            details={
                "learning_created": learning_event.created,
                "learning_event_id": learning_event.event_id or "",
                "learning_reason": learning_event.reason or "",
                "force_learning_recommendation": request.force_learning_recommendation,
            },
        )

        if request.force_learning_recommendation and not learning_event.created and answer.status != "blocked":
            forced_event = self._build_learning_event(
                request_id=request_id,
                answer_status=answer.status,
                request=request,
                retrieval_results=retrieval_results,
                module=module,
                category=category,
                force_learning_recommendation=True,
                conversation_row=conversation_row,
                ticket_row=ticket_row,
                llm_adjudicator=self.llm_adjudicator,
            )
            if forced_event.created:
                learning_event = forced_event
                self._trace_step(
                    agent_trace,
                    agent="learning_agent",
                    status="ok",
                    summary=f"Manual learning event created: {forced_event.event_id}",
                    details={
                        "learning_created": True,
                        "learning_event_id": forced_event.event_id or "",
                        "learning_reason": forced_event.reason or "",
                        "force_learning_recommendation": True,
                    },
                )

        answer_synthesis_output = run_answer_synthesis_agent(
            request=request,
            answer=answer,
            retrieval_results=retrieval_results,
            risk=risk,
            llm_usage=llm_usage,
            llm_adjudicator=self.llm_adjudicator,
        )
        if answer_synthesis_output:
            self._trace_step(
                agent_trace,
                agent="answer_synthesis_agent",
                status="ok",
                summary="Generated LLM answer summary from RAG context.",
                details={
                    "confidence": answer_synthesis_output.get("answer_summary", {}).get("confidence", 0.0),
                    "calls_used": llm_usage["calls"],
                    "calls_budget": llm_usage["budget"],
                },
            )
            if (
                self.llm_adjudicator.llm_answer_override
                and answer.status == "answered"
            ):
                summary_text = (answer_synthesis_output.get("answer_summary") or {}).get("summary", "")
                if summary_text:
                    answer = AnswerResult(
                        status=answer.status,
                        text=summary_text,
                        confidence=answer.confidence,
                        citations=answer.citations,
                        options=answer.options,
                        selection_mode=answer.selection_mode,
                        ambiguity_reason=answer.ambiguity_reason,
                    )
        else:
            skip_reason = self._answer_synthesis_skip_reason(
                answer=answer,
                retrieval_results=retrieval_results,
                llm_usage=llm_usage,
            )
            self._trace_step(
                agent_trace,
                agent="answer_synthesis_agent",
                status="skipped",
                summary=f"Answer synthesis agent skipped: {skip_reason}.",
                details={
                    "skip_reason": skip_reason,
                    "answer_status": answer.status,
                    "llm_available": self.llm_adjudicator.is_available(),
                    "enable_answer_agent": self.llm_adjudicator.enable_answer_agent,
                    "calls_used": llm_usage["calls"],
                    "calls_budget": llm_usage["budget"],
                    "retrieval_count": len(retrieval_results),
                },
            )

        qa = self.qa_engine.summarize(
            question_text=request.question_text,
            transcript=request.transcript or "",
            conversation_row=conversation_row,
            ticket_row=ticket_row,
            retrieval=retrieval_results,
            risk=risk,
            answered=(answer.status == "answered"),
        )
        llm_outputs = run_operations_agent(
            request=request,
            answer=answer,
            risk=risk,
            qa=qa,
            llm_usage=llm_usage,
            llm_adjudicator=self.llm_adjudicator,
            logger=self.logger,
        )
        if answer_synthesis_output:
            llm_outputs = dict(llm_outputs or {}, **answer_synthesis_output)
        if llm_outputs:
            self._trace_step(
                agent_trace,
                agent="llm_operations_agent",
                status="ok",
                summary="Generated LLM operations brief.",
                details={
                    "llm_confidence": llm_outputs.get("confidence", 0.0),
                    "calls_used": llm_usage["calls"],
                    "calls_budget": llm_usage["budget"],
                },
            )
        else:
            self._trace_step(
                agent_trace,
                agent="llm_operations_agent",
                status="skipped",
                summary="LLM operations brief not generated.",
                details={
                    "llm_available": self.llm_adjudicator.is_available(),
                    "calls_used": llm_usage["calls"],
                    "calls_budget": llm_usage["budget"],
                },
            )
        self._trace_step(
            agent_trace,
            agent="qa_agent",
            status="ok",
            summary=f"QA recommendation: {qa.qa_recommendation}",
            details={
                "qa_score": qa.overall_weighted_score,
                "leader_action_required": qa.leader_action_required,
                "tracking_items_count": len(qa.tracking_items),
            },
        )

        top_source_id = ""
        top_source_type = ""
        if answer.options:
            top_source_id = answer.options[0].source_id
            top_source_type = answer.options[0].source_type
        elif answer.citations:
            top_source_id = answer.citations[0].source_id
            top_source_type = answer.citations[0].source_type

        path_comparison = {
            "pure_rag": answer_path_view(answer=answer),
            "recommended_path": "pure_rag",
        }

        log_event(
            self.logger,
            "analyze_completed",
            request_id=request_id,
            answer_status=answer.status,
            risk_decision=risk.decision,
            risk_source=risk_source,
            learning_created=learning_event.created,
            learning_event_id=learning_event.event_id or "",
            top_source_id=top_source_id,
            top_source_type=top_source_type,
            qa_recommendation=qa.qa_recommendation,
            llm_ops_generated=bool(llm_outputs),
            llm_calls_used=llm_usage["calls"],
            force_learning_recommendation=request.force_learning_recommendation,
            pure_rag_status=answer.status,
            pure_rag_confidence=round(float(answer.confidence), 3),
        )

        response = AnalysisResponse(
            request_id=request_id,
            answer=answer,
            risk_assessment=risk,
            learning_event=learning_event,
            qa_summary=qa,
            agent_trace=agent_trace,
            llm_outputs=llm_outputs,
            path_comparison=path_comparison,
        )

        return asdict(response)

    def list_learning_events(
        self,
        status: str | None = None,
        limit: int = 50,
    ) -> dict[str, object]:
        records, total_events = self.learning_store.list_events(status=status, limit=limit)
        return {
            "count": len(records),
            "total_events": total_events,
            "events": [lifecycle_event_public_view(item) for item in records],
        }

    def get_learning_event(self, event_id: str) -> dict[str, object]:
        event = self.learning_store.get_event(event_id)
        if not event:
            raise ValueError(f"Learning event not found: {event_id}")
        payload = deepcopy(event)
        payload["audit_trail"] = self.learning_store.list_audit(event_id=event_id, limit=1000)
        return payload

    def review_learning_event(self, event_id: str, payload: dict[str, object]) -> dict[str, object]:
        event = self.learning_store.get_event(event_id)
        if not event:
            raise ValueError(f"Learning event not found: {event_id}")

        current_status = str(event.get("status", ""))
        if current_status in {"Rejected", "Published"}:
            raise ValueError(f"Learning event {event_id} cannot be reviewed from status {current_status}.")

        decision = str(payload.get("decision", "")).strip().lower()
        decision_map = {
            "approve": "Approved",
            "approved": "Approved",
            "reject": "Rejected",
            "rejected": "Rejected",
            "request_changes": "NeedsRevision",
            "needs_revision": "NeedsRevision",
            "revise": "NeedsRevision",
        }
        next_status = decision_map.get(decision)
        if not next_status:
            raise ValueError("decision must be one of: approve, reject, request_changes")

        reviewer_id = self._optional_text(payload.get("reviewer_id")) or "reviewer"
        review_notes = self._optional_text(payload.get("review_notes")) or ""
        draft_title = self._optional_text(payload.get("draft_title"))
        draft_body = self._optional_text(payload.get("draft_body"))
        module = self._optional_text(payload.get("module"))
        category = self._optional_text(payload.get("category"))

        candidate_event = deepcopy(event)
        candidate_event["review_notes"] = review_notes
        if next_status == "Approved" and lifecycle_is_event_non_actionable(candidate_event):
            raise ValueError(
                "Review notes or query quality indicate non-actionable/gibberish input. "
                "Use reject or request_changes instead of approve."
            )

        if draft_title:
            event["draft_title"] = draft_title
        if draft_body:
            event["draft_body"] = draft_body
        if module:
            event["module"] = module
        if category:
            event["category"] = category

        event["status"] = next_status
        event["reviewed_by"] = reviewer_id
        event["reviewed_at_utc"] = lifecycle_utc_now()
        event["review_notes"] = review_notes
        self.learning_store.upsert_event(event)

        lifecycle_append_audit(
            self.learning_store,
            event_id=event_id,
            action="REVIEW_DECISION",
            actor=reviewer_id,
            details={
                "decision": decision,
                "status": next_status,
                "review_notes": review_notes,
            },
        )
        log_event(
            self.logger,
            "learning_event_reviewed",
            event_id=event_id,
            decision=decision,
            status=next_status,
            reviewer_id=reviewer_id,
        )
        return deepcopy(event)

    def publish_learning_event(self, event_id: str, payload: dict[str, object]) -> dict[str, object]:
        event = self.learning_store.get_event(event_id)
        if not event:
            raise ValueError(f"Learning event not found: {event_id}")

        status = str(event.get("status", ""))
        if status != "Approved":
            raise ValueError(
                f"Learning event {event_id} must be Approved before publish. Current status: {status}."
            )

        if lifecycle_is_event_non_actionable(event):
            raise ValueError(
                "Cannot publish non-actionable/gibberish learning event. "
                "Use reject or request_changes and provide a valid support scenario."
            )

        publisher_id = self._optional_text(payload.get("publisher_id")) or "publisher"
        publish_notes = self._optional_text(payload.get("publish_notes")) or ""
        merge_into_existing = self._optional_bool(
            payload.get("merge_into_existing"),
            default=True,
        )

        title = self._optional_text(payload.get("draft_title")) or str(event.get("draft_title", "")).strip()
        body = self._optional_text(payload.get("draft_body")) or str(event.get("draft_body", "")).strip()
        module = self._optional_text(payload.get("module")) or str(event.get("module", "")).strip()
        category = self._optional_text(payload.get("category")) or str(event.get("category", "")).strip()
        resolution = self._optional_text(event.get("resolution")) or ""

        if not title:
            title = f"Generated guidance from {event_id}"
        if not body:
            reason = str(event.get("reason", "")).strip()
            body = normalize_space(
                f"Draft generated from learning event {event_id}. "
                f"Reason: {reason}. Validate procedure and approval checklist before customer delivery."
            )
        if resolution and resolution not in body:
            body = normalize_space(f"Resolution: {resolution}\n\n{body}")[:4000]

        published_at = lifecycle_utc_now()
        canonical_question = self._optional_text(event.get("question_text")) or ""
        conversation_summary = self._optional_text(event.get("conversation_summary")) or ""

        kb_article_id: str
        updated_existing_kb = False
        if merge_into_existing:
            existing_id, existing_doc = self._find_existing_kb_for_event(event)
            if existing_id and existing_doc:
                updated_existing_kb = True
                kb_article_id = existing_id
                existing_meta = dict(existing_doc.metadata or {})
                related = list(existing_meta.get("related_questions") or [])
                if existing_meta.get("canonical_question") and existing_meta["canonical_question"] not in related:
                    related.append(existing_meta["canonical_question"])
                if canonical_question and canonical_question not in related:
                    related.append(canonical_question)
                new_section = normalize_space(
                    f"Additional Q&A:\nQ: {canonical_question}\nA: {body}"
                )
                merged_body = normalize_space(
                    f"{existing_doc.body}\n\n---\n\n{new_section}"
                )[:4000]
                body = merged_body
                title = existing_doc.title
                created_at = str(existing_meta.get("created_at", published_at))
                metadata = {
                    "origin": "LEARNING_EVENT",
                    "learning_event_id": event_id,
                    "canonical_question": canonical_question,
                    "related_questions": related,
                    "conversation_summary": conversation_summary,
                    "resolution": resolution,
                    "created_at": created_at,
                    "updated_at": published_at,
                    "published_by": publisher_id,
                    "ticket_number": event.get("ticket_number", ""),
                    "conversation_id": event.get("conversation_id", ""),
                }
                doc = KnowledgeDocument(
                    source_id=kb_article_id,
                    source_type="KB",
                    title=title,
                    body=body,
                    module=existing_doc.module or module,
                    category=existing_doc.category or category,
                    status="Active",
                    metadata=metadata,
                )
                log_event(
                    self.logger,
                    "learning_event_published_into_existing_kb",
                    event_id=event_id,
                    published_kb_article_id=kb_article_id,
                )
            else:
                kb_article_id = str(event.get("proposed_kb_article_id") or "").strip()
                if not kb_article_id:
                    kb_article_id = f"KB-GEN-{uuid4().hex[:10].upper()}"
                doc = KnowledgeDocument(
                    source_id=kb_article_id,
                    source_type="KB",
                    title=title,
                    body=body[:4000],
                    module=module,
                    category=category,
                    status="Active",
                    metadata={
                        "origin": "LEARNING_EVENT",
                        "learning_event_id": event_id,
                        "canonical_question": canonical_question,
                        "conversation_summary": conversation_summary,
                        "resolution": resolution,
                        "created_at": published_at,
                        "updated_at": published_at,
                        "published_by": publisher_id,
                        "ticket_number": event.get("ticket_number", ""),
                        "conversation_id": event.get("conversation_id", ""),
                    },
                )
        else:
            kb_article_id = str(event.get("proposed_kb_article_id") or "").strip()
            if not kb_article_id:
                kb_article_id = f"KB-GEN-{uuid4().hex[:10].upper()}"
            doc = KnowledgeDocument(
                source_id=kb_article_id,
                source_type="KB",
                title=title,
                body=body[:4000],
                module=module,
                category=category,
                status="Active",
                metadata={
                    "origin": "LEARNING_EVENT",
                    "learning_event_id": event_id,
                    "canonical_question": canonical_question,
                    "conversation_summary": conversation_summary,
                    "resolution": resolution,
                    "created_at": published_at,
                    "updated_at": published_at,
                    "published_by": publisher_id,
                    "ticket_number": event.get("ticket_number", ""),
                    "conversation_id": event.get("conversation_id", ""),
                },
            )
        self.published_kb_docs[kb_article_id] = doc
        self.learning_store.upsert_published_kb(doc, event_id=event_id)
        self._rebuild_index()

        lineage_record = {
            "lineage_id": f"LIN-{uuid4().hex[:10].upper()}",
            "event_id": event_id,
            "published_kb_article_id": kb_article_id,
            "source_type": "LEARNING_EVENT",
            "source_reference": {
                "conversation_id": event.get("conversation_id", ""),
                "ticket_number": event.get("ticket_number", ""),
                "trigger_request_id": event.get("request_id", ""),
            },
            "published_at_utc": published_at,
            "published_by": publisher_id,
            "publish_notes": publish_notes,
        }
        self.learning_store.insert_lineage(lineage_record)

        event["status"] = "Published"
        event["published_kb_article_id"] = kb_article_id
        event["published_at_utc"] = published_at
        event["published_by"] = publisher_id
        event["publish_notes"] = publish_notes
        event["draft_title"] = title
        event["draft_body"] = body[:4000]
        event["resolution"] = resolution
        event["module"] = module
        event["category"] = category
        event["conversation_summary"] = conversation_summary
        event["draft_summary"] = event.get("draft_summary") or normalize_space(
            f"Updated existing KB {kb_article_id} with new Q&A."
            if updated_existing_kb
            else f"Published KB {kb_article_id}. Resolution and context saved for retrieval."
        )
        self.learning_store.upsert_event(event)

        lifecycle_append_audit(
            self.learning_store,
            event_id=event_id,
            action="PUBLISHED",
            actor=publisher_id,
            details={
                "published_kb_article_id": kb_article_id,
                "publish_notes": publish_notes,
                "lineage_id": lineage_record["lineage_id"],
                "updated_existing_kb": updated_existing_kb,
            },
        )
        log_event(
            self.logger,
            "learning_event_published",
            event_id=event_id,
            published_kb_article_id=kb_article_id,
            lineage_id=lineage_record["lineage_id"],
            publisher_id=publisher_id,
            updated_existing_kb=updated_existing_kb,
        )

        return {
            "event": lifecycle_event_public_view(event),
            "lineage_record": deepcopy(lineage_record),
            "index_documents": len(self.knowledge_index.docs),
            "updated_existing_kb": updated_existing_kb,
        }

    def list_learning_lineage(self, limit: int = 100) -> dict[str, object]:
        clipped = self.learning_store.list_lineage(limit=limit)
        return {
            "count": len(clipped),
            "lineage_records": deepcopy(clipped),
        }

    def list_learning_audit(
        self,
        event_id: str | None = None,
        limit: int = 200,
    ) -> dict[str, object]:
        clipped = self.learning_store.list_audit(event_id=event_id, limit=limit)
        return {
            "count": len(clipped),
            "audit_events": deepcopy(clipped),
        }

    MERGE_INTO_EXISTING_KB_THRESHOLD = 0.55

    def _find_existing_kb_for_event(
        self,
        event: dict[str, object],
        merge_threshold: float | None = None,
    ) -> tuple[str | None, KnowledgeDocument | None]:
        """Find an existing published KB that matches this event's question (and module/category).
        Only considers KBs that originated from learning (LEARNING_EVENT). Returns (kb_article_id, doc)
        if the top match score >= threshold, else (None, None).
        """
        threshold = merge_threshold if merge_threshold is not None else self.MERGE_INTO_EXISTING_KB_THRESHOLD
        query = (event.get("question_text") or "").strip()
        if not query:
            return None, None
        module = (event.get("module") or "").strip()
        category = (event.get("category") or "").strip()
        results = self.knowledge_index.search(
            query=query,
            module=module,
            category=category,
            top_k=5,
            source_hint="KB",
            diversify=False,
        )
        for item in results:
            if item.doc.source_type != "KB":
                continue
            if item.doc.source_id not in self.published_kb_docs:
                continue
            meta = item.doc.metadata or {}
            if meta.get("origin") != "LEARNING_EVENT":
                continue
            if item.score >= threshold:
                return item.doc.source_id, self.published_kb_docs[item.doc.source_id]
        return None, None

    def _build_learning_event(
        self,
        request_id: str,
        answer_status: str,
        request: AnalysisRequest,
        retrieval_results,
        module: str,
        category: str,
        force_learning_recommendation: bool = False,
        conversation_row: dict | None = None,
        ticket_row: dict | None = None,
        llm_adjudicator=None,
    ) -> LearningEvent:
        if answer_status == "blocked":
            return LearningEvent(created=False)
        if not force_learning_recommendation:
            return LearningEvent(created=False)

        reason = (
            "Manual learning recommendation requested despite available references."
            if answer_status == "answered"
            else "Manual learning recommendation requested."
        )
        event = self.learning_engine.create_event(
            question_text=request.question_text,
            conversation_id=request.conversation_id,
            ticket_number=request.ticket_number,
            reason=reason,
        )
        draft_title = self._register_learning_event(
            request_id=request_id,
            event=event,
            request=request,
            retrieval_results=retrieval_results,
            module=module,
            category=category,
            conversation_row=conversation_row,
            ticket_row=ticket_row,
            llm_adjudicator=llm_adjudicator,
        )
        return LearningEvent(
            created=event.created,
            event_id=event.event_id,
            status=event.status,
            reason=event.reason,
            proposed_kb_article_id=event.proposed_kb_article_id,
            draft_summary=event.draft_summary,
            draft_title=draft_title,
        )

    def _register_learning_event(
        self,
        request_id: str,
        event: LearningEvent,
        request: AnalysisRequest,
        retrieval_results,
        module: str,
        category: str,
        conversation_row: dict | None = None,
        ticket_row: dict | None = None,
        llm_adjudicator=None,
    ) -> str | None:
        if not event.created or not event.event_id:
            return None

        top_references = []
        for item in retrieval_results[:5]:
            top_references.append(
                {
                    "source_id": item.doc.source_id,
                    "source_type": item.doc.source_type,
                    "title": item.doc.title,
                    "score": round(item.score, 3),
                }
            )

        resolution = ""
        if (request.resolution or "").strip():
            resolution = normalize_space((request.resolution or "").strip())[:4000]
        elif ticket_row:
            resolution = normalize_space((ticket_row.get("Resolution") or "").strip())[:4000]

        context_for_summary = ""
        if conversation_row:
            context_for_summary = (conversation_row.get("Issue_Summary") or "").strip()
        if not context_for_summary and request.transcript:
            context_for_summary = (request.transcript or "").strip()
        context_for_summary = (context_for_summary or "").strip()[:3000]

        # Draft title and summary come only from LLM (case intake); no other fallbacks
        draft_title = ""
        draft_summary = ""
        if llm_adjudicator and llm_adjudicator.is_available():
            ai_draft = llm_adjudicator.suggest_learning_draft_title_and_summary(
                question_text=request.question_text,
                context_text=context_for_summary,
                resolution=resolution,
            )
            if ai_draft:
                draft_title = (ai_draft.get("title") or "").strip()[:200]
                draft_summary = (ai_draft.get("summary") or "").strip()[:500]
        if not draft_title:
            draft_title = f"Knowledge update from {event.event_id}"
        if not draft_summary:
            draft_summary = event.draft_summary or ""

        if (request.module or "").strip():
            module = (request.module or "").strip()
        elif ticket_row and ticket_row.get("Module"):
            module = (ticket_row.get("Module") or "").strip()
        if (request.category or "").strip():
            category = (request.category or "").strip()
        elif ticket_row and ticket_row.get("Category"):
            category = (ticket_row.get("Category") or "").strip()

        draft_body_base = normalize_space(
            "Draft update generated from support interaction. "
            f"Question: {request.question_text}. "
            f"Observed issue context module={module or 'N/A'}, category={category or 'N/A'}. "
            "Add validated resolution steps, required inputs, and rollback checks before publishing."
        )
        if resolution:
            draft_body = normalize_space(f"Resolution: {resolution}\n\n{draft_body_base}")[:2000]
        else:
            draft_body = draft_body_base[:1200]

        conversation_summary = ""
        if context_for_summary and llm_adjudicator and llm_adjudicator.is_available():
            ai_summary = llm_adjudicator.summarize_issue_context(
                question_text=request.question_text,
                context_text=context_for_summary,
            )
            if ai_summary:
                conversation_summary = ai_summary[:2000]
        if not conversation_summary and context_for_summary:
            conversation_summary = normalize_space(context_for_summary)[:2000]

        record = {
            "event_id": event.event_id,
            "request_id": request_id,
            "status": event.status or "PendingReview",
            "created_at_utc": lifecycle_utc_now(),
            "reason": event.reason or "",
            "question_text": request.question_text,
            "conversation_id": request.conversation_id or "",
            "ticket_number": request.ticket_number or "",
            "module": module or "",
            "category": category or "",
            "answer_type_hint": request.answer_type_hint or "",
            "proposed_kb_article_id": event.proposed_kb_article_id or "",
            "draft_title": draft_title,
            "draft_body": draft_body,
            "draft_summary": draft_summary,
            "resolution": resolution,
            "conversation_summary": conversation_summary,
            "top_references": top_references,
            "reviewed_by": "",
            "reviewed_at_utc": "",
            "review_notes": "",
            "published_kb_article_id": "",
            "published_by": "",
            "published_at_utc": "",
            "publish_notes": "",
        }
        self.learning_store.upsert_event(record)
        lifecycle_append_audit(
            self.learning_store,
            event_id=event.event_id,
            action="EVENT_CREATED",
            actor="system",
            details={
                "request_id": request_id,
                "reason": event.reason or "",
                "top_reference_count": len(top_references),
            },
        )
        return draft_title

    def _bootstrap_state_from_dataset_if_empty(self) -> None:
        counts = self.learning_store.counts()
        kb_to_event: dict[str, str] = {}

        if counts.get("learning_events", 0) == 0 and self.learning_events_rows:
            for row in self.learning_events_rows:
                event_id = (row.get("Event_ID", "") or "").strip()
                if not event_id:
                    continue
                ticket_number = (row.get("Trigger_Ticket_Number", "") or "").strip()
                conversation_id = (row.get("Trigger_Conversation_ID", "") or "").strip()
                status = lifecycle_map_dataset_event_status(row.get("Final_Status", ""))
                proposed_kb_id = (row.get("Proposed_KB_Article_ID", "") or "").strip()
                draft_summary = (row.get("Draft_Summary", "") or "").strip()
                detected_gap = (row.get("Detected_Gap", "") or "").strip()
                timestamp = (row.get("Event_Timestamp", "") or "").strip()

                ticket_row = self.ticket_by_number.get(ticket_number, {})
                module = (ticket_row.get("Module", "") or "").strip()
                category = (ticket_row.get("Category", "") or "").strip()
                question_text = (ticket_row.get("Subject", "") or draft_summary or detected_gap or event_id).strip()

                top_references: list[dict[str, object]] = []
                script_id = (ticket_row.get("Script_ID", "") or "").strip()
                kb_article_id = (ticket_row.get("KB_Article_ID", "") or "").strip()
                if script_id:
                    top_references.append(
                        {"source_id": script_id, "source_type": "SCRIPT", "title": "", "score": 1.0}
                    )
                if kb_article_id:
                    top_references.append(
                        {"source_id": kb_article_id, "source_type": "KB", "title": "", "score": 1.0}
                    )
                if ticket_number:
                    top_references.append(
                        {
                            "source_id": ticket_number,
                            "source_type": "TICKET_RESOLUTION",
                            "title": "",
                            "score": 1.0,
                        }
                    )

                record = {
                    "event_id": event_id,
                    "request_id": f"BOOTSTRAP-{event_id}",
                    "status": status,
                    "created_at_utc": timestamp,
                    "reason": detected_gap,
                    "question_text": question_text,
                    "conversation_id": conversation_id,
                    "ticket_number": ticket_number,
                    "module": module,
                    "category": category,
                    "answer_type_hint": "SCRIPT",
                    "proposed_kb_article_id": proposed_kb_id,
                    "draft_title": question_text[:120] or f"Imported event {event_id}",
                    "draft_body": draft_summary[:1200] if draft_summary else detected_gap[:1200],
                    "draft_summary": draft_summary,
                    "resolution": (draft_summary or detected_gap or "")[:4000],
                    "conversation_summary": (draft_summary or detected_gap or "")[:2000],
                    "top_references": top_references,
                    "reviewed_by": (row.get("Reviewer_Role", "") or "").strip(),
                    "reviewed_at_utc": timestamp if status in {"Approved", "Rejected", "Published"} else "",
                    "review_notes": "",
                    "published_kb_article_id": proposed_kb_id if status == "Published" else "",
                    "published_by": "",
                    "published_at_utc": timestamp if status == "Published" else "",
                    "publish_notes": "",
                }
                self.learning_store.upsert_event(record)
                if proposed_kb_id:
                    kb_to_event[proposed_kb_id] = event_id

        if counts.get("lineage_records", 0) == 0 and self.kb_lineage_rows:
            for row in self.kb_lineage_rows:
                kb_article_id = (row.get("KB_Article_ID", "") or "").strip()
                source_type_raw = (row.get("Source_Type", "") or "").strip()
                source_id = (row.get("Source_ID", "") or "").strip()
                if not kb_article_id or not source_type_raw or not source_id:
                    continue

                event_id = kb_to_event.get(kb_article_id, "")
                timestamp = (row.get("Event_Timestamp", "") or "").strip()
                relationship = (row.get("Relationship", "") or "").strip()
                evidence = (row.get("Evidence_Snippet", "") or "").strip()
                source_type = lifecycle_normalize_lineage_source_type(source_type_raw)
                source_reference = {
                    "source_type": source_type_raw,
                    "source_id": source_id,
                    "relationship": relationship,
                    "evidence_snippet": evidence,
                }
                lineage_id = lifecycle_stable_lineage_id(
                    "|".join([kb_article_id, source_type_raw, source_id, timestamp])
                )
                self.learning_store.insert_lineage(
                    {
                        "lineage_id": lineage_id,
                        "event_id": event_id,
                        "published_kb_article_id": kb_article_id,
                        "source_type": source_type,
                        "source_reference": source_reference,
                        "published_at_utc": timestamp,
                        "published_by": "dataset_import",
                        "publish_notes": "Imported from KB_Lineage",
                    }
                )

        if counts.get("published_kb", 0) == 0:
            # Persist imported KB docs linked from learning events so runtime state survives restart.
            imported_events = self.learning_store.list_events(status=None, limit=10000)[0]
            event_by_kb: dict[str, str] = {}
            for record in imported_events:
                kb_id = str(record.get("proposed_kb_article_id", "")).strip()
                status = str(record.get("status", "")).strip()
                if kb_id and status in {"Approved", "Published"}:
                    event_by_kb[kb_id] = str(record.get("event_id", "")).strip()

            if event_by_kb:
                for doc in self.base_docs:
                    if doc.source_type != "KB":
                        continue
                    event_id = event_by_kb.get(doc.source_id, "")
                    if not event_id:
                        continue
                    self.learning_store.upsert_published_kb(doc, event_id=event_id)

    def _current_docs(self) -> list[KnowledgeDocument]:
        by_key: dict[tuple[str, str], KnowledgeDocument] = {}
        for doc in self.base_docs:
            by_key[(doc.source_type, doc.source_id)] = doc
        for doc in self.published_kb_docs.values():
            by_key[(doc.source_type, doc.source_id)] = doc
        return list(by_key.values())

    def _rebuild_index(self) -> None:
        self.knowledge_index = KnowledgeIndex(self._current_docs())

    @staticmethod
    def _default_state_db_path() -> str:
        backend_dir = Path(__file__).resolve().parent.parent
        return str(backend_dir / "supportmind_state.db")

    def _answer_synthesis_skip_reason(
        self,
        answer,
        retrieval_results: list,
        llm_usage: dict[str, int],
    ) -> str:
        """Infer why the answer synthesis agent was skipped (for trace details)."""
        if answer.status != "answered":
            return "answer status is not answered (agent only runs when status is answered)"
        if not self.llm_adjudicator.is_available():
            return "LLM not available"
        if not self.llm_adjudicator.enable_answer_agent:
            return "answer synthesis agent disabled"
        if llm_usage.get("calls", 0) >= llm_usage.get("budget", 0):
            return "LLM call budget exhausted"
        if not retrieval_results:
            return "no retrieval results"
        return "LLM returned no output (e.g. API error or empty response)"

    @staticmethod
    def _trace_step(
        trace: list[dict[str, object]],
        agent: str,
        status: str,
        summary: str,
        details: dict[str, object] | None = None,
    ) -> None:
        trace.append(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "agent": agent,
                "status": status,
                "summary": summary,
                "details": details or {},
            }
        )

    @staticmethod
    def _optional_text(value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _optional_bool(value: object, default: bool = False) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        text = str(value).strip().lower()
        if text in {"1", "true", "yes", "y", "on"}:
            return True
        if text in {"0", "false", "no", "n", "off"}:
            return False
        return default
