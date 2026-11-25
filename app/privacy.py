"""What manuscript data may leave the machine in an LLM call (policy llm_privacy). Pure functions.

Manuscripts under review are unpublished and confidential. Every LLM call goes through LLMClient.complete_json,
which passes the agent's named input fields through `prepare()` here:

* data_sharing: none          -> nothing is sent; the agent's offline fallback runs.
* data_sharing: abstract_only -> only the title, abstract, keywords and (for ranking reasons) the candidates'
                                 public publication facts; anything else an agent offers is dropped.
* data_sharing: full_text     -> every field the agent offers (today the same fields: the manuscript has no body
                                 text in the database yet).
* redact_identities           -> manuscript author names, emails, email domains and affiliations, and candidate
                                 reviewer names, are replaced by placeholders in everything sent.

The audit log records, per call, the provider, model, policy level, field names and character count, never the
content (see LLMClient).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Fields an agent may offer, and the levels that allow each.
ABSTRACT_FIELDS = ("title", "abstract", "keywords", "candidates")
FIELD_LABELS = {"title": "title", "abstract": "abstract", "keywords": "keywords", "candidates": "candidate papers",
                "full_text": "full text"}
REDACTED = "[redacted]"


@dataclass
class Shared:
    """The text that will be sent, and what it is made of (for the audit log; never the content)."""
    text: str
    fields: list[str]
    level: str
    redacted: bool
    chars: int = 0
    dropped: list[str] = field(default_factory=list)


def manuscript_identities(manuscript: dict, extra: list[str] | None = None) -> list[str]:
    """Strings that identify the manuscript's authors: names (and family names), emails, email domains, plus any
    `extra` (e.g. affiliation names known after author resolution, candidate reviewer names)."""
    out: set[str] = set()
    for a in manuscript.get("authors", []):
        name = (a.get("name") or "").strip()
        if name:
            out.add(name)
            parts = name.replace(".", " ").split()
            if len(parts) > 1 and len(parts[-1]) > 2:
                out.add(parts[-1])  # "Okafor et al."
        email = (a.get("email") or "").strip()
        if email:
            out.add(email)
            if "@" in email:
                out.add(email.rsplit("@", 1)[1])
        if a.get("orcid"):
            out.add(a["orcid"])
    out.update(x.strip() for x in (extra or []) if x and len(x.strip()) > 2)
    return sorted(out, key=lambda s: (-len(s), s))  # longest first, so "Maya Okafor" goes before "Okafor"


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def redact(text: str, identities: list[str]) -> str:
    out = _EMAIL.sub(REDACTED, text)  # any email address, known or not
    for ident in identities:
        out = re.sub(rf"(?<![\w@]){re.escape(ident)}(?![\w])", REDACTED, out, flags=re.IGNORECASE)
    return out


def prepare(level: str, redact_identities: bool, fields: dict[str, str], identities: list[str]) -> Shared | None:
    """The input that may be sent under the policy, or None when nothing may be sent (data_sharing: none)."""
    if level == "none":
        return None
    allowed = [k for k in fields if level == "full_text" or k in ABSTRACT_FIELDS]
    dropped = [k for k in fields if k not in allowed]
    parts = []
    for k in allowed:
        value = fields[k] or ""
        if redact_identities:
            value = redact(value, identities)
        parts.append(f"{FIELD_LABELS.get(k, k).capitalize()}:\n{value}")
    text = "\n\n".join(parts)
    return Shared(text=text, fields=allowed, level=level, redacted=redact_identities, chars=len(text),
                  dropped=dropped)


PROVIDER_LABEL = {"groq": "Groq", "gemini": "Gemini", "openai": "OpenAI-compatible"}


def disclosure(entries: list[dict]) -> dict:
    """One line for the run screen from the run's llm_data_sent / llm_not_sent audit entries (no content)."""
    sent = [e for e in entries if e.get("action") == "llm_data_sent"]
    if not sent:
        consent = next((e["ai_consent"] for e in entries if e.get("action") == "llm_not_sent" and e.get("ai_consent")),
                       None)
        if consent:
            return {"sent": False, "text": f"Author consent: {'refused' if consent == 'refused' else 'not given'}. "
                                           f"Running offline."}
        withheld = any(e.get("action") == "llm_not_sent" for e in entries)
        return {"sent": False, "text": "No data sent (data sharing: none)" if withheld
                else "No data sent (offline mode)"}
    fields: list[str] = []
    for e in sent:
        fields += [f for f in e.get("fields", []) if f not in fields]
    redacted = all(e.get("redacted") for e in sent)
    providers = []
    for e in sent:
        label = PROVIDER_LABEL.get(e.get("provider"), e.get("provider") or "?")
        if e.get("provider") == "openai" and e.get("endpoint"):
            label += f" at {e['endpoint']}"
        if label not in providers:
            providers.append(label)
    ok = any(e.get("ok") for e in sent)
    text = f"Sent to LLM: {describe(fields, redacted)} → {', '.join(providers)}"
    if not ok:
        text += " (all calls failed; offline fallback used)"
    return {"sent": True, "text": text, "fields": fields, "redacted": redacted, "providers": providers,
            "calls": len(sent), "chars": sum(e.get("chars", 0) for e in sent)}


def describe(fields: list[str], redacted: bool) -> str:
    """"title + abstract + keywords (redacted)" for the run screen."""
    names = " + ".join(FIELD_LABELS.get(f, f) for f in fields) or "nothing"
    return names + (" (redacted)" if redacted else "")
