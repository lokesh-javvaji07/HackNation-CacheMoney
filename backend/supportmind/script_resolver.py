from __future__ import annotations

import math
from dataclasses import dataclass

from .entity_extractor import ENTITY_TO_PLACEHOLDERS, PLACEHOLDER_TO_ENTITY, EntityExtractor
from .retrieval import extract_placeholders, script_signal_terms


@dataclass
class ScriptResolutionOption:
    source_id: str
    title: str
    deterministic_score: float
    retrieval_score: float
    reason_codes: list[str]
    reason: str
    confidence_band: str


@dataclass
class ScriptResolutionResult:
    options: list[ScriptResolutionOption]
    ambiguous: bool
    ambiguity_reason: str | None
    hard_constraints_active: bool = False
    hard_constraints_unmet: bool = False


@dataclass
class _CandidateState:
    option: ScriptResolutionOption
    hard_missing: set[str]


class ScriptResolver:
    def __init__(
        self,
        shortlist_size: int = 5,
        ambiguity_margin: float = 6.0,
    ) -> None:
        self.shortlist_size = max(1, shortlist_size)
        self.ambiguity_margin = max(0.0, ambiguity_margin)
        self.entity_extractor = EntityExtractor()
        self.hard_gated_entities = {
            "LEASE",
            "UNIT",
            "CERTIFICATION",
            "RESIDENT_MEMBER",
            "RESIDENT_HOUSEHOLD",
            "PROPERTY",
        }

    def resolve(
        self,
        query_text: str,
        script_candidates,
        module: str,
        category: str,
    ) -> ScriptResolutionResult:
        if not script_candidates:
            return ScriptResolutionResult(
                options=[],
                ambiguous=False,
                ambiguity_reason=None,
                hard_constraints_active=False,
                hard_constraints_unmet=False,
            )

        query_placeholders = extract_placeholders(query_text)
        query_terms = script_signal_terms(query_text)
        entity_signals = self.entity_extractor.extract(query_text)

        required_hard = {
            signal.entity_type
            for signal in entity_signals
            if signal.explicit and signal.entity_type in self.hard_gated_entities
        }
        mapped_placeholders = set(PLACEHOLDER_TO_ENTITY.keys())
        required_exact_placeholders = {
            placeholder
            for placeholder in query_placeholders
            if placeholder not in mapped_placeholders
        }
        required_soft = {
            signal.entity_type
            for signal in entity_signals
            if (not signal.explicit and signal.confidence >= 0.75)
        }

        states: list[_CandidateState] = []

        for item in script_candidates:
            doc = item.doc
            metadata = doc.metadata or {}
            inputs = str(metadata.get("inputs", ""))
            purpose = str(metadata.get("purpose", ""))
            context_usage = int(metadata.get("context_usage_count", 0) or 0)
            usage_count = int(metadata.get("usage_count", 0) or 0)

            candidate_terms = script_signal_terms(
                " ".join([doc.title, doc.module, doc.category, inputs, purpose, doc.body[:800]])
            )
            candidate_placeholders = extract_placeholders(inputs + " " + doc.body)
            candidate_entities = self._entities_from_placeholders(candidate_placeholders)

            score = 0.0
            reason_codes: list[str] = []

            module_match = bool(module and doc.module and module.lower() == doc.module.lower())
            category_match = bool(category and doc.category and category.lower() == doc.category.lower())

            if module_match:
                score += 24.0
                reason_codes.append("MODULE_EXACT_MATCH")
            if category_match:
                score += 22.0
                reason_codes.append("CATEGORY_EXACT_MATCH")

            if query_placeholders:
                overlap = query_placeholders.intersection(candidate_placeholders)
                if overlap:
                    overlap_score = min(20.0, 5.0 * len(overlap))
                    score += overlap_score
                    reason_codes.append(f"PLACEHOLDER_OVERLAP_{len(overlap)}")
                else:
                    score -= 8.0
                    reason_codes.append("PLACEHOLDER_MISMATCH")
            else:
                overlap = set()

            if query_terms:
                overlap_terms = query_terms.intersection(candidate_terms)
                if overlap_terms:
                    term_score = min(16.0, 2.0 * len(overlap_terms))
                    score += term_score
                    reason_codes.append(f"TERM_SIGNAL_MATCH_{len(overlap_terms)}")

            hard_missing = required_hard.difference(candidate_entities)
            exact_missing = required_exact_placeholders.difference(candidate_placeholders)
            if exact_missing:
                hard_missing = set(hard_missing).union({f"EXACT_{value}" for value in exact_missing})

            if required_hard or required_exact_placeholders:
                if hard_missing:
                    score -= min(18.0, 6.0 * len(hard_missing))
                    reason_codes.append("HARD_ENTITY_MISMATCH")
                else:
                    score += 8.0
                    reason_codes.append("HARD_ENTITY_COMPATIBLE")

            if required_soft:
                soft_overlap = required_soft.intersection(candidate_entities)
                if soft_overlap:
                    score += min(6.0, 2.0 * len(soft_overlap))
                    reason_codes.append("SOFT_ENTITY_MATCH")
                else:
                    score -= 2.0
                    reason_codes.append("SOFT_ENTITY_MISS")

            retrieval_component = min(20.0, item.score * 20.0)
            score += retrieval_component
            reason_codes.append("RETRIEVAL_SIGNAL")

            if context_usage > 0:
                score += min(10.0, 2.5 * math.log1p(context_usage))
                reason_codes.append("CONTEXT_USAGE_PRIOR")
            elif usage_count > 0:
                score += min(6.0, 1.5 * math.log1p(usage_count))
                reason_codes.append("GLOBAL_USAGE_PRIOR")

            score = max(0.0, min(100.0, score))

            confidence_band = "Low"
            if score >= 80.0:
                confidence_band = "High"
            elif score >= 60.0:
                confidence_band = "Medium"

            reason = self._reason_text(
                module_match=module_match,
                category_match=category_match,
                placeholder_count=len(overlap),
                retrieval_score=item.score,
                context_usage=context_usage,
                usage_count=usage_count,
                hard_missing=hard_missing,
            )

            option = ScriptResolutionOption(
                source_id=doc.source_id,
                title=doc.title,
                deterministic_score=round(score, 2),
                retrieval_score=round(item.score, 3),
                reason_codes=reason_codes,
                reason=reason,
                confidence_band=confidence_band,
            )
            states.append(_CandidateState(option=option, hard_missing=hard_missing))

        states.sort(
            key=lambda row: (row.option.deterministic_score, row.option.retrieval_score),
            reverse=True,
        )

        ambiguity_reason = None
        hard_constraints_active = bool(required_hard or required_exact_placeholders)
        hard_constraints_unmet = False
        if hard_constraints_active:
            compatible = [row for row in states if not row.hard_missing]
            if compatible:
                states = compatible
            else:
                hard_constraints_unmet = True
                required_constraints = sorted(required_hard) + [
                    f"EXACT_{placeholder}" for placeholder in sorted(required_exact_placeholders)
                ]
                ambiguity_reason = (
                    "No candidate fully satisfies explicit entity constraints "
                    f"({', '.join(required_constraints)}); analyst confirmation required."
                )

        shortlist = [row.option for row in states[: self.shortlist_size]]

        ambiguous = False
        if ambiguity_reason:
            ambiguous = True

        if not ambiguous and len(shortlist) > 1:
            delta = shortlist[0].deterministic_score - shortlist[1].deterministic_score
            if delta <= self.ambiguity_margin:
                ambiguous = True
                ambiguity_reason = (
                    "Top script candidates are within deterministic margin; analyst confirmation required."
                )

        if shortlist and shortlist[0].confidence_band == "Low":
            ambiguous = True
            ambiguity_reason = (
                "Top script candidate confidence is Low; analyst confirmation required."
            )

        return ScriptResolutionResult(
            options=shortlist,
            ambiguous=ambiguous,
            ambiguity_reason=ambiguity_reason,
            hard_constraints_active=hard_constraints_active,
            hard_constraints_unmet=hard_constraints_unmet,
        )

    @staticmethod
    def _entities_from_placeholders(placeholders: set[str]) -> set[str]:
        entities: set[str] = set()
        for entity, mapped in ENTITY_TO_PLACEHOLDERS.items():
            if placeholders.intersection(mapped):
                entities.add(entity)
        return entities

    @staticmethod
    def _reason_text(
        module_match: bool,
        category_match: bool,
        placeholder_count: int,
        retrieval_score: float,
        context_usage: int,
        usage_count: int,
        hard_missing: set[str],
    ) -> str:
        parts: list[str] = []

        if module_match:
            parts.append("module match")
        if category_match:
            parts.append("category match")
        if placeholder_count > 0:
            parts.append(f"placeholder overlap={placeholder_count}")

        if hard_missing:
            parts.append(f"missing hard entities={','.join(sorted(hard_missing))}")

        parts.append(f"retrieval={retrieval_score:.3f}")

        if context_usage > 0:
            parts.append(f"context usage={context_usage}")
        elif usage_count > 0:
            parts.append(f"global usage={usage_count}")

        return "; ".join(parts)
