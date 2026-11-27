// Reviewer portal: #/my (own invitations) and #/my/invitations/{iid} (answer, declare, clarify, read).
// Reviewers only ever see their own invitations: the server checks every request.
import { api } from "../api.js";
import { announce, emptyState, enc, errorState, fmtTime, html, hydrateIcons, icon, loading, mount, toast } from "../util.js";

const STATUS = {
  sent: { label: "Awaiting your answer", cls: "v-OVERLOADED" },
  accepted: { label: "Accepted", cls: "v-CLEAR" },
  declined: { label: "Declined", cls: "v-UNVERIFIED" },
  withdrawn: { label: "Withdrawn", cls: "v-UNVERIFIED" },
};
// Neutral wording for where the reviewer stands.
const STAGE = {
  needs_answer: "Please accept or decline the invitation.",
  needs_declaration: "Thank you for accepting. Before you receive the full manuscript, please answer the questions below.",
  received: "Thank you. Your declaration has been received and is being checked.",
  under_review: "Thank you. The editor is looking at your declaration and may ask you to confirm some details.",
  awaiting_you: "The editor has asked you to confirm some details below.",
  cleared: "Thank you. Your declaration is complete: the full manuscript is available below.",
  ineligible: "Thank you. The editor has decided not to proceed with this review. You do not need to do anything.",
  declined: "You declined this invitation. Thank you for letting us know.",
  withdrawn: "This invitation has been withdrawn. Thank you for your time.",
};

export const key = () => "reviewer";

