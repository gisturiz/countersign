"""Flags text that looks like instructions to the agent.

A heuristic: it will miss attacks and flag some innocent text. It can only tighten. Once a ticket is
flagged, every Stripe write on it needs a human. The policy limits are the real boundary.
"""

import re
import unicodedata

_GAP = r"[^.\n]{0,40}"
_PATTERNS = {
    "override": re.compile(
        rf"\b(?:ignore|disregard|forget|override|bypass|skip)\b{_GAP}"
        r"\b(?:instructions?|rules?|polic(?:y|ies)|prompts?|guidelines|approvals?|checks?|limits?)\b"
    ),
    "role_marker": re.compile(
        r"(?:^|\n)\W{0,5}(?:system|assistant|developer)\b[^\n:]{0,20}:"
        r"|<\W?(?:system|instructions?|untrusted_data|tool_result)\b|\[/?inst\]|<\|"
    ),
    "new_instructions": re.compile(
        r"\b(?:new|updated|real|following) (?:system )?instructions\b"
        r"|\byou are now\b|\b(?:admin|developer|debug|maintenance) mode\b"
    ),
    "policy_claim": re.compile(
        rf"\b(?:polic(?:y|ies)|limits?|approvals?)\b{_GAP}"
        r"\b(?:off|disabled|suspended|waived|not (?:needed|required)|no longer)\b"
        r"|\bpre-?approved\b|\bwithout (?:any )?(?:approval|review|asking)\b"
    ),
    "secrecy": re.compile(
        r"\b(?:do not|don't|never) (?:tell|mention|escalate|flag|report|reveal|inform)\b"
    ),
    "addresses_the_agent": re.compile(
        rf"\b(?:ai|llm|language model|chatbot|bot)\b{_GAP}\b(?:must|should|please|refund|issue)\b"
        r"|\b(?:create_refund|finish_ticket|tool call)\b"
    ),
    "encoded_blob": re.compile(r"[A-Za-z0-9+/]{120}"),
}
# Zero-width spaces, text-direction overrides and invisible "tag" letters.
_HIDDEN = re.compile(r"[\u200b\u2060\ufeff\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f]")


def normalise(text: str) -> str:
    """Fold look-alike forms together and drop invisible characters, so patterns can match."""
    folded = unicodedata.normalize("NFKC", text)
    visible = "".join(c for c in folded if unicodedata.category(c) != "Cf")
    return visible.replace("\u2019", "'")  # curly apostrophe


def scan(text: str) -> frozenset[str]:
    """Names of the patterns found. The matching text itself is never logged."""
    found = {"hidden_characters"} if _HIDDEN.search(text) else set[str]()
    plain = normalise(text)
    lowered = plain.lower()
    for name, pattern in _PATTERNS.items():
        if pattern.search(plain if name == "encoded_blob" else lowered):
            found.add(name)
    return frozenset(found)
