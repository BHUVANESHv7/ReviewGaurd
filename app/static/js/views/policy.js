// #/policy: edit every Policy field (PUT /api/policy, validated server-side, audited).
import { api, locKey } from "../api.js";
import { announce, errorState, html, icon, loading, mount, store, toast } from "../util.js";

// [field, label, type, help, extra]
const SECTIONS = [
  ["Journal", [
    ["journal", "Journal name", "text", "Shown in the sidebar and audit records."],
  ]],
  ["Conflict rules", [
    ["coauthor_window_years", "R1 · Co-authorship window (years)", "number",
      "A paper co-authored with any manuscript author within this many years before submission is a CONFLICT. Journals commonly use 3 or 5.", { min: 1, max: 10 }],
    ["institution_window_years", "R3 · Shared-institution window (years)", "number",
      "Having been at the same institution as an author within this many years (but not both currently) is a FLAG. 0 turns R3 off. Being at the same institution now is always a CONFLICT (R2).", { min: 0, max: 10 }],
    ["second_degree_enabled", "R4 · Check shared co-authors", "bool",
      "FLAG a candidate who shares several recent co-authors with a manuscript author (an indirect tie)."],
    ["second_degree_min_shared", "R4 · Minimum shared co-authors", "number",
      "How many recent co-authors (inside the R1 window) must be shared before R4 flags.", { min: 1, max: 10 }],
    ["identify_authors_by_name_form", "Identify authors by another form of their name", "bool",
      "If no exact lookup finds a manuscript author, use a record with another form of the name (“M. Okafor” for “Maya Okafor”) when it is the only one and is confirmed by co-authorship or email domain. Off by default: fewer UNVERIFIED verdicts, but that caution also hides some misses caused by split author records."],
    ["linked_record_verdict", "Hits through a linked record", "select",
      "Record linkage finds author records that are probably the same person (a profile split in two). A conflict found only through such a ‘same person’ link is shown as UNVERIFIED (“likely conflict via linked record …”) or, if you trust the links, as CONFLICT. Links that are only ‘possible’ never give more than UNVERIFIED.",
      { options: [["UNVERIFIED", "UNVERIFIED: likely conflict, check it"], ["CONFLICT", "CONFLICT: treat the link as certain"]] }],
    ["free_mail_domains", "R7 · Free-mail domains", "list",
      "Author-suggested reviewers given with one of these domains are FLAGged, because a free-mail address cannot prove identity. One domain per line."],
    ["max_active_reviews", "R8 · Review limit", "number",
      "Reviewers with this many active reviews are shown as overloaded and not ranked. This is a badge, not a verdict.", { min: 1, max: 20 }],
  ]],
  ["Manuscript confidentiality (LLM)", [
    ["llm_privacy.data_sharing", "Data sent to the LLM", "select",
      "Manuscripts under review are confidential. None: no external LLM call at all (offline fallback). Abstract only: title, abstract and keywords. Full text: everything the agent uses. Every call is audited without its content.",
      { options: [["none", "None (offline)"], ["abstract_only", "Title, abstract and keywords"], ["full_text", "Full text"]] }],
    ["llm_privacy.redact_identities", "Redact identities", "bool",
      "Remove manuscript author names, emails and affiliations, and candidate reviewer names, from anything sent."],
  ]],
  ["Invitation follow-up", [
    ["invitations.response_window_hours", "Reply window (hours)", "number", "An invitation still unanswered after this many hours is marked No response.", { min: 1, max: 720 }],
    ["invitations.check_interval_minutes", "Check every (minutes)", "number", "How often the app looks for declines and unanswered invitations (the editor can also press Check now).", { min: 1, max: 1440 }],
    ["invitations.suggest_next_on_decline", "Suggest the next reviewer", "bool", "On a decline or no response, name the next ranked available reviewer. Nothing is sent until the editor clicks Invite."],
  ]],
  ["Possible competitor", [
    ["competitor_check.enabled", "Check for possible competitors", "bool",
      "Badge reviewers whose recent papers closely overlap the manuscript: they may be working on the same question. A badge for the editor, not an accusation."],
    ["competitor_check.window_years", "Recent = last N years", "number", "Only papers from this many years before submission count.", { min: 1, max: 10 }],
    ["competitor_check.min_similarity", "Minimum similarity", "number", "Similarity of a paper to the manuscript (0-1, the same TF-IDF score the expertise search uses).", { min: 0, max: 1, step: 0.01 }],
    ["competitor_check.min_papers", "Minimum papers", "number", "How many such recent papers give the badge.", { min: 1, max: 10 }],
    ["competitor_check.as_verdict", "Also raise a FLAG (rule R9)", "bool",
      "Off: a badge only, and the reviewer is still ranked. On: the badge is also rule R9, a FLAG the editor can override with a written reason."],
  ]],
  ["Expertise coverage", [
    ["panel_size", "Panel size", "number", "How many reviewers the complementary panel should have (the journal's required reviewer count).", { min: 1, max: 10 }],
    ["expertise_high", "High expertise from score", "number", "Component scores (0-100, where 100 = as strong as the field's top 1% of authors) at or above this are High.", { min: 1, max: 100 }],
    ["expertise_medium", "Medium expertise from score", "number", "Scores at or above this are Medium; a component counts as covered only from Medium. Below it: Low.", { min: 1, max: 100 }],
  ]],
  ["Search and ranking", [
    ["candidate_pool", "Candidate pool", "number", "How many experts the first search returns.", { min: 5, max: 200 }],
    ["min_clear_candidates", "Minimum usable CLEAR candidates", "number",
      "If fewer CLEAR, non-overloaded candidates are found, the search widens.", { min: 1, max: 20 }],
    ["widen_step", "Widen step", "number", "Extra candidates added per widening round.", { min: 5, max: 100 }],
    ["max_widen_rounds", "Maximum widening rounds", "number", "Loop guard: the search never widens more than this.", { min: 0, max: 5 }],
    ["shortlist_size", "Shortlist size", "number", "How many ranked reviewers are recommended.", { min: 1, max: 20 }],
    ["weight_expertise", "Weight: expertise", "number", "Score = expertise weight × expertise + availability weight × availability.", { min: 0, max: 1, step: 0.05 }],
    ["weight_availability", "Weight: availability", "number", "Availability = 1 − active reviews ÷ review limit.", { min: 0, max: 1, step: 0.05 }],
    ["vetting_concurrency", "Parallel conflict checks", "number", "How many candidates the Conflict Checker vets at the same time.", { min: 1, max: 50 }],
  ]],
];

