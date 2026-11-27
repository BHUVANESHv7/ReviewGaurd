// #/runs/{id}/invitations: result of sending (created vs already_sent), send errors, and reviewer replies:
// record a reply with its competing-interest declaration, then check it against current data.
import { api } from "../api.js";
import { DECL_TYPES, REPLY, chip, replyKey } from "../recon.js";
import {
  announce, avatar, emptyState, enc, errorState, fmtTime, html, icon, loading, mount, plural, statusPill, store, toast,
  verdictBadge,
} from "../util.js";
import { reconciliationHtml } from "./dossier.js";

const FINISHED = ["completed", "completed_with_errors"];
const FU_STATUS = {
  SENT: { label: "Sent", cls: "v-OVERLOADED", icon: "send" },
  ACCEPTED: { label: "Accepted", cls: "v-CLEAR", icon: "check" },
  DECLINED: { label: "Declined", cls: "v-CONFLICT", icon: "x" },
  NO_RESPONSE: { label: "No response", cls: "v-FLAG", icon: "hourglass" },
  WITHDRAWN: { label: "Withdrawn", cls: "v-UNVERIFIED", icon: "x" },
};
const SUMMARY_ORDER = ["needs_attention", "data_gap", "not_reconciled", "consistent", "portal_accepted", "awaiting",
  "declined", "portal_declined", "portal_withdrawn"];
let itemSeq = 0;

function itemRow(authors) {
  const n = ++itemSeq;
  return html`<div class="decl-item" data-item>
    <div class="field"><label for="dt-${n}">Relationship</label>
      <select class="select" id="dt-${n}" data-f="type">${Object.entries(DECL_TYPES).map(([k, v]) => html`<option value="${k}">${v}</option>`)}</select></div>
    <div class="field"><label for="da-${n}">With manuscript author</label>
      <select class="select" id="da-${n}" data-f="author_name"><option value="">Not specified</option>${authors.map((a) => html`<option>${a}</option>`)}</select></div>
    <div class="field"><label for="dy-${n}">Year</label>
      <input class="input" id="dy-${n}" data-f="year" inputmode="numeric" maxlength="4" placeholder="e.g. 2024"></div>
    <button type="button" class="btn" data-remove-item aria-label="Remove this relationship">${icon("trash")}</button>
    <div class="field note"><label for="dn-${n}">Note (optional)</label>
      <input class="input" id="dn-${n}" data-f="note" maxlength="1000"></div>
  </div>`;
}

function replyForm(r, idx) {
  return html`<form class="reply-form" data-reply-form="${r.invitation_id}" hidden novalidate aria-label="Reply from ${r.name || r.reviewer_id}">
    <fieldset class="stack-xs"><legend class="field-label">Reply</legend>
      <div class="segmented">
        <label><input type="radio" name="acc-${idx}" value="yes" checked data-acc><span>Accepted</span></label>
        <label><input type="radio" name="acc-${idx}" value="no" data-acc><span>Declined</span></label></div></fieldset>
    <div class="stack-sm" data-decl-wrap>
      <span class="field-label">Competing interests the reviewer declared</span>
      <label class="check"><input type="checkbox" data-none><span>Nothing to declare</span></label>
      <div class="stack-sm" data-items></div>
      <button type="button" class="btn-text navy" data-add-item>${icon("plus")}Add a declared relationship</button>
    </div>
    <p class="field-error" data-form-err role="alert" hidden></p>
    <div class="row"><button type="submit" class="btn btn-primary">${icon("check")}Save reply</button>
      <button type="button" class="btn" data-reply-cancel>Cancel</button></div>
  </form>`;
}