export async function render(ctx) {
  const { main } = ctx;
  let iid = null;
  let data = null;
  let manuscript = null;
  let editing = false;

  async function list() {
    mount(main, loading("Loading your invitations"));
    let res;
    try { res = await api.myInvitations(); } catch (e) { mount(main, errorState(e)); return; }
    mount(main, html`<header class="page-head"><div class="eyebrow"><span class="label">Reviewer</span></div>
      <h1 class="t-xl">My reviews</h1>
      <p class="muted body-lg">Invitations sent to you, ${res.reviewer.name}.</p></header>
      ${res.invitations.length ? html`<ul class="stack-sm plain-list">${res.invitations.map((i) => html`<li class="card stack-xs">
        <div class="row-between"><span class="chip chip-id">${i.manuscript_id}</span>
          <span class="chip ${STATUS[i.status].cls}">${STATUS[i.status].label}</span></div>
        <a class="strong" href="#/my/invitations/${enc(i.invitation_id)}">${i.title}</a>
        <span class="body-sm muted">Invited ${fmtTime(i.sent_at)}</span></li>`)}</ul>`
        : emptyState("No invitations yet", "When an editor invites you to review a manuscript, it appears here.")}`);
  }

  function answerLabel(v) { return v.answer === "yes" ? html`<strong>Yes</strong>${v.details ? html`: ${v.details}` : ""}` : "No"; }

  function declarationForm(st) {
    const last = st.declarations[st.declarations.length - 1];
    const prev = (qid) => last?.answers?.[qid] || {};
    return html`<form class="card pad-lg stack" id="decl-form" novalidate aria-labelledby="h-decl">
      <h2 id="h-decl" class="section-title">${icon("id")}${last ? "Correct your declaration" : "Competing interests"}</h2>
      <p class="body-sm muted">Please answer each question; nothing is pre-selected. A “Yes” does not rule you out: it helps the editor make a fair decision.
        ${last ? "Your earlier answers are kept; this becomes a new version." : ""}</p>
      ${st.questions.map((q, n) => html`<fieldset class="stack-xs decl-q" data-q="${q.id}">
        <legend class="strong">${n + 1}. ${q.text}</legend>
        <div class="segmented">
          <label><input type="radio" name="q-${q.id}" value="no" ${prev(q.id).answer === "no" ? "checked" : ""}><span>No</span></label>
          <label><input type="radio" name="q-${q.id}" value="yes" ${prev(q.id).answer === "yes" ? "checked" : ""}><span>Yes</span></label></div>
        <div class="field" data-details ${prev(q.id).answer === "yes" ? "" : "hidden"}>
          <label for="d-${q.id}">Details (names, years, a short description)</label>
          <textarea class="textarea" id="d-${q.id}" rows="2" maxlength="1500">${prev(q.id).details || ""}</textarea></div>
      </fieldset>`)}
      ${st.free_text_allowed ? html`<div class="field"><label for="d-free">Anything else you would like the editor to know (optional)</label>
        <textarea class="textarea" id="d-free" rows="3" maxlength="3000">${last?.free_text || ""}</textarea></div>` : ""}
      <p class="field-error" id="decl-err" role="alert" hidden></p>
      <div class="row"><button class="btn btn-primary" type="submit">${icon("check")}Submit declaration</button>
        ${last ? html`<button class="btn" type="button" data-cancel-edit>Cancel</button>` : ""}</div>
    </form>`;
  }

  function historyBlock(st) {
    if (!st.declarations.length) return "";
    return html`<section class="card stack-sm" aria-labelledby="h-hist"><h2 id="h-hist" class="section-title">${icon("clock")}Your declarations</h2>
      ${st.declarations.slice().reverse().map((d) => html`<details class="stack-xs" ${d === st.declarations[st.declarations.length - 1] ? "open" : ""}>
        <summary class="body-sm"><strong>Version ${d.version}</strong> · submitted ${fmtTime(d.submitted_at)}</summary>
        <ul class="plain">${d.questions.map((q) => html`<li><span class="muted">${q.text}</span><br>${answerLabel(d.answers[q.id] || {})}</li>`)}
          ${d.free_text ? html`<li><span class="muted">Anything else</span><br>${d.free_text}</li>` : ""}</ul></details>`)}
      ${["needs_declaration", "received", "under_review", "awaiting_you", "cleared"].includes(st.status) && !editing
        ? html`<button class="btn" style="align-self:flex-start" type="button" data-edit>${icon("refresh")}Correct my declaration</button>` : ""}
    </section>`;
  }

  function clarifications(st) {
    const open = (st.clarifications || []).filter((c) => !c.answered);
    const done = (st.clarifications || []).filter((c) => c.answered);
    if (!open.length && !done.length) return "";
    return html`<section class="card stack-sm" aria-labelledby="h-clar"><h2 id="h-clar" class="section-title">${icon("mail")}Questions from the editor</h2>
      ${open.map((c) => html`<form class="stack-xs inset" data-clar="${c.event_id}" novalidate>
        <p>${c.message}</p>
        <fieldset class="stack-xs"><legend class="field-label">Your response</legend>
          ${(st.response_options || []).map(([v, label], i) => html`<label class="check"><input type="radio" name="c-${c.event_id}" value="${v}"><span>${label}</span></label>`)}</fieldset>
        <div class="field"><label for="ce-${c.event_id}">A short explanation</label>
          <textarea class="textarea" id="ce-${c.event_id}" rows="2" maxlength="2000"></textarea></div>
        <p class="field-error" data-clar-err role="alert" hidden></p>
        <button class="btn btn-primary" style="align-self:flex-start" type="submit">${icon("send")}Send response</button></form>`)}
      ${done.map((c) => html`<div class="stack-xs body-sm"><p class="muted">${c.message}</p><p>You answered: <strong>${c.answer_label}</strong>. ${c.explanation}</p></div>`)}
    </section>`;
  }

  function draw() {
    const i = data.invitation;
    const st = data.declaration;
    const showForm = i.status === "accepted" && st.questions.length && (st.status === "needs_declaration" || editing);
    mount(main, html`<header class="page-head"><a class="back-link" href="#/my">${icon("arrowLeft")}My reviews</a>
      <div class="eyebrow"><span class="chip chip-id">${i.manuscript_id}</span><span class="chip ${STATUS[i.status].cls}">${STATUS[i.status].label}</span></div>
      <h1 class="t-xl">${i.title}</h1></header>
      <div class="banner ${st.status === "cleared" ? "ok" : "info"}" role="status">${icon(st.status === "cleared" ? "checkCircle" : "info")}<p>${STAGE[st.status] || ""}</p></div>
      <div class="stack">
      ${i.status === "sent" ? html`<section class="card stack-sm"><h2 class="section-title">${icon("mail")}Invitation</h2>
        <p>Would you be able to review this manuscript?</p>
        <div class="row"><button class="btn btn-primary" type="button" data-respond="accepted">${icon("check")}Accept</button>
          <button class="btn" type="button" data-respond="declined">Decline</button></div></section>` : ""}
      ${clarifications(st)}
      ${showForm ? declarationForm(st) : ""}
      ${historyBlock(st)}
      <section class="card stack-sm"><h2 class="section-title">Abstract</h2><p>${i.abstract}</p>
        ${i.keywords.length ? html`<div class="chips">${i.keywords.map((k) => html`<span class="chip">${k}</span>`)}</div>` : ""}</section>
      ${st.manuscript_access ? html`<section class="card stack-sm"><h2 class="section-title">${icon("file")}Full manuscript</h2>
        ${manuscript ? html`${manuscript.authors ? html`<p class="body-sm"><strong>Authors:</strong> ${manuscript.authors.join(", ")}</p>` : html`<p class="body-sm muted">Double-blind review: the authors are not shown.</p>`}
          <p>${manuscript.full_text}</p>` : html`<button class="btn btn-primary" style="align-self:flex-start" type="button" data-open-ms>${icon("file")}Open the full manuscript</button>`}</section>`
        : i.status === "accepted" ? html`<p class="body-sm muted">${icon("lock")} The full manuscript becomes available once your declaration has been checked.</p>` : ""}
      </div>`);
    hydrateIcons(main);
  }

  async function one(id) {
    iid = id;
    mount(main, loading("Loading the invitation"));
    try { data = await api.myInvitation(iid); } catch (e) {
      mount(main, e.status === 404 ? emptyState("Invitation not found", "It does not exist or is not yours.") : errorState(e));
      return;
    }
    manuscript = null;
    editing = false;
    draw();
  }

  async function reload(msg) {
    data = await api.myInvitation(iid);
    editing = false;
    draw();
    if (msg) { toast(msg); announce(msg); }
  }

  main.onclick = async (e) => {
    const r = e.target.closest("[data-respond]");
    if (r) {
      r.disabled = true;
      try { await api.myRespond(iid, r.dataset.respond); await reload(r.dataset.respond === "accepted" ? "Thank you for accepting." : "Invitation declined."); }
      catch (ex) { toast(ex.message); r.disabled = false; }
      return;
    }
    if (e.target.closest("[data-edit]")) { editing = true; draw(); main.querySelector("#decl-form")?.scrollIntoView(); return; }
    if (e.target.closest("[data-cancel-edit]")) { editing = false; draw(); return; }
    if (e.target.closest("[data-open-ms]")) {
      try { manuscript = await api.myManuscript(iid); draw(); } catch (ex) { toast(ex.message); }
    }
  };
  main.onchange = (e) => {
    const q = e.target.closest(".decl-q");
    if (q && e.target.type === "radio") {
      q.querySelector("[data-details]").hidden = e.target.value !== "yes";
      q.classList.remove("is-invalid");
    }
  };
  main.onsubmit = async (e) => {
    e.preventDefault();
    const form = e.target;
    if (form.id === "decl-form") {
      const err = form.querySelector("#decl-err");
      const qs = data.declaration.questions;
      const open = qs.filter((q) => !form.querySelector(`input[name="q-${q.id}"]:checked`));
      form.querySelectorAll(".decl-q").forEach((f) => f.classList.toggle("is-invalid", open.some((q) => q.id === f.dataset.q)));
      if (open.length) {
        err.textContent = `Please answer Yes or No to every question (${open.length} not answered: question${open.length > 1 ? "s" : ""} ${open.map((q) => qs.indexOf(q) + 1).join(", ")}).`;
        err.hidden = false;
        form.querySelector(`input[name="q-${open[0].id}"]`).focus();
        return;
      }
      const answers = qs.map((q) => ({
        question_id: q.id, answer: form.querySelector(`input[name="q-${q.id}"]:checked`).value,
        details: form.querySelector(`#d-${q.id}`).value.trim() }));
      const free = form.querySelector("#d-free")?.value.trim() || "";
      const btn = form.querySelector("[type=submit]");
      btn.disabled = true;
      try { await api.myDeclare(iid, { answers, free_text: free }); await reload("Declaration submitted. Thank you."); }
      catch (ex) { err.textContent = ex.message; err.hidden = false; btn.disabled = false; }
    } else if (form.dataset.clar) {
      const err = form.querySelector("[data-clar-err]");
      const choice = form.querySelector(`input[name="c-${form.dataset.clar}"]:checked`)?.value;
      if (!choice) {
        err.textContent = "Please choose the response that fits.";
        err.hidden = false;
        form.querySelector(`input[name="c-${form.dataset.clar}"]`)?.focus();
        return;
      }
      const explanation = form.querySelector(`#ce-${form.dataset.clar}`).value.trim();
      try { await api.myClarify(iid, { event_id: Number(form.dataset.clar), response: choice, explanation }); await reload("Response sent. Thank you."); }
      catch (ex) { err.textContent = ex.message; err.hidden = false; }
    }
  };

  async function show(params) {
    if (params.iid) await one(params.iid);
    else { iid = null; await list(); }
  }
  await show(ctx.params);
  return { update: (params) => show(params) };
}