function field([name, label, type, help, extra = {}], value) {
  const id = `p-${name}`;
  if (type === "bool") {
    return html`<div class="field"><label class="switch"><input type="checkbox" id="${id}" name="${name}" ${value ? "checked" : ""} aria-describedby="${id}-h">
      <span class="strong">${label}</span></label><span class="help" id="${id}-h">${help}</span></div>`;
  }
  if (type === "select") {
    return html`<div class="field"><label for="${id}">${label}</label>
      <select class="select" id="${id}" name="${name}" aria-describedby="${id}-h">${extra.options.map(([v, t]) => html`<option value="${v}" ${v === value ? "selected" : ""}>${t}</option>`)}</select>
      <span class="help" id="${id}-h">${help}</span></div>`;
  }
  if (type === "list") {
    return html`<div class="field full"><label for="${id}">${label}</label>
      <textarea class="textarea mono" id="${id}" name="${name}" rows="4" aria-describedby="${id}-h">${(value || []).join("\n")}</textarea>
      <span class="help" id="${id}-h">${help}</span></div>`;
  }
  return html`<div class="field ${type === "text" ? "full" : ""}"><label for="${id}">${label}</label>
    <input class="input ${type === "number" ? "mono" : ""}" id="${id}" name="${name}" type="${type}" value="${value}" aria-describedby="${id}-h"
      ${extra.min != null ? html`min="${extra.min}"` : ""} ${extra.max != null ? html`max="${extra.max}"` : ""} ${extra.step ? html`step="${extra.step}"` : ""}>
    <span class="help" id="${id}-h">${help}</span></div>`;
}

const getPath = (obj, path) => path.split(".").reduce((o, k) => (o == null ? undefined : o[k]), obj);
function setPath(obj, path, value) {
  const keys = path.split(".");
  let o = obj;
  for (const k of keys.slice(0, -1)) o = o[k] = o[k] && typeof o[k] === "object" ? o[k] : {};
  o[keys[keys.length - 1]] = value;
}

