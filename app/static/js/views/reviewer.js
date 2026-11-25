// Reviewer portal: #/my (own invitations) and #/my/invitations/{iid} (one invitation).
// Reviewers only ever see their own invitations: the server checks every request.
import { api } from "../api.js";
import { emptyState, enc, errorState, fmtTime, html, icon, loading, mount } from "../util.js";

const STATUS = {
  sent: { label: "Awaiting your answer", cls: "v-OVERLOADED" },
  accepted: { label: "Accepted", cls: "v-CLEAR" },
  declined: { label: "Declined", cls: "v-UNVERIFIED" },
  withdrawn: { label: "Withdrawn", cls: "v-UNVERIFIED" },
};

export const key = () => "reviewer";

export async function render(ctx) {
  const { main } = ctx;

  async function list() {
    mount(main, loading("Loading your invitations"));
    let data;
    try { data = await api.myInvitations(); } catch (e) { mount(main, errorState(e)); return; }
    mount(main, html`<header class="page-head"><div class="eyebrow"><span class="label">Reviewer</span></div>
      <h1 class="t-xl">My reviews</h1>
      <p class="muted body-lg">Invitations sent to you, ${data.reviewer.name}.</p></header>
      ${data.invitations.length ? html`<ul class="stack-sm plain-list">${data.invitations.map((i) => html`<li class="card stack-xs">
        <div class="row-between"><span class="chip chip-id">${i.manuscript_id}</span>
          <span class="chip ${STATUS[i.status].cls}">${STATUS[i.status].label}</span></div>
        <a class="strong" href="#/my/invitations/${enc(i.invitation_id)}">${i.title}</a>
        <span class="body-sm muted">Invited ${fmtTime(i.sent_at)}</span></li>`)}</ul>`
        : emptyState("No invitations yet", "When an editor invites you to review a manuscript, it appears here.")}`);
  }

  async function one(iid) {
    mount(main, loading("Loading the invitation"));
    let data;
    try { data = await api.myInvitation(iid); } catch (e) {
      mount(main, e.status === 404 ? emptyState("Invitation not found", "It does not exist or is not yours.") : errorState(e));
      return;
    }
    const i = data.invitation;
    mount(main, html`<header class="page-head"><a class="back-link" href="#/my">${icon("arrowLeft")}My reviews</a>
      <div class="eyebrow"><span class="chip chip-id">${i.manuscript_id}</span><span class="chip ${STATUS[i.status].cls}">${STATUS[i.status].label}</span></div>
      <h1 class="t-xl">${i.title}</h1></header>
      <section class="card stack-sm"><h2 class="section-title">Abstract</h2><p>${i.abstract}</p>
        ${i.keywords.length ? html`<div class="chips">${i.keywords.map((k) => html`<span class="chip">${k}</span>`)}</div>` : ""}
      </section>`);
  }

  async function show(params) {
    if (params.iid) await one(params.iid);
    else await list();
  }
  await show(ctx.params);
  return { update: (params) => show(params) };
}
