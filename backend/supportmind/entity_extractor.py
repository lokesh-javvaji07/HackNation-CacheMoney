from __future__ import annotations

from dataclasses import dataclass
import re

PLACEHOLDER_PATTERN = re.compile(r"<([A-Z0-9_]+)>")

PLACEHOLDER_TO_ENTITY = {
    "LEASE_ID": "LEASE",
    "RESIDENT_MEMBER_LEASE_ID": "LEASE",
    "UNIT": "UNIT",
    "CERTIFICATION_ID": "CERTIFICATION",
    "RESIDENT_MEMBER_ID": "RESIDENT_MEMBER",
    "RESIDENT_HOUSEHOLD_ID": "RESIDENT_HOUSEHOLD",
    "PROPERTY_ID": "PROPERTY",
    "PROPERTY_NAME": "PROPERTY",
    "SITE_ID": "PROPERTY",
    "SITE_NAME": "PROPERTY",
    "PHONE": "PHONE",
    "SUPPORT_PHONE": "PHONE",
    "AMOUNT": "AMOUNT",
    "DATE": "DATE",
    "DATETIME": "DATE",
    "VALUE": "VALUE",
}

ENTITY_TO_PLACEHOLDERS = {
    "LEASE": {"LEASE_ID", "RESIDENT_MEMBER_LEASE_ID"},
    "UNIT": {"UNIT"},
    "CERTIFICATION": {"CERTIFICATION_ID"},
    "RESIDENT_MEMBER": {"RESIDENT_MEMBER_ID", "RESIDENT_MEMBER_LEASE_ID"},
    "RESIDENT_HOUSEHOLD": {"RESIDENT_HOUSEHOLD_ID"},
    "PROPERTY": {"PROPERTY_ID", "PROPERTY_NAME", "SITE_ID", "SITE_NAME"},
    "PHONE": {"PHONE", "SUPPORT_PHONE"},
    "AMOUNT": {"AMOUNT"},
    "DATE": {"DATE", "DATETIME"},
    "VALUE": {"VALUE"},
}

KEYWORD_PATTERNS = {
    "LEASE": [r"\blease\b", r"residentmemberlease"],
    "UNIT": [r"\bunit\b", r"\bmove-in-out\b", r"move in out"],
    "CERTIFICATION": [r"\bcertification\b", r"\bcertifications\b"],
    "RESIDENT_MEMBER": [r"resident member", r"residentmember"],
    "RESIDENT_HOUSEHOLD": [r"resident household", r"residenthousehold"],
    "PROPERTY": [r"\bproperty\b", r"\bsite\b"],
    "PHONE": [r"\bphone\b", r"\bcall\b", r"\bcallback\b"],
    "AMOUNT": [r"\bamount\b", r"\bcurrency\b", r"\bbalance\b"],
    "DATE": [r"\bdate\b", r"\bdatetime\b", r"\bschedule\b"],
    "VALUE": [r"\bvalue\b"],
}


@dataclass
class EntitySignal:
    entity_type: str
    confidence: float
    explicit: bool
    evidence: str
    source: str


class EntityExtractor:
    def extract(self, text: str) -> list[EntitySignal]:
        payload = text or ""
        payload_lower = payload.lower()
        by_entity: dict[str, EntitySignal] = {}

        # High-confidence explicit entity markers from placeholders.
        for match in PLACEHOLDER_PATTERN.finditer(payload.upper()):
            placeholder = match.group(1)
            entity = PLACEHOLDER_TO_ENTITY.get(placeholder)
            if not entity:
                continue
            signal = EntitySignal(
                entity_type=entity,
                confidence=1.0,
                explicit=True,
                evidence=f"<{placeholder}>",
                source="placeholder",
            )
            by_entity[entity] = signal

        # Medium-confidence semantic hints from free text.
        for entity, patterns in KEYWORD_PATTERNS.items():
            if entity in by_entity:
                continue
            for pattern in patterns:
                if re.search(pattern, payload_lower):
                    by_entity[entity] = EntitySignal(
                        entity_type=entity,
                        confidence=0.72,
                        explicit=False,
                        evidence=pattern,
                        source="keyword",
                    )
                    break

        return sorted(by_entity.values(), key=lambda item: (item.explicit, item.confidence), reverse=True)