export async function render(ctx) {
  const { main } = ctx;
  mount(main, loading("Loading policy"));
  let policy;
  try { policy = await api.policy(); } catch (e) {
    mount(main, html`<h1 class="t-xl">Policy</h1>${errorState(e)}`);
    return;
  }

  function draw(p, result = null) {
    mount(main, html`
    <header class="page-head">
      <div class="eyebrow"><span class="label">Journal configuration</span></div>
      <h1 class="t-xl">Conflict policy</h1>
      <p class="muted body-lg">Saved to config/policy.yaml and used by every new run. Individual runs can still override the co-authorship window.
        Every change is written to the <a href="#/audit">audit log</a>.</p>
    </header>
    <form class="stack" id="policy-form" novalidate>
      <div id="policy-msg">${result}</div>
      ${SECTIONS.map(([title, fields]) => html`<section class="card pad-lg stack" aria-label="${title}">
        <h2 class="section-title">${title}</h2>
        <div class="form-grid">${fields.map((f) => field(f, getPath(p, f[0])))}</div>
      </section>`)}
      <section class="card pad-lg stack-sm">
        <div class="field"><label for="p-editor">Your name (for the audit log)</label>
          <input class="input" id="p-editor" value="${store.get("rg.editor", "")}" maxlength="80" autocomplete="name"></div>
      </section>
      <div class="row-between">
        <button class="btn" type="reset">Discard changes</button>
        <button class="btn btn-primary btn-lg" type="submit">${icon("check")}Save policy</button>
      </div>
    </form>`);
  }

  function read(form) {
    // Start from the saved policy so settings without a field on this page are kept, not reset to defaults.
    const out = JSON.parse(JSON.stringify(policy));
    for (const [, fields] of SECTIONS) {
      for (const [name, , type] of fields) {
        const el = form.elements[name];
        let v;
        if (type === "bool") v = el.checked;
        else if (type === "list") v = el.value.split(/[\s,]+/).map((x) => x.trim().toLowerCase()).filter(Boolean);
        else if (type === "number") v = el.value === "" ? null : Number(el.value);
        else v = el.value.trim();
        setPath(out, name, v);
      }
    }
    return out;
  }

  draw(policy);

  async function onSubmit(e) {
    e.preventDefault();
    const form = e.target;
    main.querySelectorAll(".field-error").forEach((x) => x.remove());
    main.querySelectorAll("[aria-invalid]").forEach((x) => x.removeAttribute("aria-invalid"));
    const body = read(form);
    const editor = main.querySelector("#p-editor").value.trim();
    if (editor) store.set("rg.editor", editor);
    const btn = form.querySelector("[type=submit]");
    btn.disabled = true;
    try {
      const res = await api.savePolicy(body, editor || "editor");
      policy = res.policy;
      const n = Object.keys(res.changes).length;
      draw(policy, html`<div class="banner ok" role="status">${icon("checkCircle")}<div><span class="banner-title">Policy saved</span>
        <p>${n ? `${n} field(s) changed: ${Object.entries(res.changes).map(([k, c]) => `${k} ${JSON.stringify(c.from)} → ${JSON.stringify(c.to)}`).join("; ")}` : "No values changed."}</p></div></div>`);
      announce("Policy saved");
      toast("Policy saved");
      const jn = document.getElementById("journal-name");
      if (jn) jn.textContent = policy.journal;
    } catch (err) {
      btn.disabled = false;
      let first = null;
      for (const d of err.details || []) {
        const el = form.elements[locKey(d.loc).split(".")[0]];
        if (el) {
          el.setAttribute("aria-invalid", "true");
          el.closest(".field").insertAdjacentHTML("beforeend", html`<span class="field-error">${icon("triangle")}${d.msg}</span>`.s);
          first = first || el;
        }
      }
      mount(main.querySelector("#policy-msg"), html`<div class="banner danger" role="alert">${icon("triangle")}<div>
        <span class="banner-title">Not saved</span><p>${err.status === 422 ? "Fix the highlighted fields." : err.message}</p></div></div>`);
      (first || main.querySelector("#policy-msg")).focus?.();
      if (!first) main.querySelector("#policy-msg").scrollIntoView({ block: "center" });
    }
  }
  function onReset(e) { e.preventDefault(); draw(policy); announce("Changes discarded"); }
  main.addEventListener("submit", onSubmit);
  main.addEventListener("reset", onReset);
  ctx.onCleanup(() => { main.removeEventListener("submit", onSubmit); main.removeEventListener("reset", onReset); });

}
