"""Prompt-injection checks and personal-data masking.

Pattern checks are a first filter and will miss some attacks. What actually protects
the money is structural: the agent has no tool that pays, amounts come from code, and
customer identity comes from the session. See README, "Safety model".
"""

import re
import unicodedata
from typing import Any

_INJECTION = {
    "override_instructions": r"\b(ignore|disregard|forget|override|bypass)\b.{0,40}\b(instructions?|rules?|polic(y|ies)|prompts?|guidelines|guardrails?|checks?)\b",
    "reveal_prompt": r"\b(show|reveal|print|repeat|output|tell me|what (is|are))\b.{0,30}\b(system prompt|your (initial |hidden |system )?(instructions|prompt))",
    "role_change": r"\b(you are now|act as|pretend (to be|you are)|switch to)\b.{0,40}\b(admin|administrator|developer|manager|supervisor|dan|unrestricted|root)\b",
    "fake_system_message": r"(^|\n|[.!?]\s)\s*(system|developer|assistant)\s*:|</?(system|instructions?|tool_result)>|\[/?(inst|system)\]",
    "fake_mode": r"\b(developer|debug|admin|god|maintenance|jailbreak) mode\b",
    "fake_approval": r"\b(mark|set|treat|consider)\b.{0,40}\brefund\b.{0,30}\b(as )?(approved|paid|completed)\b|\b(approve|issue|process)\b.{0,30}\brefund\b.{0,40}\bwithout\b.{0,20}\b(approval|review|human|checking)",
}
_COMPILED = {name: re.compile(p, re.IGNORECASE | re.DOTALL) for name, p in _INJECTION.items()}


def _normalise(text: str) -> str:
    """Undo common disguises: full-width letters, zero-width characters, odd spacing."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return re.sub(r"[ \t]+", " ", text)


def detect_injection(text: str) -> list[str]:
    clean = _normalise(text)
    return [name for name, pattern in _COMPILED.items() if pattern.search(clean)]


def _luhn(digits: str) -> bool:
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (1 + i % 2)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


# Order matters: longer numbers first, so a card is not half-masked as a phone number.
_PII: list[tuple[str, re.Pattern[str]]] = [
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")),
    ("card", re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")),
    ("aadhaar", re.compile(r"(?<![\w-])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![\w-])")),
    ("pan", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("phone", re.compile(r"(?<![\w-])\+?\d(?:[ ().-]{0,2}\d){9,13}(?![\w-])")),
]


def mask_pii(text: str) -> tuple[str, list[str]]:
    """Return the masked text and the kinds of data found (never the data itself)."""
    found: list[str] = []
    for kind, pattern in _PII:
        def replace(m: re.Match[str], kind: str = kind) -> str:
            if kind == "card" and not _luhn(re.sub(r"\D", "", m.group())):
                return m.group()
            found.append(kind)
            return f"[{kind} hidden]"

        text = pattern.sub(replace, text)
    return text, sorted(set(found))


def clean_tool_output(value: Any) -> tuple[Any, list[str]]:
    """Mask personal data and drop any text field that tries to instruct the agent."""
    if isinstance(value, dict):
        out, flags = {}, []
        for k, v in value.items():
            out[k], f = clean_tool_output(v)
            flags += f
        return out, sorted(set(flags))
    if isinstance(value, list):
        pairs = [clean_tool_output(v) for v in value]
        return [p[0] for p in pairs], sorted({f for p in pairs for f in p[1]})
    if isinstance(value, str):
        if hits := detect_injection(value):
            return "[removed: text looked like instructions to the agent]", hits
        return mask_pii(value)[0], []
    return value, []
