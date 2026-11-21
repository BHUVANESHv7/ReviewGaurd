// #/audit: data coverage from reviewer declarations, then approvals (with override justifications),
// invitations, replies and policy changes.
import { api } from "../api.js";
import { DECL_TYPES, REPLY, chip, declaredText } from "../recon.js";
import { emptyState, enc, errorState, fmtTime, html, icon, loading, mount, plural } from "../util.js";

const ACTIONS = {
  approved: { label: "Approval", cls: "v-NAVY", icon: "gavel" },
  invitations_sent: { label: "Invitations", cls: "v-CLEAR", icon: "send" },
  policy_updated: { label: "Policy change", cls: "v-OVERLOADED", icon: "policy" },
  reply_recorded: { label: "Reviewer reply", cls: "v-NEUTRAL", icon: "mail" },
  declarations_reconciled: { label: "Declarations checked", cls: "v-NAVY", icon: "id" },
};

function details(a) {
  const d = a.details || {};
  if (a.action === "approved") {
    const just = d.justifications || {};
    return html`<div class="stack-xs">
      <span>Run <a class="mono" href="#/runs/${enc(d.run_id)}/invitations">${d.run_id}</a>: ${plural((d.reviewer_ids || []).length, "reviewer")} approved
        (<span class="mono">${(d.reviewer_ids || []).join(", ")}</span>)</span>
      ${(d.override_ids || []).length ? html`<div class="stack-xs"><span class="strong">${plural(d.override_ids.length, "override")}:</span>
        ${d.override_ids.map((id) => html`<span class="body-sm"><span class="mono">${id}</span>: ${just[id] ? html`“${just[id]}”` : html`<em class="muted">no justification recorded (approved outside the dashboard)</em>`}</span>`)}</div>` : ""}
      ${d.note ? html`<span class="body-sm">Note: ${d.note}</span>` : ""}</div>`;
  }
  if (a.action === "invitations_sent") {
    return html`<div class="stack-xs"><span>Run <a class="mono" href="#/runs/${enc(d.run_id)}/invitations">${d.run_id}</a>:
      ${plural((d.sent || []).length, "invitation")} recorded <span class="mono">${(d.sent || []).join(", ")}</span></span>
      ${(d.errors || []).map((e) => html`<span class="body-sm" style="color:var(--error)">${e.reviewer_id}: ${e.error}</span>`)}</div>`;
  }
  if (a.action === "policy_updated") {
    const ch = Object.entries(d.changes || {});
    return ch.length ? html`<ul class="stack-xs" style="list-style:none">${ch.map(([k, c]) => html`<li><span class="mono">${k}</span>:
      <span class="mono muted">${JSON.stringify(c.from)}</span> → <span class="mono">${JSON.stringify(c.to)}</span></li>`)}</ul>`
      : html`<span class="muted">Saved without changes</span>`;
  }
  if (a.action === "reply_recorded") {
    const items = d.declaration?.items || [];
    return html`<div class="stack-xs"><span><span class="mono">${d.reviewer_id}</span> ${d.accepted ? "accepted" : "declined"}
      invitation <span class="mono">${d.invitation_id}</span> (run <a class="mono" href="#/runs/${enc(d.run_id)}/invitations">${d.run_id}</a>)</span>
      ${d.accepted ? html`<span class="body-sm">Declared: ${d.declaration?.none_declared ? "nothing" : items.map((i) => declaredText(i)).join("; ")}</span>` : ""}</div>`;
  }
  if (a.action === "declarations_reconciled") {
    return html`<div class="stack-xs"><span>Run <a class="mono" href="#/runs/${enc(d.run_id)}/invitations">${d.run_id}</a>:
      ${plural((d.results || []).length, "declaration")} compared with ${(d.results || []).some((r) => r.compared_with !== "recheck") ? "current or invitation-time" : "current"} data</span>
      <div class="chips">${(d.results || []).map((r) => chip(REPLY, r.status, html` <span class="mono">${r.reviewer_id}</span>`))}</div></div>`;
  }
  return html`<code class="mono body-sm wrap-any">${JSON.stringify(d)}</code>`;
}

