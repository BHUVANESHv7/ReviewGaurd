// #/audit: approvals (with override justifications), invitations and policy changes.
import { api } from "../api.js";
import { emptyState, enc, errorState, fmtTime, html, icon, loading, mount, plural } from "../util.js";

const ACTIONS = {
  approved: { label: "Approval", cls: "v-NAVY", icon: "gavel" },
  invitations_sent: { label: "Invitations", cls: "v-CLEAR", icon: "send" },
  policy_updated: { label: "Policy change", cls: "v-OVERLOADED", icon: "policy" },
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
  return html`<code class="mono body-sm wrap-any">${JSON.stringify(d)}</code>`;
}

export async function render(ctx) {
  const { main } = ctx;
  mount(main, loading("Loading audit log"));
  let rows;
  try { rows = await api.audit(200); } catch (e) {
    mount(main, html`<h1 class="t-xl">Audit log</h1>${errorState(e)}`);
    return;
  }
  mount(main, html`
  <header class="page-head">
    <div class="eyebrow"><span class="label">Audit trail</span><span class="label-sm">· newest first · ${plural(rows.length, "entry", "entries")}</span></div>
    <h1 class="t-xl">Audit log</h1>
    <p class="muted body-lg">Every approval (with override justifications), every invitation batch and every policy change.</p>
  </header>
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
