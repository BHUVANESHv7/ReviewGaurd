// Editors: #/declarations (cases queue) and #/declarations/{cid} (case: versions, evidence, clarification,
// verdict, history, actions). Only editors reach these pages; the server enforces it on every call.
import { api } from "../api.js";
import { announce, emptyState, enc, errorState, fmtTime, html, hydrateIcons, icon, loading, mount, toast, verdictBadge } from "../util.js";

const CASE_STATUS = {
  awaiting_reviewer: { label: "Awaiting reviewer", cls: "v-OVERLOADED" },
  awaiting_editor: { label: "Awaiting editor", cls: "v-FLAG" },
  escalated: { label: "Escalated", cls: "v-CONFLICT" },
  resolved: { label: "Dismissed", cls: "v-CLEAR" },
  closed_conflict: { label: "Conflict confirmed", cls: "v-CONFLICT" },
  closed_unresolved: { label: "Unresolved (ineligible)", cls: "v-UNVERIFIED" },
};
const ITEM = {
  MATCH: { cls: "v-CLEAR", label: "Match" },
  DISCREPANCY: { cls: "v-CONFLICT", label: "Discrepancy" },
  REQUIRES_REVIEW: { cls: "v-FLAG", label: "Requires review" },
  UNVERIFIED: { cls: "v-UNVERIFIED", label: "Unverified" },
};
const ACTION = {
  dismiss: { label: "Dismiss", help: "A data error, or a link that does not count under the policy. The reviewer becomes eligible if nothing else is open." },
  request_clarification: { label: "Ask the reviewer", help: "Send a neutral question; the case waits for their answer." },
  confirm_conflict: { label: "Confirm conflict", help: "Treated as CONFLICT. The invitation is withdrawn with a neutral message and the next suitable reviewer is suggested." },
  mark_unresolved: { label: "Mark unresolved", help: "Closes the case; the reviewer stays ineligible." },
  escalate: { label: "Escalate", help: "Assign to the editor-in-chief: only a senior editor can then resolve it." },
};
const EVENT = {
  opened: "Case opened by the comparison", declaration_updated: "Reviewer submitted a new declaration version",
  clarification_requested: "Clarification requested", clarification_response: "Reviewer answered",
  escalated: "Escalated to a senior editor", decision: "Decision",
};

export const key = () => "declarations";

function evidenceLine(e) {
  if (e.kind === "paper") {
    return html`${icon("file")}<span>“${e.title}” (${e.year}${e.doi ? html`, <span class="mono">doi:${e.doi}</span>` : ""}) with <strong>${e.with_author}</strong>
      <span class="muted">· ${e.source}${e.strength !== "direct" ? ` · ${e.strength.replace("_", " ")} record link` : ""}</span></span>`;
  }
  return html`${icon("building")}<span>${e.institution} (${e.start}–${e.end}${e.current ? ", both current" : ""}) with <strong>${e.with_author}</strong>
    ${e.outside_policy_window ? html`<span class="chip v-UNVERIFIED">outside the policy window</span>` : ""}
    <span class="muted">· ${e.source}</span></span>`;
}

function itemBlock(it) {
  const s = ITEM[it.status];
  return html`<li class="decl-item-row ${it.status === "MATCH" ? "is-match" : ""}">
    <div class="row-between row-top"><span class="strong">${it.question}</span><span class="chip ${s.cls}">${s.label}</span></div>
    <span class="body-sm">Answer: <strong>${it.answer === "yes" ? "Yes" : it.answer === "no" ? "No" : "Free text"}</strong>${it.details ? html` — ${it.details}` : ""}</span>
    ${it.evidence.length ? html`<ul class="works">${it.evidence.map((e) => html`<li>${evidenceLine(e)}</li>`)}</ul>` : ""}
    ${it.notes.length ? html`<span class="body-sm muted">${it.notes.join(" ")}</span>` : ""}
    ${it.status !== "MATCH" ? html`<span class="help">${it.rule}</span>` : ""}
  </li>`;
}

