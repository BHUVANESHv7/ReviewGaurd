// Reviewer dossier: rendered inside a side panel (full screen on mobile) over the Review page.
import { MIN_JUSTIFICATION } from "../constants.js";
import { justOk, needsOverride, selection } from "../selection.js";
import {
  RULES, VERDICT_ICON, avatar, fmtScore, html, icon, overloadBadge, plural, ruleChip, verdictBadge,
} from "../util.js";

const KIND_ICON = { paper: "file", institution: "building", bridge: "users", email: "mail", data: "info", identity: "id" };

export function evidenceList(hit, { max = 99 } = {}) {
  const ev = hit.evidence || [];
  return html`${ev.slice(0, max).map((e) => html`<div class="ev row row-top" style="gap:6px;flex-wrap:nowrap">
      ${icon(KIND_ICON[e.kind] || "info")}<span class="grow">${e.text}
      ${e.year ? html` <span class="mono body-sm muted">(${e.year})</span>` : ""}
      ${e.doi ? html` <a class="doi" href="https://doi.org/${e.doi}" target="_blank" rel="noopener noreferrer">DOI ${e.doi}${icon("external")}</a>` : ""}</span>
    </div>`)}${ev.length > max ? html`<span class="body-sm muted">+${ev.length - max} more</span>` : ""}`;
}

function heroText(rep) {
  const first = rep.hits?.[0];
  switch (rep.verdict) {
    case "CLEAR": return { title: "No conflict found by rules R1-R7",
      body: rep.overloaded ? "Clear, but overloaded: not ranked. You can still invite this reviewer." : "Can be invited without an override." };
    case "FLAG": return { title: first?.message || "Flagged", body: "Needs your judgement: an override with a written justification is required before inviting." };
    case "UNVERIFIED": return { title: first?.message || "Could not be verified", body: "Data is missing or ambiguous, so this is never treated as clear. Inviting needs an override with a written justification." };
    default: return { title: first?.message || "Conflict of interest", body: "Ineligible for this manuscript. CONFLICT cannot be overridden." };
  }
}

function checkRow(c, rep) {
  const hit = rep.hits.find((h) => h.rule_id === c.rule_id);
  const v = c.rule_id === "R8" ? "OVERLOADED" : hit?.verdict || RULES[c.rule_id]?.verdict;
  const label = c.status === "pass" ? "Pass" : c.status === "skipped" ? "Skipped" : v === "OVERLOADED" ? "Over" : v.charAt(0) + v.slice(1).toLowerCase();
  const ic = c.status === "pass" ? "check" : c.status === "skipped" ? "chevronRight" : VERDICT_ICON[v];
  return html`<li class="${c.status === "hit" ? `hit-row v-${v}` : c.status === "skipped" ? "skip-row" : ""}">
    <span class="rs ${c.status === "hit" ? `rs-hit v-${v}` : c.status}">${icon(ic)}${c.rule_id} ${label}</span>
    <div class="stack-xs"><span class="rt">${RULES[c.rule_id]?.title || c.rule_id}</span><span class="rd">${c.summary}</span></div>
  </li>`;
}

