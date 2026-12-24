"""Reversible PII masking vault for LLM prompts and traces."""

import re
from dataclasses import dataclass, field

_PHONE_RE = re.compile(r"(?<![A-Za-z0-9])(?:\+91[\-\s]?|91[\-\s]?)?[6-9]\d{9}(?![A-Za-z0-9])")
_EMAIL_UPI_RE = re.compile(r"\b[\w.\-+]+@[\w.\-]+\b")
_UNIT_RE = re.compile(
    r"\b((?:Flat|House|Plot|H\.?\s*No\.?|Door|Apartment|Apt|Room|Bldg|Tower)\s*(?:No\.?\s*)?[A-Za-z0-9\-\/]+|[A-Z]-\d{1,4})\b",
    re.IGNORECASE,
)


@dataclass
class PIIVault:
    """Per-request reversible vault ensuring raw PII never enters LLM prompts or logs."""

    mapping: dict[str, str] = field(default_factory=dict)
    reverse: dict[str, str] = field(default_factory=dict)
    known_literals: list[str] = field(default_factory=list)

    def register_known(self, label: str, value: str | None) -> None:
        if not value or not value.strip():
            return
        cleaned = value.strip()
        if cleaned not in self.reverse:
            placeholder = f"[{label}]"
            self.mapping[placeholder] = cleaned
            self.reverse[cleaned] = placeholder
        if cleaned not in self.known_literals:
            self.known_literals.append(cleaned)

    def _add_token(self, prefix: str, value: str) -> str:
        if value in self.reverse:
            return self.reverse[value]
        idx = sum(1 for k in self.mapping if k.startswith(f"[{prefix}_")) + 1
        placeholder = f"[{prefix}_{idx}]"
        self.mapping[placeholder] = value
        self.reverse[value] = placeholder
        return placeholder

    def mask(self, text: str, *, mask_unit_refs: bool = True) -> str:
        masked = text
        # 1. Replace registered known PII literals (name, stored address, phone)
        for literal in sorted(self.known_literals, key=len, reverse=True):
            if len(literal) >= 3:
                placeholder = self.reverse.get(literal, "[PII_REDACTED]")
                masked = re.sub(re.escape(literal), placeholder, masked, flags=re.IGNORECASE)
        # 2. Replace emails / UPI handles
        masked = _EMAIL_UPI_RE.sub(lambda m: self._add_token("PAYMENT_REF", m.group(0)), masked)
        # 3. Replace Indian phone numbers
        masked = _PHONE_RE.sub(lambda m: self._add_token("PHONE", m.group(0)), masked)
        # 4. Optionally mask flat/house unit prefixes for LLM fallback on free-form addresses
        if mask_unit_refs:
            masked = _UNIT_RE.sub(lambda m: self._add_token("UNIT_REF", m.group(0)), masked)
        return masked

    def unmask(self, text: str) -> str:
        restored = text
        for placeholder, value in self.mapping.items():
            restored = restored.replace(placeholder, value)
        return restored
