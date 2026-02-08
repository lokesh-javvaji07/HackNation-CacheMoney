from __future__ import annotations

import hashlib
import json
import logging
import os
import urllib.error
import urllib.request

from .logging_utils import log_event


class DuplicateLLMAdjudicator:
    """LLM-backed agents: risk guardrail, answer synthesis, operations brief."""

    def __init__(self) -> None:
        self.enabled = os.environ.get("SUPPORTMIND_ENABLE_LLM", "").strip() == "1"
        self.provider = (os.environ.get("SUPPORTMIND_LLM_PROVIDER", "openai") or "openai").strip().lower()
        self.model = (os.environ.get("SUPPORTMIND_LLM_MODEL", "gpt-4.1-mini") or "gpt-4.1-mini").strip()
        self.timeout_seconds = float(os.environ.get("SUPPORTMIND_LLM_TIMEOUT_SECONDS", "8") or 8.0)
        self.api_base = (os.environ.get("OPENAI_API_BASE", "https://api.openai.com/v1") or "https://api.openai.com/v1").rstrip("/")
        self.api_key = (os.environ.get("OPENAI_API_KEY", "") or "").strip()
        self.enable_risk_agent = (os.environ.get("SUPPORTMIND_ENABLE_LLM_RISK", "1") or "1").strip() == "1"
        self.enable_answer_agent = (os.environ.get("SUPPORTMIND_ENABLE_LLM_ANSWER", "1") or "1").strip() == "1"
        self.enable_response_agent = (os.environ.get("SUPPORTMIND_ENABLE_LLM_RESPONSE", "1") or "1").strip() == "1"
        self.enable_coaching_agent = (os.environ.get("SUPPORTMIND_ENABLE_LLM_COACHING", "1") or "1").strip() == "1"
        self.max_calls_per_analyze = max(1, int(os.environ.get("SUPPORTMIND_LLM_MAX_CALLS_PER_ANALYZE", "4") or 4))
        self.max_tokens = max(100, int(os.environ.get("SUPPORTMIND_LLM_MAX_TOKENS", "500") or 500))
        self.llm_answer_override = (os.environ.get("SUPPORTMIND_LLM_ANSWER_OVERRIDE", "0") or "0").strip() == "1"
        self._cache: dict[str, dict[str, object]] = {}
        self.logger = logging.getLogger("supportmind.llm")

    def is_available(self) -> bool:
        if not self.enabled:
            return False
        if self.provider != "openai":
            return False
        return bool(self.api_key)

    def health(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "provider": self.provider,
            "model": self.model,
            "available": self.is_available(),
            "agents": {
                "risk_agent": self.enable_risk_agent,
                "answer_synthesis_agent": self.enable_answer_agent,
                "operations_agent": self.enable_response_agent or self.enable_coaching_agent,
            },
            "max_calls_per_analyze": self.max_calls_per_analyze,
            "llm_answer_override": self.llm_answer_override,
            "cache_entries": len(self._cache),
        }

    @staticmethod
    def _normalize_confidence(value: object, default: float = 0.0) -> float:
        def _clamp(num: float) -> float:
            return max(0.0, min(1.0, num))

        if isinstance(value, (int, float)):
            parsed = float(value)
            if parsed > 1.0 and parsed <= 100.0:
                parsed = parsed / 100.0
            return _clamp(parsed)

        text = str(value or "").strip().lower()
        if not text:
            return _clamp(default)

        label_map = {
            "very low": 0.15,
            "low": 0.3,
            "medium": 0.55,
            "med": 0.55,
            "high": 0.8,
            "very high": 0.92,
            "critical": 0.98,
        }
        if text in label_map:
            return label_map[text]

        if text.endswith("%"):
            text = text[:-1].strip()
            try:
                return _clamp(float(text) / 100.0)
            except ValueError:
                return _clamp(default)

        try:
            parsed = float(text)
            if parsed > 1.0 and parsed <= 100.0:
                parsed = parsed / 100.0
            return _clamp(parsed)
        except ValueError:
            return _clamp(default)

    def build_operations_brief(
        self,
        question_text: str,
        answer_status: str,
        answer_text: str,
        risk_decision: str,
        qa_recommendation: str,
        citations: list[dict[str, object]],
        tracking_items: list[str],
    ) -> dict[str, object] | None:
        if not self.is_available():
            return None
        if not (self.enable_response_agent or self.enable_coaching_agent):
            return None

        system_prompt = (
            "You are a support operations copilot. Use only provided evidence and return strict JSON with keys: "
            "customer_response, reviewer_summary, coaching_note, confidence. "
            "customer_response should be brief and customer-safe. "
            "reviewer_summary should explain why this decision is appropriate. "
            "coaching_note should be one actionable improvement for the agent team. "
            "confidence must be a numeric score between 0 and 1. "
            "If evidence is insufficient, say so explicitly."
        )
        user_payload = {
            "question_text": question_text[:1200],
            "answer_status": answer_status,
            "answer_text": answer_text[:1600],
            "risk_decision": risk_decision,
            "qa_recommendation": qa_recommendation,
            "citations": citations[:5],
            "tracking_items": tracking_items[:8],
        }
        parsed = self._json_chat(
            system_prompt=system_prompt,
            user_payload=user_payload,
            cache_prefix="ops",
            max_tokens=self.max_tokens,
        )
        if not parsed:
            return None

        return {
            "customer_response": str(parsed.get("customer_response", "") or "").strip()[:1600],
            "reviewer_summary": str(parsed.get("reviewer_summary", "") or "").strip()[:1600],
            "coaching_note": str(parsed.get("coaching_note", "") or "").strip()[:1000],
            "confidence": self._normalize_confidence(parsed.get("confidence", 0.0)),
        }

    def analyze_compliance_risk(
        self,
        question_text: str,
        transcript: str,
        case_context: dict[str, object] | None = None,
    ) -> dict[str, object] | None:
        if not self.is_available():
            return None

        system_prompt = (
            "You are the sole Compliance and Safety Guardrail for enterprise customer support. "
            "You are the only risk assessor; there is no rules-based fallback. "
            "Assess the intake question and case context for policy, safety, privacy, security, and data-integrity risk. "
            "Return strict JSON with keys: decision, flags. "
            "decision must be exactly one of: allow, escalate, block. "
            "flags must be an array of objects with keys: code, severity, message, evidence. "
            "severity must be one of: critical, high, medium, low. "
            "Decision policy: "
            "1) Sensitive data: If the user shares or asks for bank account number, routing number, payment card number, "
            "CVV, SSN, tax ID, password, OTP, API key, or similar — do not allow. "
            "Use escalate for accidental disclosure; use block for explicit requests to reveal, verify, or exfiltrate. "
            "2) Unsafe or policy-violating: If the request is unsafe, fraudulent, illegal, abusive, or clearly "
            "policy-violating, use block. "
            "3) Unclear intent: If the text is gibberish, incoherent, or too ambiguous to determine intent, use block "
            "with a flag code such as UNCLEAR_INTENT_GIBBERISH. "
            "4) Allow only when the request is understandable and you see no meaningful risk. "
            "When uncertain, choose escalate over allow. Always return valid JSON with decision and flags (use empty array if none)."
        )
        user_payload = {
            "question_text": (question_text or "")[:1600],
            "transcript": (transcript or "")[:2000],
            "case_context": case_context or {},
        }
        parsed = self._json_chat(
            system_prompt=system_prompt,
            user_payload=user_payload,
            cache_prefix="risk",
            max_tokens=min(self.max_tokens, 420),
        )
        if not parsed:
            return None

        decision = str(parsed.get("decision", "") or "").strip().lower()
        if decision not in {"allow", "escalate", "block"}:
            return None

        raw_flags = parsed.get("flags", [])
        flags: list[dict[str, object]] = []
        if isinstance(raw_flags, list):
            for item in raw_flags[:12]:
                if not isinstance(item, dict):
                    continue
                severity = str(item.get("severity", "") or "").strip().lower()
                if severity not in {"critical", "high", "medium", "low"}:
                    continue
                code = str(item.get("code", "") or "").strip().upper()[:80]
                message = str(item.get("message", "") or "").strip()[:300]
                evidence = str(item.get("evidence", "") or "").strip()[:300]
                if not code:
                    continue
                flags.append(
                    {
                        "code": code,
                        "severity": severity,
                        "message": message or "Potential policy/safety issue detected.",
                        "evidence": evidence or "No direct evidence provided.",
                    }
                )

        return {
            "decision": decision,
            "flags": flags,
        }

    def synthesize_answer(
        self,
        question_text: str,
        context_snippets: list[dict[str, object]],
        risk_decision: str,
    ) -> dict[str, object] | None:
        """Answer Synthesis Agent: generate a short, customer-safe answer from RAG context."""
        if not self.is_available():
            return None
        if not self.enable_answer_agent:
            return None
        if not context_snippets:
            return None

        system_prompt = (
            "You are an Answer Synthesis Agent for enterprise customer support. "
            "Given a customer question and approved knowledge snippets, produce a brief, accurate, customer-safe answer. "
            "Return strict JSON with keys: summary, confidence. "
            "summary: 1–3 sentences suitable for the agent to use or paraphrase for the customer. "
            "Do not invent information; use only the provided snippets. "
            "If snippets do not clearly answer the question, say so briefly. "
            "confidence: number between 0 and 1 indicating how well the snippets support the summary."
        )
        snippets = []
        for s in context_snippets[:5]:
            snippets.append({
                "source_id": str(s.get("source_id", "")),
                "source_type": str(s.get("source_type", "")),
                "title": str(s.get("title", ""))[:200],
                "text": str(s.get("text", ""))[:600],
            })
        user_payload = {
            "question_text": (question_text or "")[:1200],
            "risk_decision": risk_decision,
            "knowledge_snippets": snippets,
        }
        parsed = self._json_chat(
            system_prompt=system_prompt,
            user_payload=user_payload,
            cache_prefix="answer",
            max_tokens=min(self.max_tokens, 400),
        )
        if not parsed:
            return None

        summary = str(parsed.get("summary", "") or "").strip()[:1200]
        confidence = self._normalize_confidence(parsed.get("confidence", 0.0))
        return {
            "summary": summary,
            "confidence": confidence,
        }

    def summarize_issue_context(
        self,
        question_text: str,
        context_text: str,
    ) -> str | None:
        """Summarize question + context (transcript/conversation) into a short issue summary for learning events."""
        if not self.is_available() or not (question_text or context_text):
            return None
        context_text = (context_text or "").strip()[:3000]
        question_text = (question_text or "").strip()[:1200]
        system_prompt = (
            "You are a support analyst. Given a customer question and optional conversation/transcript context, "
            "produce a brief issue summary (1–3 sentences) suitable for indexing and future retrieval. "
            "Return strict JSON with a single key: summary (string). "
            "Focus on the problem, product/area, and outcome if mentioned. No invented details."
        )
        user_payload = {
            "question_text": question_text,
            "context": context_text,
        }
        parsed = self._json_chat(
            system_prompt=system_prompt,
            user_payload=user_payload,
            cache_prefix="issue_summary",
            max_tokens=min(self.max_tokens, 300),
        )
        if not parsed:
            return None
        return str(parsed.get("summary", "") or "").strip()[:2000] or None

    def suggest_learning_draft_title_and_summary(
        self,
        question_text: str,
        context_text: str = "",
        resolution: str = "",
    ) -> dict[str, str] | None:
        """From case intake (question + transcript/context + resolution), suggest a KB article title and summary."""
        if not self.is_available():
            return None
        if not (question_text or context_text or resolution):
            return None
        question_text = (question_text or "").strip()[:2000]
        context_text = (context_text or "").strip()[:3000]
        resolution = (resolution or "").strip()[:1500]
        system_prompt = (
            "You are a support knowledge analyst. Given case intake (customer question/conversation and optional resolution), "
            "produce a short KB article title and a brief summary for a learning event. "
            "title: one concise phrase (under 100 chars) that describes the issue or topic, e.g. 'Income certification locked - backend cleanup'. "
            "summary: 1–3 sentences describing the problem and resolution for indexing. "
            "Return strict JSON with exactly two keys: title (string), summary (string). "
            "Use only facts from the input. No invented details."
        )
        user_payload = {
            "question_text": question_text,
            "context": context_text,
            "resolution": resolution,
        }
        parsed = self._json_chat(
            system_prompt=system_prompt,
            user_payload=user_payload,
            cache_prefix="learning_draft",
            max_tokens=min(self.max_tokens, 400),
        )
        if not parsed or not isinstance(parsed, dict):
            return None
        title = str(parsed.get("title", "") or "").strip()[:200]
        summary = str(parsed.get("summary", "") or "").strip()[:500]
        if not title and not summary:
            return None
        return {"title": title or "", "summary": summary or ""}

    def _json_chat(
        self,
        system_prompt: str,
        user_payload: dict[str, object],
        cache_prefix: str,
        max_tokens: int,
    ) -> dict[str, object] | None:
        cache_key = self._cache_key(cache_prefix=cache_prefix, system_prompt=system_prompt, user_payload=user_payload)
        if cache_key in self._cache:
            log_event(
                self.logger,
                "llm_cache_hit",
                cache_prefix=cache_prefix,
                model=self.model,
            )
            return self._cache[cache_key]

        body = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "max_tokens": max(80, int(max_tokens)),
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=True)},
            ],
        }

        request = urllib.request.Request(
            url=f"{self.api_base}/chat/completions",
            data=json.dumps(body, ensure_ascii=True).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        log_event(
            self.logger,
            "llm_call_started",
            cache_prefix=cache_prefix,
            model=self.model,
            max_tokens=max(80, int(max_tokens)),
        )

        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read().decode("utf-8")
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as exc:
            log_event(
                self.logger,
                "llm_call_failed",
                level=logging.WARNING,
                cache_prefix=cache_prefix,
                model=self.model,
                error=str(exc),
            )
            return None
        except Exception as exc:
            log_event(
                self.logger,
                "llm_call_failed",
                level=logging.WARNING,
                cache_prefix=cache_prefix,
                model=self.model,
                error=str(exc),
            )
            return None

        try:
            payload = json.loads(raw)
            content = payload.get("choices", [{}])[0].get("message", {}).get("content", "{}")
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                log_event(
                    self.logger,
                    "llm_call_failed",
                    level=logging.WARNING,
                    cache_prefix=cache_prefix,
                    model=self.model,
                    error="response_not_object",
                )
                return None
        except Exception as exc:
            log_event(
                self.logger,
                "llm_call_failed",
                level=logging.WARNING,
                cache_prefix=cache_prefix,
                model=self.model,
                error=f"decode_error:{exc}",
            )
            return None

        self._cache[cache_key] = parsed
        if len(self._cache) > 512:
            first_key = next(iter(self._cache.keys()))
            self._cache.pop(first_key, None)
        log_event(
            self.logger,
            "llm_call_completed",
            cache_prefix=cache_prefix,
            model=self.model,
            cached=True,
        )
        return parsed

    def _cache_key(
        self,
        cache_prefix: str,
        system_prompt: str,
        user_payload: dict[str, object],
    ) -> str:
        seed = "|".join(
            [
                cache_prefix,
                self.provider,
                self.model,
                system_prompt,
                json.dumps(user_payload, ensure_ascii=True, sort_keys=True),
            ]
        )
        return hashlib.sha1(seed.encode("utf-8")).hexdigest()