export function dossierHtml(d, view) {
  const rep = d.report;
  const cand = d.candidate || {};
  const rid = d.run_id;
  const cid = d.candidate_id;
  const prof = rep?.profile || {};
  const p = view.policy || {};
  const unresolved = cid.startsWith("unresolved:");
  const current = (prof.affiliations || []).filter((a) => a.end_year == null).map((a) => a.name);
  const works = prof.matched_works?.length ? prof.matched_works : cand.matched_works || [];
  const canAct = view.status === "awaiting_approval";
  const selected = selection.has(rid, cid);
  const just = selection.justification(rid, cid) || d.override_justification || "";

  if (!rep) {
    return html`<div class="state">${icon("hourglass")}<h3>Not vetted yet</h3><p>${cand.name || cid} is a candidate but has not been checked yet.</p></div>`;
  }
  const hero = heroText(rep);

  let decision = "";
  if (d.approved || d.invitation) {
    decision = html`<div class="banner ok">${icon("checkCircle")}<div class="stack-xs"><span class="banner-title">Approved for invitation</span>
      ${d.override_justification ? html`<p>Override justification: “${d.override_justification}”</p>` : ""}
      ${d.invitation ? html`<p>Invitation ${d.invitation.status === "already_sent" ? "already existed (no duplicate email was sent)" : "created"}.</p>` : ""}</div></div>`;
  } else if (!canAct) {
    decision = html`<p class="muted">Selection is only possible while the run is awaiting approval.</p>`;
  } else if (rep.verdict === "CONFLICT") {
    decision = html`<div class="lockline">${icon("lock")}<span>Locked: CONFLICT verdicts cannot be overridden or invited.</span></div>`;
  } else if (unresolved) {
    decision = html`<div class="lockline">${icon("lock")}<span>Locked: this person is not in the author database, so no invitation can be addressed.</span></div>`;
  } else if (needsOverride(rep)) {
    decision = html`<div class="override ${selected ? "on" : ""}">
      <label class="switch"><input type="checkbox" data-d-pick ${selected ? "checked" : ""}>
        <span><strong>Override and include in batch</strong><br><span class="help">Recorded in the audit log with your justification.</span></span></label>
      <div class="field" ${selected ? "" : "hidden"} data-d-just-wrap>
        <label for="d-just">Justification (required, at least ${MIN_JUSTIFICATION} characters)</label>
        <textarea class="textarea" id="d-just" data-d-just rows="3" aria-describedby="d-just-count">${just}</textarea>
        <span class="counter ${justOk(just) ? "ok" : ""}" id="d-just-count">${just.trim().length} / ${MIN_JUSTIFICATION} minimum</span>
      </div>
    </div>`;
  } else {
    decision = html`<label class="check"><input type="checkbox" data-d-pick ${selected ? "checked" : ""}>
      <span>Include in the invitation batch${rep.overloaded ? " (overloaded)" : ""}</span></label>`;
  }

  return html`
  <div class="row row-top" style="flex-wrap:nowrap;gap:14px">
    ${avatar(rep.candidate_name, "lg")}
    <div class="stack-xs grow" style="min-width:0">
      <h2 class="t-lg" id="dossier-title">${rep.candidate_name}</h2>
      <p class="muted">${current.length ? current.join("; ") : unresolved ? "Not found in the author database" : "No current affiliation on record"}</p>
      <div class="chips">
        ${prof.orcid ? html`<span class="chip">${icon("id")}ORCID ${prof.orcid}</span>` : html`<span class="chip v-UNVERIFIED">${icon("id")}No ORCID</span>`}
        ${prof.email_domain ? html`<span class="chip">${icon("mail")}@${prof.email_domain}</span>` : ""}
        ${prof.papers_indexed != null ? html`<span class="chip">${icon("book")}${plural(prof.papers_indexed, "paper")} indexed</span>` : ""}
        ${(rep.sources || []).map((s) => html`<span class="chip ${s === "suggested" ? "v-FLAG" : ""}">${s === "suggested" ? "Author-suggested" : "Search match"}</span>`)}
      </div>
    </div>
  </div>

  <section class="verdict-hero v-${rep.verdict}" aria-label="Verdict">
    <span class="vicon">${icon(VERDICT_ICON[rep.verdict])}</span>
    <div class="stack-xs"><div class="row">${verdictBadge(rep.verdict)}${rep.overloaded ? overloadBadge() : ""}
      ${rep.hits.map((h) => h.rule_id).filter((x, i, a) => a.indexOf(x) === i).map((r) => ruleChip(r, rep.hits.find((h) => h.rule_id === r).verdict))}</div>
      <h3>${hero.title}</h3><p>${hero.body}</p></div>
  </section>

  <section class="card stack-sm" aria-labelledby="d-exp">
    <div class="card-head" style="margin:0"><h3 id="d-exp" class="section-title">${icon("search")}Expertise match</h3>
      <span class="chip v-NAVY">Expertise ${fmtScore(rep.expertise)}</span></div>
    ${d.ranked ? html`<p class="body-sm">Ranked #${d.ranked.rank}: score ${fmtScore(d.ranked.score)} = ${p.weight_expertise} × expertise ${fmtScore(d.ranked.expertise)}
      + ${p.weight_availability} × availability ${fmtScore(d.ranked.availability)}</p><p class="reason">${d.ranked.reason}</p>` : ""}
    ${works.length ? html`<div class="stack-sm">${works.map((w) => html`<div class="sim">
        <span class="title">${w.title} <span class="mono body-sm muted" style="font-style:normal">(${w.year})</span></span>
        <span class="meter"><span>similarity ${fmtScore(w.score)}</span><span class="bar"><span style="width:${Math.round(Math.min(1, w.score) * 100)}%"></span></span></span>
      </div>`)}</div>` : html`<p class="muted">No matched papers: this person entered as an author-suggested reviewer, not from the expertise search.</p>`}
  </section>

  ${rep.hits.length ? html`<section class="card stack-sm" aria-labelledby="d-ev">
    <h3 id="d-ev" class="section-title">${icon("gavel")}Evidence</h3>
    ${rep.hits.map((h) => html`<div class="hit inset v-${h.verdict}">
      <div class="row">${ruleChip(h.rule_id, h.verdict)}<span class="msg">${h.message}</span></div>${evidenceList(h)}</div>`)}
  </section>` : ""}

  <section class="card stack-sm" aria-labelledby="d-aff">
    <h3 id="d-aff" class="section-title">${icon("building")}Affiliations</h3>
    ${prof.affiliations?.length ? html`<ul class="aff-list">${prof.affiliations.map((a) => html`<li><span>${a.name}
      ${a.email_domain ? html`<span class="mono body-sm muted"> @${a.email_domain}</span>` : ""}</span>
      <span class="mono nowrap">${a.start_year}–${a.end_year ?? "now"}</span></li>`)}</ul>`
      : html`<p class="muted">No affiliation on record, so institution rules R2 and R3 could not run.</p>`}
    <dl class="kv">
      <dt>Active reviews</dt><dd>${rep.active_reviews ?? "unknown"} (limit ${p.max_active_reviews})</dd>
      ${cand.suggested_email ? html`<dt>Suggested as</dt><dd class="mono">${cand.suggested_email}</dd>` : ""}
      <dt>Record</dt><dd class="mono">${cid}</dd>
    </dl>
  </section>

  <section class="card stack-sm" aria-labelledby="d-matrix">
    <div class="card-head" style="margin:0"><h3 id="d-matrix" class="section-title">${icon("shortlist")}Verification matrix (R1–R8)</h3>
      <span class="chip">${rep.checks.filter((c) => c.status === "pass").length} of ${rep.checks.length} passed</span></div>
    ${rep.checks.length ? html`<ul class="matrix">${rep.checks.map((c) => checkRow(c, rep))}</ul>`
      : html`<p class="muted">This report predates per-rule checks.</p>`}
  </section>

  <section class="card stack-sm" aria-labelledby="d-dec">
    <h3 id="d-dec" class="section-title">${icon("gavel")}Editor decision</h3>
    ${decision}
    <p class="field-error" data-d-err hidden></p>
  </section>`;
}

