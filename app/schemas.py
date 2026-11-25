"""Pydantic models: agent I/O, MCP tool results, API requests and conflict policy."""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


# ---------------------------------------------------------------- policy ----
class CompetitorCheck(BaseModel):
    """Possible-competitor badge: recent papers very close to the manuscript (a badge, not a verdict, by default)."""
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    window_years: int = Field(2, ge=1, le=10)            # papers from the last N years before submission
    min_similarity: float = Field(0.60, ge=0.0, le=1.0)  # TF-IDF cosine to the manuscript (the search's own score)
    min_papers: int = Field(2, ge=1, le=10)
    as_verdict: bool = False                              # true: also a rule (R9) that raises a FLAG


class LlmPrivacy(BaseModel):
    """What manuscript data may be sent to an external LLM (app/privacy.py)."""
    model_config = ConfigDict(extra="forbid")
    data_sharing: Literal["none", "abstract_only", "full_text"] = "abstract_only"
    redact_identities: bool = True  # strip author names, emails, affiliations (and candidate names) from what is sent


class InvitationsPolicy(BaseModel):
    """Follow-up on invitations (app/followups.py): when a reviewer declines or does not reply in time."""
    model_config = ConfigDict(extra="forbid")
    response_window_hours: int = Field(48, ge=1, le=720)
    check_interval_minutes: int = Field(15, ge=1, le=1440)
    suggest_next_on_decline: bool = True
    min_per_manuscript: int = Field(1, ge=1, le=20)  # send checklist: reviewers per approval, at least
    max_per_manuscript: int = Field(5, ge=1, le=20)  # active invitations per manuscript (sent + accepted), at most


class DeclarationQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(..., min_length=2, max_length=40, pattern=r"^[a-z_]+$")
    text: str = Field(..., min_length=5, max_length=400)   # "{window}" is replaced by the co-authorship window
    checkable: bool = False                                # only "coauthorship" and "institution" can be checked


def _default_questions() -> list[DeclarationQuestion]:
    return [DeclarationQuestion(id="coauthorship", checkable=True, text="Have you co-authored any publication with an "
                                "author of this manuscript in the last {window} years?"),
            DeclarationQuestion(id="institution", checkable=True, text="Have you shared an institution with an author "
                                "of this manuscript (currently or in the past)?"),
            DeclarationQuestion(id="personal", text="Do you have a personal relationship (for example, family, close "
                                "friend, PhD advisor or student) with an author?"),
            DeclarationQuestion(id="financial", text="Do you have a financial relationship or interest related to "
                                "this work?"),
            DeclarationQuestion(id="professional", text="Are you working on, or competing for funding on, the same "
                                "research question?")]


class DeclarationsPolicy(BaseModel):
    """Declaration Reconciliation 2.0: what reviewers are asked after accepting, and how answers are checked."""
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    questions: list[DeclarationQuestion] = Field(default_factory=_default_questions, min_length=1, max_length=20)
    free_text: bool = True
    double_blind: bool = False       # reviewers must not learn the authors: no auto-sent clarification
    case_on_unverified: bool = True  # an UNVERIFIED answer to a question our data can check opens a case
    min_reason_chars: int = Field(10, ge=1, le=500)  # editor actions need a written reason of at least this length


class TopicsPolicy(BaseModel):
    """The editor confirms the AI's topics before the reviewer search (a pause after the Topic Extractor)."""
    model_config = ConfigDict(extra="forbid")
    require_confirmation: bool = True
    max_topics: int = Field(10, ge=1, le=20)