export async function render(ctx) {
  const { main } = ctx;
  let cid = null;
  let data = null;
  let filter = "";

  async function list() {
    mount(main, loading("Loading declaration cases"));
    let rows;
    try { rows = await api.cases(filter); } catch (e) { mount(main, errorState(e)); return; }
    const tabs = [["", "All"], ["awaiting_editor", "Awaiting editor"], ["awaiting_reviewer", "Awaiting reviewer"], ["escalated", "Escalated"]];
    mount(main, html`<header class="page-head"><div class="eyebrow"><span class="label">Declaration reconciliation</span></div>
      <h1 class="t-xl">Declarations</h1>
      <p class="muted body-lg">Cases where a reviewer's declaration differs from the evidence, or needs a decision. Only editors resolve them, always with a written reason.</p></header>
      <div class="chips" role="group" aria-label="Filter by status">${tabs.map(([v, l]) => html`<button type="button" class="chip ${filter === v ? "v-NAVY" : ""}" data-filter="${v}">${l}</button>`)}</div>
      ${rows.length ? html`<ul class="stack-sm plain-list" style="margin-top:12px">${rows.map((c) => html`<li class="card stack-xs">
        <div class="row-between"><span class="row"><span class="chip chip-id">${c.manuscript_id}</span><strong>${c.reviewer_name}</strong></span>
          <span class="chip ${CASE_STATUS[c.status].cls}">${CASE_STATUS[c.status].label}</span></div>
        <a class="strong" href="#/declarations/${enc(c.case_id)}">${c.manuscript_title}</a>
        <span class="body-sm muted">Opened ${fmtTime(c.opened_at)} · version ${c.version ?? "–"}${c.summary ? ` · ${c.summary.DISCREPANCY} discrepancy, ${c.summary.REQUIRES_REVIEW} requires review, ${c.summary.UNVERIFIED} unverified` : ""}</span></li>`)}</ul>`
        : emptyState("No cases", filter ? "Nothing with this status." : "No declaration needs a decision.")}`);
  }

  function actionsCard(c) {
    if (!c.open) {
      const d = c.decision;
      return html`<section class="card stack-sm"><h2 class="section-title">${icon("gavel")}Decision</h2>
        <p><span class="chip ${CASE_STATUS[c.status].cls}">${CASE_STATUS[c.status].label}</span></p>
        ${d ? html`<p class="body-sm">Reason: “${d.reason}”</p>` : ""}</section>`;
    }
    return html`<form class="card stack-sm" id="case-action" novalidate aria-labelledby="h-act">
      <h2 id="h-act" class="section-title">${icon("gavel")}Decide</h2>
      ${c.escalated ? html`<div class="banner warn">${icon("triangle")}<p>Escalated: only a senior editor can act on this case.</p></div>` : ""}
      <fieldset class="stack-xs"><legend class="field-label">Action</legend>
        ${data.actions.map((a, i) => html`<label class="check"><input type="radio" name="action" value="${a}" ${i === 0 ? "checked" : ""}>
          <span><strong>${ACTION[a].label}</strong> <span class="help">${ACTION[a].help}</span></span></label>`)}</fieldset>
      <div class="field"><label for="ca-reason">Reason (required, kept in the audit log)</label>
        <textarea class="textarea" id="ca-reason" rows="2" maxlength="4000"></textarea></div>
      <div class="field" data-for="request_clarification" hidden><label for="ca-msg">Message the reviewer will read (neutral; in double-blind journals it must not name or point to an author)</label>
        <textarea class="textarea" id="ca-msg" rows="2" maxlength="2000">Could you please confirm </textarea></div>
      <div class="field" data-for="dismiss" hidden><label for="ca-corr">Correction note for the data team (optional)</label>
        <select class="select" id="ca-corr"><option value="">No correction</option><option value="wrong_identity">Wrong identity (records belong to someone else)</option>
          <option value="outdated_record">Outdated or incorrect record</option></select></div>
      <p class="field-error" id="ca-err" role="alert" hidden></p>
      <button class="btn btn-primary" style="align-self:flex-start" type="submit">${icon("check")}Record decision</button>
    </form>`;
  }

  function draw() {
    const c = data.case;
    const latest = data.declarations[data.declarations.length - 1];
    mount(main, html`<header class="page-head"><a class="back-link" href="#/declarations">${icon("arrowLeft")}Declarations</a>
      <div class="eyebrow"><span class="chip chip-id">${c.manuscript_id}</span><span class="chip ${CASE_STATUS[c.status].cls}">${CASE_STATUS[c.status].label}</span>
        ${c.escalated ? html`<span class="chip v-CONFLICT">Escalated</span>` : ""}</div>
      <h1 class="t-xl">${data.reviewer.name}</h1>
      <p class="muted body-lg">${data.manuscript?.title || ""}</p></header>
      <div class="grid-12"><div class="col-8 stack">
        ${latest ? html`<section class="card stack-sm" aria-labelledby="h-cmp"><h2 id="h-cmp" class="section-title">${icon("id")}Declaration v${latest.version} vs evidence</h2>
          ${latest.result ? html`<ul class="stack-sm plain-list">${latest.result.items.filter((it) => it.status !== "MATCH").map(itemBlock)}</ul>
            <details><summary class="body-sm">Matching answers (${latest.result.items.filter((it) => it.status === "MATCH").length})</summary>
              <ul class="stack-sm plain-list">${latest.result.items.filter((it) => it.status === "MATCH").map(itemBlock)}</ul></details>`
            : html`<p class="muted">Not checked yet.</p>`}</section>` : ""}
        ${data.declarations.length > 1 ? html`<section class="card stack-sm"><h2 class="section-title">${icon("clock")}All versions</h2>
          ${data.declarations.slice(0, -1).reverse().map((v) => html`<details><summary class="body-sm">Version ${v.version} · ${fmtTime(v.submitted_at)}</summary>
            ${v.result ? html`<ul class="stack-sm plain-list">${v.result.items.map(itemBlock)}</ul>` : ""}</details>`)}</section>` : ""}
        <section class="card stack-sm" aria-labelledby="h-hist"><h2 id="h-hist" class="section-title">${icon("audit")}History</h2>
          <ol class="timeline plain-list stack-xs">${data.events.map((e) => html`<li class="body-sm"><span class="mono muted">${fmtTime(e.created_at)}</span>
            <strong>${EVENT[e.kind] || e.kind}</strong>${e.kind === "decision" ? html`: ${ACTION[e.payload.action]?.label || e.payload.action}` : ""}
            · <span class="muted">${e.actor_name} (${e.actor_role})</span>
            ${e.payload.message ? html`<br>“${e.payload.message}”` : ""}
            ${e.payload.response ? html`<br>${(data.response_options.find(([k]) => k === e.payload.response) || [, e.payload.response])[1]}: “${e.payload.explanation}”` : ""}
            ${e.payload.reason ? html`<br><span class="muted">Reason:</span> “${e.payload.reason}”` : ""}</li>`)}</ol></section>
      </div><aside class="col-4 stack">
        ${actionsCard(c)}
        <section class="card stack-sm"><h2 class="section-title">${icon("shield")}Conflict check (R1–R8)</h2>
          ${data.verdict ? html`<div class="row">${verdictBadge(data.verdict.verdict)}${data.verdict.overridden ? html`<span class="chip">overridden at approval</span>` : ""}</div>
            <p class="body-sm muted">${data.verdict.rules.length ? `Rules fired: ${data.verdict.rules.join(", ")}` : "No rule fired."} A declaration never changes this verdict.</p>` : html`<p class="muted">No report.</p>`}
          <a class="btn-text navy" href="#/runs/${enc(c.run_id)}/candidates/${enc(c.reviewer_id)}">${icon("eye")}Dossier</a></section>
        ${data.corrections.length ? html`<section class="card stack-sm"><h2 class="section-title">Correction notes</h2>
          ${data.corrections.map((x) => html`<p class="body-sm"><strong>${x.kind.replace("_", " ")}</strong>: ${x.note} <span class="muted">(${x.created_by})</span></p>`)}</section>` : ""}
      </aside></div>`);
    hydrateIcons(main);
    syncAction();
  }

  function syncAction() {
    const form = main.querySelector("#case-action");
    if (!form) return;
    const a = form.querySelector("input[name=action]:checked").value;
    form.querySelectorAll("[data-for]").forEach((el) => { el.hidden = el.dataset.for !== a; });
  }

  async function one(id) {
    cid = id;
    mount(main, loading("Loading the case"));
    try { data = await api.caseDetail(cid); } catch (e) {
      mount(main, e.status === 404 ? emptyState("Case not found", "") : errorState(e));
      return;
    }
    draw();
  }

  main.onclick = (e) => {
    const f = e.target.closest("[data-filter]");
    if (f) { filter = f.dataset.filter; list(); }
  };
  main.onchange = (e) => { if (e.target.name === "action") syncAction(); };
  main.onsubmit = async (e) => {
    if (e.target.id !== "case-action") return;
    e.preventDefault();
    const form = e.target;
    const err = form.querySelector("#ca-err");
    const action = form.querySelector("input[name=action]:checked").value;
    const body = { action, reason: form.querySelector("#ca-reason").value.trim() };
    if (action === "request_clarification") body.message = form.querySelector("#ca-msg").value.trim();
    if (action === "dismiss" && form.querySelector("#ca-corr").value) body.correction = { kind: form.querySelector("#ca-corr").value, note: body.reason };
    const btn = form.querySelector("[type=submit]");
    btn.disabled = true;
    try {
      const res = await api.caseAction(cid, body);
      data = await api.caseDetail(cid);
      draw();
      const msg = res.notice?.suggestion ? `Recorded. Next suggested reviewer: ${res.notice.suggestion.name} (see the run's invitations).` : "Decision recorded.";
      toast(msg); announce(msg);
    } catch (ex) { err.textContent = ex.message; err.hidden = false; btn.disabled = false; }
  };

  async function show(params) {
    if (params.cid) await one(params.cid);
    else { cid = null; await list(); }
  }
  await show(ctx.params);
  return { update: (params) => show(params) };
}
