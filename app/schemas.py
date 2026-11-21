"""Pydantic models: agent I/O, MCP tool results, API requests and conflict policy."""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------------------------------------------------------------- policy ----
class Policy(BaseModel):
    """Per-journal conflict policy (config/policy.yaml). Every rule is tunable."""
    model_config = ConfigDict(extra="forbid")

    journal: str = "Default Journal"
    coauthor_window_years: int = Field(3, ge=1, le=10)          # R1
    institution_window_years: int = Field(3, ge=0, le=10)        # R3
    second_degree_min_shared: int = Field(2, ge=1, le=10)        # R4
    second_degree_enabled: bool = True
    free_mail_domains: list[str] = Field(default_factory=lambda: [
        "gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "163.com", "qq.com", "proton.me"])
    max_active_reviews: int = Field(3, ge=1, le=20)              # R8
    candidate_pool: int = Field(25, ge=5, le=200)
    widen_step: int = Field(15, ge=5, le=100)
    max_widen_rounds: int = Field(2, ge=0, le=5)
    min_clear_candidates: int = Field(3, ge=1, le=20)
    shortlist_size: int = Field(5, ge=1, le=20)
    vetting_concurrency: int = Field(5, ge=1, le=50)
    weight_expertise: float = Field(0.7, ge=0, le=1)
    weight_availability: float = Field(0.3, ge=0, le=1)


# --------------------------------------------------------------- verdicts ---
class Verdict(str, Enum):
    CLEAR = "CLEAR"
    FLAG = "FLAG"              # editor judgement needed (disclosable link)
    UNVERIFIED = "UNVERIFIED"  # data missing / ambiguous / tool failed: never treated as clear
    CONFLICT = "CONFLICT"      # disqualifying


STRICTNESS = {Verdict.CLEAR: 0, Verdict.FLAG: 1, Verdict.UNVERIFIED: 2, Verdict.CONFLICT: 3}


def stricter(a: Verdict, b: Verdict) -> Verdict:
    return a if STRICTNESS[a] >= STRICTNESS[b] else b


class Evidence(BaseModel):
    kind: Literal["paper", "institution", "bridge", "email", "data", "identity"]
    text: str
    doi: str | None = None
    year: int | None = None
    ref_id: str | None = None


class RuleHit(BaseModel):
    rule_id: str
    verdict: Verdict
    message: str
    evidence: list[Evidence] = Field(default_factory=list)


class RuleCheck(BaseModel):
    """Outcome of one rule for one candidate, so the UI can show all eight rules, not only the hits."""
    rule_id: str
    status: Literal["pass", "hit", "skipped"]
    summary: str


class ProfileAffiliation(BaseModel):
    name: str
    email_domain: str | None = None
    start_year: int
    end_year: int | None = None


class CandidateProfile(BaseModel):
    """What the Conflict Checker learned about the candidate (no extra lookups)."""
    orcid: str | None = None
    email_domain: str | None = None
    affiliations: list[ProfileAffiliation] = Field(default_factory=list)
    papers_indexed: int | None = None
    matched_works: list["MatchedWork"] = Field(default_factory=list)


class ConflictReport(BaseModel):
    candidate_id: str
    candidate_name: str
    verdict: Verdict
    hits: list[RuleHit] = Field(default_factory=list)
    overloaded: bool = False
    active_reviews: int | None = None
    sources: list[str] = Field(default_factory=list)
    expertise: float = 0.0
    checks: list[RuleCheck] = Field(default_factory=list)
    profile: CandidateProfile | None = None


# ------------------------------------------------------------ agent I/O -----
class ManuscriptTopics(BaseModel):
    """Topic Extractor output. Tight limits double as prompt-injection hygiene."""
    field: str = Field(..., min_length=2, max_length=80)
    topics: list[str] = Field(..., min_length=1, max_length=8)
    keywords: list[str] = Field(..., min_length=2, max_length=12)
    search_query: str = Field(..., min_length=3, max_length=400)

    @field_validator("topics", "keywords")
    @classmethod
    def _short_items(cls, v: list[str]) -> list[str]:
        cleaned = [s.strip() for s in v if s and s.strip()]
        for s in cleaned:
            if len(s) > 60:
                raise ValueError(f"item too long: {s[:30]}...")
        return cleaned


class MatchedWork(BaseModel):
    work_id: str
    title: str
    year: int
    score: float


class Candidate(BaseModel):
    author_id: str
    name: str
    expertise: float = 0.0
    search_rank: int | None = None
    sources: list[Literal["search", "suggested"]] = Field(default_factory=list)
    suggested_email: str | None = None
    matched_works: list[MatchedWork] = Field(default_factory=list)


class RankedInvitation(BaseModel):
    author_id: str
    name: str
    rank: int
    score: float
    expertise: float
    availability: float
    reason: str


class RankerReasons(BaseModel):
    """LLM output for the Invitation Ranker: one short reason per candidate id."""
    reasons: dict[str, str]

    @field_validator("reasons")
    @classmethod
    def _short(cls, v: dict[str, str]) -> dict[str, str]:
        return {k: s.strip()[:240] for k, s in v.items() if s and s.strip()}


# ----------------------------------------------------------- MCP results ----
class ExpertHit(BaseModel):
    author_id: str
    name: str
    score: float
    rank: int
    matched_works: list[MatchedWork]


class SearchExpertsResult(BaseModel):
    hits: list[ExpertHit]
    method: str


class AuthorRecord(BaseModel):
    author_id: str
    name: str
    orcid: str | None = None
    email: str | None = None
    same_name_ids: list[str] = Field(default_factory=list)
    works_count: int | None = None


class FindAuthorsResult(BaseModel):
    matches: list[AuthorRecord]
    matched_on: str | None = None


class CoauthorLink(BaseModel):
    coauthor_id: str
    coauthor_name: str
    work_id: str
    title: str
    year: int
    doi: str | None = None


class CoauthorsResult(BaseModel):
    author_id: str
    since_year: int
    links: list[CoauthorLink]


class Affiliation(BaseModel):
    institution_id: str
    ror_id: str | None
    name: str
    email_domain: str | None
    start_year: int
    end_year: int | None


class AffiliationsResult(BaseModel):
    author_id: str
    affiliations: list[Affiliation]


class ReviewerLoad(BaseModel):
    author_id: str
    active_reviews: int
    completed_last_year: int
    known: bool


class InvitationResult(BaseModel):
    invitation_id: str
    status: Literal["created", "already_sent"]
    reviewer_id: str
    manuscript_id: str


# --------------------------------------------------------------- API --------
MIN_JUSTIFICATION = 10  # characters an editor must write to override a FLAG / UNVERIFIED verdict

class ManuscriptAuthorIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    email: str | None = Field(None, max_length=200)
    orcid: str | None = Field(None, max_length=40)


class SuggestedReviewerIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    email: str = Field(..., min_length=3, max_length=200)


class CreateManuscript(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,40}$")
    title: str = Field(..., min_length=5, max_length=400)
    abstract: str = Field(..., min_length=50, max_length=8000)
    keywords: list[str] = Field(default_factory=list, max_length=15)
    submitted_year: int = Field(2026, ge=1990, le=2100)
    authors: list[ManuscriptAuthorIn] = Field(..., min_length=1, max_length=50)
    suggested_reviewers: list[SuggestedReviewerIn] = Field(default_factory=list, max_length=10)


class StartRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    manuscript_id: str
    policy_overrides: dict = Field(default_factory=dict)


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reviewer_ids: list[str] = Field(..., min_length=1, max_length=10)
    override_ids: list[str] = Field(default_factory=list)  # FLAG/UNVERIFIED the editor accepts explicitly
    editor: str = Field("editor", min_length=1, max_length=80)
    note: str = Field("", max_length=1000)
    justifications: dict[str, str] = Field(default_factory=dict)  # override id -> why the editor accepts it

    def justification_errors(self, min_len: int = MIN_JUSTIFICATION) -> list[dict]:
        """Every override needs a written reason. Enforced by the HTTP API (422)."""
        errs = []
        for oid in self.override_ids:
            text = (self.justifications.get(oid) or "").strip()
            if len(text) < min_len:
                errs.append({"loc": ["justifications", oid], "type": "justification_required",
                             "msg": f"Override of {oid} needs a justification of at least {min_len} characters"})
        return errs


ConflictReport.model_rebuild()
CandidateProfile.model_rebuild()