class Policy(BaseModel):
    """Per-journal conflict policy (config/policy.yaml). Every rule is tunable."""
    model_config = ConfigDict(extra="forbid")

    journal: str = "Default Journal"
    coauthor_window_years: int = Field(3, ge=1, le=10)          # R1
    institution_window_years: int = Field(3, ge=0, le=10)        # R3
    second_degree_min_shared: int = Field(2, ge=1, le=10)        # R4
    second_degree_enabled: bool = True
    # Identify a manuscript author whose record shows another form of their name (e.g. "M. Okafor") when the
    # match is unique and confirmed. Off by default: see README, "Rule improvements".
    identify_authors_by_name_form: bool = False
    # A hit found only through a 'same person' record link (data/link_records): UNVERIFIED ("likely conflict via
    # linked record ...") or the hit's own verdict (CONFLICT). Hits through a 'possible' link are never stricter
    # than UNVERIFIED. See README, "Record linkage".
    linked_record_verdict: Literal["UNVERIFIED", "CONFLICT"] = "UNVERIFIED"
    free_mail_domains: list[str] = Field(default_factory=lambda: [
        "gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "163.com", "qq.com", "proton.me"])
    max_active_reviews: int = Field(3, ge=1, le=20)              # R8
    candidate_pool: int = Field(25, ge=5, le=200)
    widen_step: int = Field(15, ge=5, le=100)
    max_widen_rounds: int = Field(2, ge=0, le=5)
    min_clear_candidates: int = Field(3, ge=1, le=20)
    shortlist_size: int = Field(5, ge=1, le=20)
    # Research expertise coverage (app/expertise): reviewers per panel, and the 0-100 scores at which a
    # reviewer's expertise in a manuscript component counts as High / Medium (below Medium: Low).
    panel_size: int = Field(3, ge=1, le=10)
    component_candidates: int = Field(3, ge=0, le=10)  # extra candidates searched per component (0 = off)
    competitor_check: CompetitorCheck = Field(default_factory=CompetitorCheck)
    llm_privacy: LlmPrivacy = Field(default_factory=LlmPrivacy)
    invitations: InvitationsPolicy = Field(default_factory=InvitationsPolicy)
    declarations: DeclarationsPolicy = Field(default_factory=DeclarationsPolicy)
    topics: TopicsPolicy = Field(default_factory=TopicsPolicy)
    expertise_high: int = Field(70, ge=1, le=100)
    expertise_medium: int = Field(40, ge=1, le=100)

    @model_validator(mode="after")
    def _levels_in_order(self) -> "Policy":
        if self.expertise_medium >= self.expertise_high:
            raise ValueError("expertise_medium must be lower than expertise_high")
        return self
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
    # The manuscript author this evidence links the candidate to (R1-R4). Used to reconcile declarations.
    with_author_id: str | None = None
    with_author_name: str | None = None
    similarity: float | None = None  # possible-competitor evidence: the paper's similarity to the manuscript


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
    # Possible-competitor badge (policy competitor_check). None = not checked (disabled or lookup failed).
    competitor: bool | None = None
    competitor_papers: list[Evidence] = Field(default_factory=list)


# ------------------------------------------------------------ agent I/O -----
ComponentKind = Literal["topic", "method", "application", "data", "evaluation"]


class ResearchComponent(BaseModel):
    """One part of a manuscript a reviewer must be able to judge (e.g. the method, the application domain)."""
    name: str = Field(..., min_length=2, max_length=60)
    kind: ComponentKind = "topic"


class ManuscriptTopics(BaseModel):
    """Topic Extractor output. Tight limits double as prompt-injection hygiene."""
    field: str = Field(..., min_length=2, max_length=80)
    topics: list[str] = Field(..., min_length=1, max_length=20)    # the editor may edit up to topics.max_topics
    keywords: list[str] = Field(..., min_length=1, max_length=20)
    search_query: str = Field(..., min_length=3, max_length=400)
    # Research components for expertise coverage. Optional: when empty they are derived from the keywords.
    components: list[ResearchComponent] = Field(default_factory=list, max_length=8)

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
    sources: list[Literal["search", "suggested", "component"]] = Field(default_factory=list)
    suggested_email: str | None = None
    matched_works: list[MatchedWork] = Field(default_factory=list)
    components: list[str] = Field(default_factory=list)  # research components whose own search found them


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
class ComponentEvidence(BaseModel):
    work_id: str
    title: str
    year: int
    similarity: float


class ComponentScore(BaseModel):
    """How well one author's papers match one manuscript component (authors-mcp score_components)."""
    component: str
    score: int = Field(..., ge=0, le=100)  # 100 = as strong as the field's top 1% of authors (or stronger)
    evidence: list[ComponentEvidence] = Field(default_factory=list)


class AuthorComponentScores(BaseModel):
    author_id: str
    scores: list[ComponentScore]


class ComponentScoresResult(BaseModel):
    components: list[str]
    reference: dict[str, float]           # per component: the top-1% author strength that scores 100
    supporting_papers: dict[str, int]     # per component: papers in the database with any match
    authors: list[AuthorComponentScores]


class SimilarPaper(BaseModel):
    work_id: str
    title: str
    year: int
    doi: str | None = None
    similarity: float


class AuthorSimilarPapers(BaseModel):
    author_id: str
    papers: list[SimilarPaper]


class RecentSimilarPapersResult(BaseModel):
    since_year: int
    min_similarity: float
    authors: list[AuthorSimilarPapers]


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
    coauthor_cluster: str | None = None  # set when the co-author's record is linked to others as the same person


class CoauthorsResult(BaseModel):
    author_id: str
    since_year: int
    links: list[CoauthorLink]


LinkStrength = Literal["same_person", "possible"]


class LinkedRecord(BaseModel):
    """Another author record that is probably the same person, with the evidence for the link."""
    author_id: str
    name: str
    strength: LinkStrength
    shared_coauthors: list[str] = Field(default_factory=list)   # names
    shared_institutions: list[str] = Field(default_factory=list)  # names
    same_field: bool = False
    reason: str = ""


class LinkedRecordsResult(BaseModel):
    author_id: str
    cluster_id: str | None = None
    links: list[LinkedRecord] = Field(default_factory=list)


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
    # "Author consent obtained" on the New manuscript form (no author role screens yet)
    ai_consent: Literal["granted", "refused", "not_asked"] = "not_asked"


class ConsentUpdate(BaseModel):
    """The editor records the author's consent decision (a withdrawal is "refused" with a note)."""
    model_config = ConfigDict(extra="forbid")
    ai_consent: Literal["granted", "refused", "not_asked"]
    note: str = Field("", max_length=1000)


class StartRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    manuscript_id: str
    policy_overrides: dict = Field(default_factory=dict)


class TopicsConfirm(BaseModel):
    """The editor's confirmed (possibly edited) topics, keywords and research components."""
    model_config = ConfigDict(extra="forbid")
    topics: list[str] = Field(..., max_length=50)
    keywords: list[str] = Field(..., max_length=50)
    components: list[ResearchComponent] = Field(default_factory=list, max_length=8)


class InvitationResponseResult(BaseModel):
    """editorial-mcp record_invitation_response: the invitation's status after recording (first answer wins)."""
    invitation_id: str
    reviewer_id: str
    manuscript_id: str
    status: Literal["sent", "accepted", "declined", "withdrawn"]
    changed: bool


class ReviewerInvitation(BaseModel):
    """What a reviewer may see about one of their own invitations (no authors, no other reviewers)."""
    invitation_id: str
    manuscript_id: str
    run_id: str | None = None
    status: Literal["sent", "accepted", "declined", "withdrawn"]
    sent_at: float
    title: str
    abstract: str
    keywords: list[str] = Field(default_factory=list)
    submitted_year: int


class ReviewerInvitations(BaseModel):
    reviewer_id: str
    invitations: list[ReviewerInvitation]


class InvitationAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    response: Literal["accepted", "declined"]


class DeclaredAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_id: str = Field(..., min_length=2, max_length=40)
    answer: Literal["yes", "no"]
    details: str = Field("", max_length=1500)  # names, years, a short description (asked for on Yes)


class DeclarationSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answers: list[DeclaredAnswer] = Field(..., min_length=1, max_length=20)
    free_text: str = Field("", max_length=3000)


class ClarificationAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: int
    response: Literal["wrong_identity", "incorrect_record", "should_not_count", "confirmed", "other"]
    explanation: str = Field(..., min_length=3, max_length=2000)


class CaseCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["wrong_identity", "outdated_record"]
    note: str = Field("", max_length=2000)


class CaseAction(BaseModel):
    """An editor's decision on a declaration case. Every action needs a written reason."""
    model_config = ConfigDict(extra="forbid")
    action: Literal["confirm_conflict", "request_clarification", "dismiss", "mark_unresolved", "escalate"]
    reason: str = Field(..., max_length=4000)
    message: str = Field("", max_length=2000)  # request_clarification: what the reviewer will read
    correction: CaseCorrection | None = None   # dismiss: a note for the data team (wrong identity, outdated record)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=1, max_length=200)


class DemoSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(..., min_length=1, max_length=120)


class NoticeAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    editor: str = Field("editor", min_length=1, max_length=80)


class DevClock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    advance_hours: float = Field(..., ge=0, le=24 * 60)


class DevResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    response: Literal["accepted", "declined"]


class PanelRequest(BaseModel):
    """Editor's adjustments to the expertise panel: size, reviewers added by hand, reviewers removed."""
    model_config = ConfigDict(extra="forbid")
    size: int | None = Field(None, ge=1, le=10)
    include: list[str] = Field(default_factory=list, max_length=10)
    exclude: list[str] = Field(default_factory=list, max_length=200)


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


# ------------------------------------------------- reviewer declarations ----
class DeclarationType(str, Enum):
    """What a reviewer can declare. Only the first two are visible in publication data (see DETECTABLE_BY)."""
    COAUTHORSHIP = "coauthorship"
    INSTITUTION = "institution"
    ADVISOR_STUDENT = "advisor_student"
    FAMILY = "family"
    PERSONAL = "personal"
    FINANCIAL = "financial"
    OTHER = "other"


# Declaration type -> the rules that look for the same relationship in our data.
DETECTABLE_BY: dict[DeclarationType, tuple[str, ...]] = {
    DeclarationType.COAUTHORSHIP: ("R1", "R4"),
    DeclarationType.INSTITUTION: ("R2", "R3"),
}


class DeclaredItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: DeclarationType
    author_name: str | None = Field(None, max_length=200)  # which manuscript author; None = not specified
    year: int | None = Field(None, ge=1900, le=2100)        # most recent year of the relationship, if given
    note: str = Field("", max_length=1000)


class Declaration(BaseModel):
    """A reviewer's competing-interest declaration, given when they reply to an invitation."""
    model_config = ConfigDict(extra="forbid")
    reviewer_id: str = Field(..., min_length=1, max_length=200)
    none_declared: bool = False
    items: list[DeclaredItem] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _items_or_none(self) -> "Declaration":
        if self.none_declared and self.items:
            raise ValueError("none_declared is true but items were given")
        if not self.none_declared and not self.items:
            raise ValueError("declare at least one item, or set none_declared")
        return self


class ReviewerResponse(BaseModel):
    """A reviewer's reply to one invitation (editorial-mcp)."""
    invitation_id: str
    manuscript_id: str
    reviewer_id: str
    accepted: bool
    declaration: Declaration | None = None  # required when accepted; None when declined
    source: Literal["recorded", "simulated"] = "recorded"
    received_at: float
    created: bool = True                    # False: a reply was already on file and is returned unchanged


class AwaitingReply(BaseModel):
    invitation_id: str
    reviewer_id: str


class ReviewerResponses(BaseModel):
    manuscript_id: str
    responses: list[ReviewerResponse] = Field(default_factory=list)
    awaiting: list[AwaitingReply] = Field(default_factory=list)


class ReconcileOutcome(str, Enum):
    CONFIRMED = "confirmed"        # declared, and our data shows the same relationship
    UNDECLARED = "undeclared"      # our data shows it, the reviewer did not declare it
    DATA_GAP = "data_gap"          # declared, publication data should show it, but our checks did not
    OUTSIDE_DATA = "outside_data"  # declared, and publication data cannot show it (advisor, family, funding...)
    OUTSIDE_POLICY = "outside_policy"  # declared, but older than the policy window, so the rules do not look for it


class ReconciledItem(BaseModel):
    outcome: ReconcileOutcome
    message: str
    declared: DeclaredItem | None = None
    rule_ids: list[str] = Field(default_factory=list)      # detecting rules involved
    evidence: list[Evidence] = Field(default_factory=list)
    severity: Verdict | None = None                        # for UNDECLARED: strictest verdict of those hits
    gap_reason: Literal["not_found", "check_skipped"] | None = None  # for DATA_GAP


class Reconciliation(BaseModel):
    reviewer_id: str
    reviewer_name: str
    verdict: Verdict                  # verdict of the report the declaration was compared with
    verdict_at_invitation: Verdict | None = None
    compared_with: Literal["recheck", "invitation_report"] = "recheck"
    status: Literal["consistent", "needs_attention", "data_gap"]
    items: list[ReconciledItem] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class RecordResponse(BaseModel):
    """POST /api/runs/{id}/responses: the editor enters a reviewer's reply."""
    model_config = ConfigDict(extra="forbid")
    invitation_id: str = Field(..., min_length=1, max_length=100)
    accepted: bool
    declaration: dict | None = None  # validated by editorial-mcp as a Declaration
    editor: str = Field("editor", min_length=1, max_length=80)


# --------------------------------------------------------------- coverage ----
class CheckCoverage(BaseModel):
    """How much of the conflict check actually ran for one reviewer. Counts only, no invented confidence."""
    ran: int                                   # checks that ran (pass or hit)
    applicable: int                            # ran + skipped for missing data
    missing_data: list[RuleCheck] = Field(default_factory=list)  # skipped: data absent or lookup failed
    disabled_by_policy: list[str] = Field(default_factory=list)
    not_applicable: list[str] = Field(default_factory=list)
    unchecked_authors: list[str] = Field(default_factory=list)   # manuscript authors we could not identify
    complete: bool                             # nothing missing and every manuscript author checked


ConflictReport.model_rebuild()
CandidateProfile.model_rebuild()