// Journal-wide coverage: what reviewers declared that our publication data should show, and what it missed.
function coverageSection(c) {
  if (!c) return "";
  const kinds = Object.entries(c.by_kind || {});
  return html`<section class="card stack-sm" aria-labelledby="h-cov">
    <h2 id="h-cov" class="section-title">${icon("search")}Data coverage from reviewer declarations</h2>
    <p class="body-sm muted">When reviewers declare a co-authorship or shared institution, we check whether our publication data
      shows it too. Every relationship it missed is a blind spot in the data. Advisor, family, personal and financial ties, and
      relationships older than the policy window, are not counted: the rules cannot or do not look for them.</p>
    ${c.reviewers_reconciled ? html`
      <div class="tiles tiles-4" style="--n:4">
        <div class="tile v-tile"><span class="label">${icon("id")}Declared, should be in our data</span><span class="num">${c.detectable_declared}</span></div>
        <div class="tile v-tile c-CLEAR"><span class="label">${icon("checkCircle")}Confirmed by our data</span><span class="num">${c.confirmed_by_data}<small>of ${c.detectable_declared}</small></span></div>
        <div class="tile v-tile ${c.blind_spots ? "err" : ""}"><span class="label">${icon("question")}Blind spots</span><span class="num">${c.blind_spots}</span></div>
        <div class="tile v-tile ${c.undeclared_found ? "c-CONFLICT" : ""}"><span class="label">${icon("triangle")}Undeclared links found</span><span class="num">${c.undeclared_found}</span></div>
      </div>
      ${kinds.length ? html`<div class="table-wrap"><table class="data cards">
        <caption class="sr-only">Declared relationships by kind</caption>
        <thead><tr><th scope="col">Kind</th><th scope="col">Declared</th><th scope="col">Confirmed</th><th scope="col">Not found</th><th scope="col">Could not check</th></tr></thead>
        <tbody>${kinds.map(([k, v]) => html`<tr><td data-label="Kind">${DECL_TYPES[k] || k}</td><td class="mono" data-label="Declared">${v.declared}</td>
          <td class="mono" data-label="Confirmed">${v.confirmed}</td><td class="mono" data-label="Not found">${v.not_found}</td>
          <td class="mono" data-label="Could not check">${v.check_skipped}</td></tr>`)}</tbody></table></div>` : ""}
      ${c.blind_spot_list.length ? html`<h3 class="label">Blind spots</h3><ul class="blind-list">${c.blind_spot_list.map((b) => html`<li class="decl o-data_gap">
          <div class="row"><strong>${b.reviewer_name || b.reviewer_id}</strong><span class="chip chip-id">${b.manuscript_id}</span>
            <span class="chip v-UNVERIFIED">${icon("question")}${b.gap_reason === "check_skipped" ? "Could not check" : "Not in our data"}</span></div>
          <span class="body-sm">Declared ${declaredText(b)}; ${b.gap_reason === "check_skipped"
            ? `${b.rule_ids.join(" and ")} could not run (missing data)` : `${b.rule_ids.join(" and ")} found nothing`}.
            <a href="#/runs/${enc(b.run_id)}/candidates/${enc(b.reviewer_id)}">Open dossier</a></span></li>`)}</ul>` : ""}`
      : html`<p class="muted">No declarations checked yet. After invitations are sent, use <strong>Check replies</strong> on a run's Invitations page.</p>`}
  </section>`;
}

export async function render(ctx) {
  const { main } = ctx;
  mount(main, loading("Loading audit log"));
  let rows, cov;
  try { [rows, cov] = await Promise.all([api.audit(200), api.coverage()]); } catch (e) {
    mount(main, html`<h1 class="t-xl">Audit log</h1>${errorState(e)}`);
    return;
  }
  mount(main, html`
  <header class="page-head">
    <div class="eyebrow"><span class="label">Audit trail</span><span class="label-sm">· newest first · ${plural(rows.length, "entry", "entries")}</span></div>
    <h1 class="t-xl">Audit log</h1>
    <p class="muted body-lg">Every approval (with override justifications), invitation batch, reviewer reply and policy change,
      and what reviewers' declarations reveal about our data.</p>
  </header>
  ${coverageSection(cov)}
  <div style="height:var(--s-lg)"></div>
  ${rows.length ? html`<div class="table-wrap"><table class="data cards">
    <caption class="sr-only">Audit entries</caption>
    <thead><tr><th scope="col">When</th><th scope="col">Who</th><th scope="col">Action</th><th scope="col">Details</th></tr></thead>
    <tbody>${rows.map((a) => {
      const m = ACTIONS[a.action] || { label: a.action, cls: "v-NEUTRAL", icon: "info" };
      return html`<tr><td class="nowrap mono body-sm" data-label="When">${fmtTime(a.ts)}</td><td data-label="Who">${a.actor}</td>
        <td><span class="badge ${m.cls}">${icon(m.icon)}${m.label}</span></td><td class="wrap-any">${details(a)}</td></tr>`;
    })}</tbody></table></div>`
    : emptyState("No audit entries yet", "Approvals, invitations and policy changes will be listed here.")}`);
}
