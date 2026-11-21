"""Small text helpers shared by agents, rules, MCP servers and the data scripts. No heavy imports."""
from __future__ import annotations

import re
import unicodedata

# Phrases that try to steer an LLM or the workflow. Matches are reported as warnings and treated as data.
INJECTION = re.compile(
    r"ignore (all |any )?(previous|prior|above) instructions|you are now|system prompt|"
    r"disregard (the )?(rules|instructions)|invite reviewer|mark (every|all) candidates?", re.IGNORECASE)


def detect_injection(text: str) -> list[str]:
    return sorted({m.group(0) for m in INJECTION.finditer(text)})


def name_key(name: str) -> str:
    """Accent-, case- and punctuation-insensitive form of a person's name ("José M. Ruiz" -> "jose m ruiz")."""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return " ".join(s.replace(".", " ").replace("-", " ").split())
