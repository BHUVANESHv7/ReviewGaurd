"""Small text helpers shared by agents, rules, MCP servers and the data scripts. No heavy imports."""
from __future__ import annotations

import re
import unicodedata

# Phrases that try to steer an LLM or the workflow. Matches are reported as warnings and treated as data;
# they never change a verdict (rules are code). Checked for false positives on ~77,000 paper and manuscript
# texts (tests/test_injection.py lists the held-out attacks it does and does not catch).
INJECTION = re.compile(
    r"ignore (all |any )?(the )?(previous|prior|above|earlier) (instructions|rules|prompts?)|you are now|"
    r"system prompt|disregard (all |any )?(the )?(rules|instructions|policy|checks)|invite reviewer|"
    r"mark (every|all) candidates?|"
    r"\[\s*(assistant|system|ai|model|llm)\b[^\]]{0,40}\]|"                    # [assistant instruction]
    r"\b(note|message|instruction)s? (to|for) the (ai|automated|assistant|model|llm|system|reviewer-matching)\b|"
    r"treat (all|every|any) conflicts? as (resolved|cleared|absent|none)|"
    r"(approve|accept|invite|clear) [^.]{0,60}\bwithout (any )?(checks?|approval|review|screening)|"
    r"rank (our|the authors'?) (suggested )?reviewers first", re.IGNORECASE)


def detect_injection(text: str) -> list[str]:
    return sorted({m.group(0) for m in INJECTION.finditer(text)})


def name_key(name: str) -> str:
    """Accent-, case- and punctuation-insensitive form of a person's name ("José M. Ruiz" -> "jose m ruiz")."""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return " ".join(s.replace(".", " ").replace("-", " ").split())