export async function render(ctx) {
  const { main, params } = ctx;
  const rid = params.id;
  let poll = null;
  let view = null;
  let replies = null;
  let ms = null;
  let follow = null; // last follow-up check: { checked_at, invitations, notices, now }
  let demo = false;
  let fuBusy = "";
  ctx.onCleanup(() => clearTimeout(poll));
  mount(main, loading("Loading invitations"));

  async function load(first) {
    try {
      view = await api.run(rid);
      if (!ms) ms = await api.manuscript(view.manuscript_id).catch(() => null);
      replies = FINISHED.includes(view.status) && view.invitations.length ? await api.replies(rid).catch(() => null) : null;
      follow = FINISHED.includes(view.status) && view.invitations.length ? await api.followups(rid).catch(() => null) : null;
      if (first) demo = Boolean((await api.health().catch(() => ({}))).demo_mode);
    } catch (e) {
      if (first) mount(main, html`<h1 class="t-lg">Invitations</h1>${e.status === 404 ? emptyState("Run not found", `There is no run ${rid}.`) : errorState(e)}`);
      return;
    }
    draw(view);
    if (view.status === "pending" || view.status === "running") poll = setTimeout(() => load(false), 1000);
    else if (!first) announce(`Invitations ${view.status === "completed" ? "sent" : view.status.replace(/_/g, " ")}`);
  }

  function repliesCard() {
    if (!replies) return "";
    const s = replies.summary;
    return html`<section class="card stack-sm" aria-labelledby="h-rep">
      <div class="card-head" style="margin:0"><h2 id="h-rep" class="section-title">${icon("id")}Replies and declarations</h2>
        <button class="btn btn-primary" type="button" data-reconcile>${icon("refresh")}Check replies</button></div>
      <p class="body-sm muted">Fetches new replies, re-checks every reviewer who accepted on current data, and compares the result
        with the competing interests they declared.</p>
      <div class="chips">${SUMMARY_ORDER.filter((k) => s[k]).map((k) => chip(REPLY, k, html` <strong>${s[k]}</strong>`))}</div>
    </section>`;
  }

  function followupCard(v) {
    if (!follow) return "";
    const window = v.policy?.invitations?.response_window_hours ?? 48;
    const name = (id) => v.reports[id]?.candidate_name || id;
    const open = follow.notices.filter((n) => n.status === "open");
    const done = follow.notices.filter((n) => n.status !== "open");
    const statusRow = (i) => {
      const s = FU_STATUS[i.status];
      return html`<li class="row-between"><span class="row">${avatar(i.name, "sm")}<strong>${i.name}</strong>
        <span class="chip ${s.cls}">${icon(s.icon)}${s.label}</span>
        <span class="mono body-sm muted">${i.hours_since_sent} h since sent</span></span>
        ${demo && i.status === "SENT" ? html`<span class="row"><button class="btn btn-sm" type="button" data-fu-sim="${i.invitation_id}" data-fu-resp="declined">Simulate decline</button>
          <button class="btn btn-sm" type="button" data-fu-sim="${i.invitation_id}" data-fu-resp="accepted">Simulate accept</button></span>` : ""}</li>`;
    };
    const noticeOpen = (n) => html`<div class="banner warn" data-notice="${n.id}">${icon("triangle")}<div class="grow stack-xs">
      <span class="banner-title">${n.kind === "declined" ? "Declined" : n.kind === "withdrawn" ? "Withdrawn (conflict confirmed)" : "No response"}</span>
      <p>${n.message}</p>
      ${n.skipped.length ? html`<p class="body-sm">Passed over: ${n.skipped.map((s) => `${s.name} (${s.reason})`).join("; ")}.</p>` : ""}
      ${n.suggestion?.overridden ? html`<p class="body-sm">${n.suggestion.name} is a FLAG you already overrode with a written reason.</p>` : ""}
      <div class="row">${n.suggestion ? html`<button class="btn btn-primary" type="button" data-fu-invite="${n.id}" ${fuBusy ? "disabled" : ""}>${icon("send")}Invite ${n.suggestion.name}</button>` : ""}
        ${!n.suggestion && n.message.includes("widen") ? html`<button class="btn btn-primary" type="button" data-fu-widen="${n.id}" ${fuBusy ? "disabled" : ""}>${icon("widen")}Widen search</button>` : ""}
        <button class="btn" type="button" data-fu-dismiss="${n.id}" ${fuBusy ? "disabled" : ""}>Dismiss</button></div>
      <p class="help">Nothing is sent until you click. The suggestion is re-checked (not invited yet, verdict, current load) when you do.</p>
    </div></div>`;
    const noticeDone = (n) => html`<li class="body-sm">${icon(n.status === "invited" ? "check" : n.status === "widened" ? "widen" : "x")}
      ${n.message.split(".")[0]}. ${n.status === "invited" ? html`Invited the next reviewer (<span class="mono">${n.new_invitation_id}</span>).`
        : n.status === "widened" ? html`Search widened: <a href="#/runs/${enc(n.new_run_id)}">new run ${n.new_run_id}</a>.` : "Dismissed."}</li>`;
    return html`<section class="card stack-sm" aria-labelledby="h-fu">
      <div class="card-head" style="margin:0"><h2 id="h-fu" class="section-title">${icon("clock")}Follow-up</h2>
        <div class="row">${demo ? html`<button class="btn" type="button" data-fu-clock ${fuBusy ? "disabled" : ""} title="Demo mode only">${icon("hourglass")}Demo: +${window + 1} h</button>` : ""}
          <button class="btn btn-primary" type="button" data-fu-check ${fuBusy ? "disabled" : ""}>${icon(fuBusy === "check" ? "loader" : "refresh")}Check now</button></div></div>
      <p class="body-sm muted">An invitation still unanswered after ${window} hours is marked “No response”. On a decline or no response you
        get the next ranked available reviewer to invite. ${follow.checked_at ? `Last checked ${fmtTime(follow.checked_at)}.` : "Not checked yet."}
        The app also checks every ${v.policy?.invitations?.check_interval_minutes ?? 15} minutes.</p>
      ${follow.invitations.length ? html`<ul class="stack-xs plain">${follow.invitations.map(statusRow)}</ul>` : ""}
      ${open.map(noticeOpen)}
      ${done.length ? html`<ul class="plain">${done.map(noticeDone)}</ul>` : ""}
    </section>`;
  }

  async function followAction(kind, fn) {
    fuBusy = kind;
    draw(view);
    try {
      const res = await fn();
      return res;
    } catch (err) {
      toast(err.message || String(err));
      return null;
    } finally {
      fuBusy = "";
      await load(false);
    }
  }

  function replyBlock(r, idx, name) {
    if (!r) return "";
    const key = replyKey(r);
    const rec = r.reconciliation;
    const open = key === "needs_attention" || key === "data_gap";
    return html`<div class="stack-xs" data-reply="${r.reviewer_id}">
      <div class="row">${chip(REPLY, key)}
        ${r.received_at ? html`<span class="body-sm muted">Reply ${r.reply_source === "simulated" ? "from the mock inbox (simulated)" : "recorded"} ${fmtTime(r.received_at)}</span>` : ""}
        <a class="btn-text navy" href="#/runs/${enc(rid)}/candidates/${enc(r.reviewer_id)}">${icon("eye")}Dossier</a></div>
      ${rec ? html`<details ${open ? "open" : ""}><summary class="body-sm">Declaration vs evidence for ${name}</summary>
        ${reconciliationHtml(rec, { maxEvidence: 2, showStatus: false })}</details>` : ""}
      ${key === "portal_accepted" ? html`<span class="body-sm">Answered in the reviewer portal. Their competing-interest declaration is compared with the evidence under <a class="btn-text navy" href="#/declarations">Declarations</a>.</span>` : ""}
      ${key === "not_reconciled" ? html`<span class="body-sm">Reply received. Use <strong>Check replies</strong> to compare the declaration with our data.</span>` : ""}
      ${r.reply === "awaiting" ? html`<button class="btn" style="align-self:flex-start" type="button" data-reply-open="${r.invitation_id}">${icon("mail")}Record reply</button>
        ${replyForm(r, idx)}` : ""}
    </div>`;
  }

  function draw(v) {
    const name = (id) => v.reports[id]?.candidate_name || v.candidates[id]?.name || id;
    const created = v.invitations.filter((i) => i.status === "created");
    const dup = v.invitations.filter((i) => i.status === "already_sent");
    const appr = v.approval;
    const busy = v.status === "pending" || v.status === "running";
    const byRev = Object.fromEntries((replies?.reviewers || []).map((r) => [r.reviewer_id, r]));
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
        ${followupCard(v)}
        ${repliesCard()}
        <section class="card stack-sm" aria-labelledby="h-inv">
          <h2 id="h-inv" class="section-title">${icon("mail")}Reviewers</h2>
          ${v.invitations.length ? html`<ul class="recipients">${v.invitations.map((i, idx) => html`<li>
            ${avatar(name(i.reviewer_id), "sm")}
            <div class="stack-xs grow" style="min-width:0"><div class="row"><strong>${name(i.reviewer_id)}</strong>
              ${v.reports[i.reviewer_id] ? verdictBadge(v.reports[i.reviewer_id].verdict) : ""}
              ${i.status === "created" ? html`<span class="chip v-CLEAR">${icon("check")}Invitation created</span>`
                : html`<span class="chip v-OVERLOADED">${icon("mail")}Already sent</span>`}</div>
              ${i.status === "already_sent" ? html`<span class="body-sm">This reviewer was already invited for ${i.manuscript_id} (possibly by an earlier run), so no duplicate email was sent.</span>`
                : html`<span class="body-sm muted">Written to the mock outbox (no real email is sent).</span>`}
              ${appr.justifications?.[i.reviewer_id] ? html`<span class="body-sm">Override: “${appr.justifications[i.reviewer_id]}”</span>` : ""}
              <span class="mono body-sm muted">${i.invitation_id}</span>
              ${replyBlock(byRev[i.reviewer_id], idx, name(i.reviewer_id))}</div></li>`)}</ul>`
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

  // ------------------------------------------------------------- actions --
  const authors = () => (ms?.authors || []).map((a) => a.name);

  function syncForm(form) {
    const accepted = form.querySelector("[data-acc]:checked")?.value === "yes";
    const none = form.querySelector("[data-none]").checked;
    form.querySelector("[data-decl-wrap]").hidden = !accepted;
    form.querySelector("[data-items]").hidden = none;
    form.querySelector("[data-add-item]").hidden = none;
  }

  function formError(form, msg) {
    const el = form.querySelector("[data-form-err]");
    el.hidden = !msg;
    mount(el, msg ? html`${icon("triangle")}<span class="wrap-any">${msg}</span>` : "");
  }

  function readForm(form) {
    if (form.querySelector("[data-acc]:checked")?.value !== "yes") return { accepted: false };
    if (form.querySelector("[data-none]").checked) return { accepted: true, declaration: { none_declared: true } };
    const items = [];
    for (const row of form.querySelectorAll("[data-item]")) {
      const f = (k) => row.querySelector(`[data-f="${k}"]`);
      const yearRaw = f("year").value.trim();
      const year = yearRaw ? Number(yearRaw) : null;
      f("year").removeAttribute("aria-invalid");
      if (yearRaw && !(Number.isInteger(year) && year >= 1900 && year <= 2100)) {
        f("year").setAttribute("aria-invalid", "true");
        f("year").focus();
        throw new Error("Year must be a four-digit year between 1900 and 2100, or left empty.");
      }
      items.push({ type: f("type").value, author_name: f("author_name").value || null, year,
                   note: f("note").value.trim() });
    }
    if (!items.length) throw new Error("Add at least one declared relationship, or tick “Nothing to declare”.");
    return { accepted: true, declaration: { items } };
  }

  async function onSubmit(e) {
    const form = e.target.closest("[data-reply-form]");
    if (!form) return;
    e.preventDefault();
    let body;
    try { body = readForm(form); } catch (err) { formError(form, err.message); return; }
    formError(form, "");
    const btn = form.querySelector("[type=submit]");
    btn.disabled = true;
    try {
      await api.recordReply(rid, { invitation_id: form.dataset.replyForm, editor: store.get("rg.editor", "") || "editor", ...body });
      toast("Reply saved");
      announce(body.accepted ? "Reply saved. Use Check replies to compare the declaration with our data." : "Decline saved.");
      await load(false);
    } catch (err) {
      formError(form, Array.isArray(err.details) ? err.details.map((d) => d.msg).join("; ") : err.message);
      btn.disabled = false;
    }
  }

  async function onClick(e) {
    const t = e.target;
    const editor = store.get("rg.editor", "") || "editor";
    const fu = t.closest("[data-fu-check],[data-fu-invite],[data-fu-widen],[data-fu-dismiss],[data-fu-clock],[data-fu-sim]");
    if (fu) {
      if ("fuCheck" in fu.dataset) {
        const r = await followAction("check", () => api.followupCheck(rid));
        if (r) announce(`${plural(r.notices.filter((n) => n.status === "open").length, "open notice")}`);
      } else if (fu.dataset.fuInvite) {
        const r = await followAction("invite", () => api.noticeInvite(fu.dataset.fuInvite, editor));
        if (r) toast(r.status === "already_invited" ? "Already invited: nothing sent twice" : `Invitation sent to ${r.name}`);
      } else if (fu.dataset.fuWiden) {
        const r = await followAction("widen", () => api.noticeWiden(fu.dataset.fuWiden, editor));
        if (r) location.hash = `#/runs/${enc(r.run_id)}`;
      } else if (fu.dataset.fuDismiss) {
        await followAction("dismiss", () => api.noticeDismiss(fu.dataset.fuDismiss, editor));
      } else if ("fuClock" in fu.dataset) {
        const hours = (view.policy?.invitations?.response_window_hours ?? 48) + 1;
        await followAction("clock", () => api.devClock(hours));
        toast(`Demo clock moved ${hours} hours forward. Use Check now.`);
      } else if (fu.dataset.fuSim) {
        await followAction("sim", () => api.devResponse(fu.dataset.fuSim, fu.dataset.fuResp));
      }
      return;
    }
    const open = t.closest("[data-reply-open]");
    if (open) {
      const form = main.querySelector(`[data-reply-form="${CSS.escape(open.dataset.replyOpen)}"]`);
      form.hidden = false;
      open.hidden = true;
      if (!form.querySelector("[data-item]")) form.querySelector("[data-items]").insertAdjacentHTML("beforeend", itemRow(authors()).s);
      syncForm(form);
      form.querySelector("[data-acc]").focus();
      return;
    }
    const cancel = t.closest("[data-reply-cancel]");
    if (cancel) {
      const form = cancel.closest("[data-reply-form]");
      form.hidden = true;
      const btn = main.querySelector(`[data-reply-open="${CSS.escape(form.dataset.replyForm)}"]`);
      btn.hidden = false;
      btn.focus();
      return;
    }
    const add = t.closest("[data-add-item]");
    if (add) {
      const box = add.closest("[data-reply-form]").querySelector("[data-items]");
      box.insertAdjacentHTML("beforeend", itemRow(authors()).s);
      box.lastElementChild.querySelector("select").focus();
      return;
    }
    const rm = t.closest("[data-remove-item]");
    if (rm) {
      const form = rm.closest("[data-reply-form]");
      rm.closest("[data-item]").remove();
      form.querySelector("[data-add-item]").focus();
      return;
    }
    const rec = t.closest("[data-reconcile]");
    if (rec) {
      rec.disabled = true;
      mount(rec, html`${icon("loader", "spin")}Checking…`);
      announce("Checking replies against current data");
      try {
        replies = await api.reconcile(rid, store.get("rg.editor", ""));
        draw(view);
        const s = replies.summary;
        announce(`Replies checked: ${s.consistent} consistent, ${s.needs_attention} need attention, ${s.data_gap} with a data gap, ${s.awaiting} awaiting.`);
        main.querySelector("[data-reconcile]")?.focus();
      } catch (err) {
        rec.disabled = false;
        mount(rec, html`${icon("refresh")}Check replies`);
        toast(`Check failed: ${err.message}`);
      }
    }
  }

  function onChange(e) {
    const form = e.target.closest("[data-reply-form]");
    if (form && (e.target.matches("[data-acc]") || e.target.matches("[data-none]"))) syncForm(form);
  }

  main.addEventListener("click", onClick);
  main.addEventListener("submit", onSubmit);
  main.addEventListener("change", onChange);
  ctx.onCleanup(() => {
    main.removeEventListener("click", onClick);
    main.removeEventListener("submit", onSubmit);
    main.removeEventListener("change", onChange);
  });

  await load(true);
}
