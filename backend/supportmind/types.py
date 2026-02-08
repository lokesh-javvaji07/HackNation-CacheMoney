from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class AnalysisRequest:
    question_text: str
    conversation_id: str | None = None
    ticket_number: str | None = None
    transcript: str | None = None
    answer_type_hint: str | None = None
    force_learning_recommendation: bool = False
    module: str | None = None
    category: str | None = None
    resolution: str | None = None


@dataclass
class Citation:
    source_id: str
    source_type: str
    title: str
    score: float
    details: str = ""  # How ticket was resolved, script used, or KB content


@dataclass
class AnswerOption:
    source_id: str
    source_type: str
    title: str
    score: float
    reason: str
    reason_codes: list[str] = field(default_factory=list)
    confidence_band: str = "Low"


@dataclass
class AnswerResult:
    status: str
    text: str
    confidence: float
    citations: list[Citation] = field(default_factory=list)
    options: list[AnswerOption] = field(default_factory=list)
    selection_mode: str = "single"
    ambiguity_reason: str | None = None


@dataclass
class RiskFlag:
    code: str
    severity: str
    message: str
    evidence: str


@dataclass
class RiskAssessment:
    decision: str
    flags: list[RiskFlag] = field(default_factory=list)


@dataclass
class LearningEvent:
    created: bool
    event_id: str | None = None
    status: str | None = None
    reason: str | None = None
    proposed_kb_article_id: str | None = None
    draft_summary: str | None = None
    draft_title: str | None = None


@dataclass
class QASummary:
    overall_weighted_score: str
    leader_action_required: str
    qa_recommendation: str
    contact_summary: str
    case_summary: str
    evaluation_mode: str = "Both"
    qa_prompt_loaded: bool = False
    qa_prompt_checksum: str = ""
    tracking_items: list[str] = field(default_factory=list)


@dataclass
class AnalysisResponse:
    request_id: str
    answer: AnswerResult
    risk_assessment: RiskAssessment
    learning_event: LearningEvent
    qa_summary: QASummary
    agent_trace: list[dict[str, Any]] = field(default_factory=list)
    llm_outputs: dict[str, Any] = field(default_factory=dict)
    path_comparison: dict[str, Any] = field(default_factory=dict)


@dataclass
class KnowledgeDocument:
    source_id: str
    source_type: str
    title: str
    body: str
    module: str
    category: str
    status: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class RetrievalResult:
    doc: KnowledgeDocument
    score: float
    matched_terms: list[str]
