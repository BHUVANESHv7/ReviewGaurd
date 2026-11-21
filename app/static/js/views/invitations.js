// #/runs/{id}/invitations: result of sending (created vs already_sent) and send errors.
import { api } from "../api.js";
import {
  announce, avatar, emptyState, enc, errorState, fmtTime, html, icon, loading, mount, plural, statusPill, verdictBadge,
} from "../util.js";

export async function render(ctx) {
  const { main, params } = ctx;
  const rid = params.id;
  let poll = null;
  ctx.onCleanup(() => clearTimeout(poll));
  mount(main, loading("Loading invitations"));

  let ms = null;
  async function load(first) {
    let view;
    try {
      view = await api.run(rid);
      if (!ms) ms = await api.manuscript(view.manuscript_id).catch(() => null);
    } catch (e) {
      if (first) mount(main, html`<h1 class="t-lg">Invitations</h1>${e.status === 404 ? emptyState("Run not found", `There is no run ${rid}.`) : errorState(e)}`);
      return;
    }
    draw(view);
    if (view.status === "pending" || view.status === "running") poll = setTimeout(() => load(false), 1000);
    else if (!first) announce(`Invitations ${view.status === "completed" ? "sent" : view.status.replace(/_/g, " ")}`);
  }

  function draw(v) {
    const name = (id) => v.reports[id]?.candidate_name || v.candidates[id]?.name || id;
    const created = v.invitations.filter((i) => i.status === "created");
    const dup = v.invitations.filter((i) => i.status === "already_sent");
    const appr = v.approval;
    const busy = v.status === "pending" || v.status === "running";
    const head = html`<header class="page-head">
      <a class="back-link" href="#/runs/${enc(rid)}/review">${icon("arrowLeft")}Shortlist</a>
      <div class="eyebrow"><span class="chip chip-id">${v.manuscript_id}</span>${statusPill(v.status)}</div>
      <h1 class="t-xl">Invitations</h1>
      ${ms ? html`<p class="muted body-lg">${ms.title}</p>` : ""}
    </header>`;

    if (!appr) {
      mount(main, html`${head}${emptyState("Nothing approved yet",
        v.status === "awaiting_approval" ? "Choose reviewers on the shortlist and approve to send invitations." : "This run has not reached the approval step.",
        html`<a class="btn btn-primary" href="#/runs/${enc(rid)}/${v.status === "awaiting_approval" ? "review" : ""}">${v.status === "awaiting_approval" ? "Go to shortlist" : "Open pipeline"}</a>`)}`);
      return;
    }

    mount(main, html`${head}
    <div class="grid-12">
      <div class="col-8 stack">
        ${busy ? html`<div class="banner info" role="status">${icon("loader", "spin")}<div><span class="banner-title">Sending</span>
          <p>Approved. The editorial service is recording the invitations…</p></div></div>` : ""}
        ${v.status === "failed" ? html`<div class="banner danger" role="alert">${icon("triangle")}<div class="grow"><span class="banner-title">Sending failed</span>
          <p class="wrap-any">${v.error}</p><p>Nothing is lost: <a href="#/runs/${enc(rid)}">resume the run</a> to retry. Invitations are idempotent, so nobody is emailed twice.</p></div></div>` : ""}
        <div class="tiles" style="--n:3">
          <div class="tile v-tile c-CLEAR"><span class="label">${icon("send")}Created</span><span class="num">${created.length}</span></div>
          <div class="tile v-tile c-OVERLOADED"><span class="label">${icon("mail")}Already sent</span><span class="num">${dup.length}</span></div>
          <div class="tile ${v.send_errors.length ? "err" : ""}"><span class="label">Errors</span><span class="num">${v.send_errors.length}</span></div>
        </div>
        <section class="card stack-sm" aria-labelledby="h-inv">
          <h2 id="h-inv" class="section-title">${icon("mail")}Reviewers</h2>
          ${v.invitations.length ? html`<ul class="recipients">${v.invitations.map((i) => html`<li>
            ${avatar(name(i.reviewer_id), "sm")}
            <div class="stack-xs grow"><div class="row"><strong>${name(i.reviewer_id)}</strong>
              ${v.reports[i.reviewer_id] ? verdictBadge(v.reports[i.reviewer_id].verdict) : ""}
              ${i.status === "created" ? html`<span class="chip v-CLEAR">${icon("check")}Invitation created</span>`
                : html`<span class="chip v-OVERLOADED">${icon("mail")}Already sent</span>`}</div>
              ${i.status === "already_sent" ? html`<span class="body-sm">This reviewer was already invited for ${i.manuscript_id} (possibly by an earlier run), so no duplicate email was sent.</span>`
                : html`<span class="body-sm muted">Written to the mock outbox (no real email in this demo).</span>`}
              ${appr.justifications?.[i.reviewer_id] ? html`<span class="body-sm">Override: “${appr.justifications[i.reviewer_id]}”</span>` : ""}
              <span class="mono body-sm muted">${i.invitation_id}</span></div></li>`)}</ul>`
            : busy ? html`<p class="muted">Waiting for results…</p>` : html`<p class="muted">No invitation was recorded.</p>`}
        </section>
        ${v.send_errors.length ? html`<section class="card stack-sm accent-left-failed" aria-labelledby="h-err">
          <h2 id="h-err" class="section-title" style="color:var(--error)">${icon("triangle")}Send errors</h2>
          <ul class="stack-sm" style="list-style:none">${v.send_errors.map((e) => html`<li class="inset"><strong>${name(e.reviewer_id)}</strong>
            <p class="wrap-any body-sm">${e.error}</p></li>`)}</ul></section>` : ""}
      </div>
      <aside class="col-4 stack" aria-label="Approval record">
        <section class="card stack-sm">
          <h2 class="section-title">${icon("gavel")}Approval record</h2>
          <dl class="kv"><dt>Editor</dt><dd>${appr.editor}</dd>
            <dt>Approved</dt><dd>${plural(appr.reviewer_ids.length, "reviewer")}</dd>
            <dt>Overrides</dt><dd>${appr.override_ids.length}</dd>
            ${appr.note ? html`<dt>Note</dt><dd>${appr.note}</dd>` : ""}
            <dt>Updated</dt><dd>${fmtTime(v.updated_at)}</dd></dl>
          <a class="btn-text navy" href="#/audit">${icon("audit")}Audit log</a>
        </section>
        ${!busy ? html`<a class="btn btn-primary btn-lg" href="#/runs/${enc(rid)}/report">${icon("chart")}Run report</a>` : ""}
        <a class="btn" href="#/queue">${icon("inbox")}Back to queue</a>
      </aside>
    </div>`);
  }

  await load(true);
}
