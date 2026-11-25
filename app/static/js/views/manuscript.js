// #/manuscripts/{id}: abstract, authors, suggested reviewers, per-run policy controls, previous runs.
import { api } from "../api.js";
import {
  ago, avatar, emptyState, enc, errorState, fmtTime, html, icon, loading, mount, statusPill,
  verdictBadge,
} from "../util.js";

export async function render(ctx) {
  const { main, params } = ctx;
  mount(main, loading("Loading manuscript"));
  let ms, policy, runs;
  try {
    [ms, policy, runs] = await Promise.all([api.manuscript(params.id), api.policy(), api.runs(params.id)]);
  } catch (e) {
    mount(main, html`<header class="page-head"><a class="back-link" href="#/queue">${icon("arrowLeft")}Back to queue</a>
      <h1 class="t-lg">Manuscript ${params.id}</h1></header>${e.status === 404
        ? emptyState("Manuscript not found", `There is no manuscript with ID ${params.id}.`, html`<a class="btn" href="#/queue">Back to queue</a>`)
        : errorState(e)}`);
    return;
  }

  const active = runs.find((r) => r.status === "pending" || r.status === "running");

  mount(main, html`
  <header class="page-head">
    <a class="back-link" href="#/queue">${icon("arrowLeft")}Back to queue</a>
    <div class="eyebrow"><span class="chip chip-id">${ms.id}</span><span class="label-sm">Submitted ${ms.submitted_year}</span>
      ${statusPill(runs[0]?.status)}</div>
    <h1 class="t-xl">${ms.title}</h1>
  </header>
  <div class="grid-12">
    <div class="col-7 stack">
      <section class="card pad-lg stack-sm" aria-labelledby="h-abs">
        <h2 id="h-abs" class="section-title">${icon("file")}Abstract</h2>
        <p class="body-lg">${ms.abstract}</p>
        ${ms.keywords?.length ? html`<div class="chips" aria-label="Keywords">${ms.keywords.map((k) => html`<span class="chip">${k}</span>`)}</div>` : ""}
      </section>
      <section class="card pad-lg stack-sm" aria-labelledby="h-au">
        <h2 id="h-au" class="section-title">${icon("users")}Authors (${ms.authors.length})</h2>
        <ul class="stack-sm" style="list-style:none">
          ${ms.authors.map((a) => html`<li class="row row-top">${avatar(a.name, "sm")}<div class="stack-xs grow">
            <strong>${a.name}</strong>
            <div class="chips">${a.email ? html`<span class="chip">${icon("mail")}${a.email}</span>` : html`<span class="chip v-UNVERIFIED">No email</span>`}
              ${a.orcid ? html`<span class="chip">${icon("id")}ORCID ${a.orcid}</span>` : html`<span class="chip v-UNVERIFIED">No ORCID</span>`}</div>
          </div></li>`)}
        </ul>
      </section>
      <section class="card pad-lg stack-sm" aria-labelledby="h-consent">
        <h2 id="h-consent" class="section-title">${icon("lock")}Author consent for AI use</h2>
        <p><span class="chip ${ms.ai_consent === "granted" ? "v-CLEAR" : ms.ai_consent === "refused" ? "v-CONFLICT" : "v-UNVERIFIED"}">${{ granted: "Given", refused: "Refused", not_asked: "Not asked" }[ms.ai_consent]}</span>
          ${ms.ai_consent === "granted" ? "Title and abstract (author names removed) may be sent to an external AI service, within the journal's data-sharing policy."
            : "Nothing is sent to an external AI service: ReviewGuard works offline for this manuscript."}</p>
        <div class="row">${ms.ai_consent !== "granted" ? html`<button class="btn" type="button" data-consent="granted">Record consent given</button>` : ""}
          ${ms.ai_consent === "granted" ? html`<button class="btn" type="button" data-consent="refused" data-note="withdrawn by the author">Record withdrawal</button>`
            : ms.ai_consent === "not_asked" ? html`<button class="btn" type="button" data-consent="refused" data-note="refused by the author">Record refusal</button>` : ""}</div>
        ${ms.ai_consent_history?.length ? html`<details><summary class="body-sm">History</summary><ul class="plain">${ms.ai_consent_history.map((h) => html`<li class="body-sm">${h.value} · ${h.recorded_by}${h.note ? ` · ${h.note}` : ""}</li>`)}</ul></details>` : ""}
        <p class="help">A change applies to future AI calls only; earlier records stay in the audit log.</p>
      </section>
      <section class="card pad-lg stack-sm" aria-labelledby="h-sr">
        <h2 id="h-sr" class="section-title">${icon("user")}Author-suggested reviewers (${ms.suggested_reviewers.length})</h2>
        ${ms.suggested_reviewers.length ? html`<ul class="stack-sm" style="list-style:none">
          ${ms.suggested_reviewers.map((s) => html`<li class="row">${avatar(s.name, "sm")}<strong>${s.name}</strong>
            <span class="chip">${icon("mail")}${s.email}</span></li>`)}</ul>
          <p class="help">Each suggestion is vetted like any other candidate; R7 checks the email domain against the reviewer's profile.</p>`
          : html`<p class="muted">The authors did not suggest reviewers.</p>`}
      </section>
    </div>

    <div class="col-5 stack sticky-col">
      <form class="card pad-lg stack accent-top" id="start-form" aria-labelledby="h-start">
        <div class="stack-xs"><h2 id="h-start" class="t-md">Start screening</h2>
          <p class="help">Journal policy: ${policy.journal}. Changes here apply to this run only.</p></div>
        <fieldset class="field">
          <legend class="field-label">Co-authorship window (R1)</legend>
          <div class="segmented" role="radiogroup">
            ${[3, 5].map((y) => html`<label><input type="radio" name="window" value="${y}" ${y === policy.coauthor_window_years ? "checked" : ""}><span>${y}-year</span></label>`)}
            <label><input type="radio" name="window" value="custom" ${![3, 5].includes(policy.coauthor_window_years) ? "checked" : ""}><span>Other</span></label>
          </div>
          <div class="row" id="custom-wrap" ${[3, 5].includes(policy.coauthor_window_years) ? "hidden" : ""}>
            <label class="sr-only" for="custom-years">Custom window in years</label>
            <input class="input mono" style="width:90px" id="custom-years" type="number" min="1" max="10" value="${policy.coauthor_window_years}"> <span class="muted">years</span>
          </div>
          <span class="help">A paper co-authored with a manuscript author inside this window is a CONFLICT.</span>
        </fieldset>
        <label class="switch"><input type="checkbox" name="same_inst" checked>
          <span>Use the same window for shared institutions (R3)</span></label>
        <label class="switch"><input type="checkbox" name="second_degree" ${policy.second_degree_enabled ? "checked" : ""}>
          <span>Flag shared recent co-authors (R4, ≥ ${policy.second_degree_min_shared})</span></label>
        <div class="form-grid">
          <div class="field"><label for="f-short">Shortlist size</label>
            <input class="input mono" id="f-short" name="shortlist_size" type="number" min="1" max="20" value="${policy.shortlist_size}"></div>
          <div class="field"><label for="f-minclear">Min. usable CLEAR</label>
            <input class="input mono" id="f-minclear" name="min_clear_candidates" type="number" min="1" max="20" value="${policy.min_clear_candidates}"></div>
        </div>
        <p class="help">If fewer than the minimum usable CLEAR candidates are found, the search widens (at most ${policy.max_widen_rounds} rounds).</p>
        <div id="start-error"></div>
        ${active ? html`<div class="banner info">${icon("info")}<div>A run is already in progress for this manuscript.
          <a href="#/runs/${enc(active.id)}">Watch it live</a>.</div></div>` : ""}
        <button class="btn btn-primary btn-lg btn-block" type="submit">${icon("play")}Start screening run</button>
      </form>

      <section class="card pad-lg stack-sm" aria-labelledby="h-runs">
        <h2 id="h-runs" class="section-title">${icon("clock")}Previous runs</h2>
        ${runs.length ? html`<ul class="stack-sm" style="list-style:none">${runs.map((r) => html`
          <li class="inset stack-xs">
            <div class="row-between"><a class="mono strong" href="#/runs/${enc(r.id)}${r.status === "awaiting_approval" ? "/review" : ""}">${r.id}</a>${statusPill(r.status)}</div>
            <div class="row body-sm muted"><span>${fmtTime(r.created_at)}</span><span>·</span><span>${r.coauthor_window_years}-year window</span><span>·</span><span>updated ${ago(r.updated_at)}</span></div>
            <div class="counts">${["CLEAR", "FLAG", "UNVERIFIED", "CONFLICT"].filter((k) => r.verdict_counts[k]).map((k) => verdictBadge(k, String(r.verdict_counts[k])))}</div>
            <div class="row"><a class="btn-text navy" href="#/runs/${enc(r.id)}">Pipeline</a>
              ${r.status !== "pending" && r.status !== "running" ? html`<a class="btn-text navy" href="#/runs/${enc(r.id)}/report">Report</a>` : ""}</div>
          </li>`)}</ul>` : html`<p class="muted">No runs yet for this manuscript.</p>`}
      </section>
    </div>
  </div>`);

  main.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-consent]");
    if (!b) return;
    b.disabled = true;
    try { await api.setConsent(ms.id, b.dataset.consent, b.dataset.note || ""); ctx.rerender(); }
    catch (err) { b.disabled = false; alert(err.message); } // eslint-disable-line no-alert
  });
  const form = main.querySelector("#start-form");
  form.addEventListener("change", () => {
    main.querySelector("#custom-wrap").hidden = form.window.value !== "custom";
  });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const years = form.window.value === "custom" ? Number(main.querySelector("#custom-years").value) : Number(form.window.value);
    const want = {
      coauthor_window_years: years,
      second_degree_enabled: form.second_degree.checked,
      shortlist_size: Number(form.shortlist_size.value),
      min_clear_candidates: Number(form.min_clear_candidates.value),
    };
    if (form.same_inst.checked) want.institution_window_years = years;
    const overrides = Object.fromEntries(Object.entries(want).filter(([k, v]) => policy[k] !== v));
    const btn = form.querySelector("[type=submit]");
    btn.disabled = true;
    try {
      const res = await api.startRun(ms.id, overrides);
      ctx.navigate(`#/runs/${enc(res.run_id)}`);
    } catch (err) {
      btn.disabled = false;
      mount(main.querySelector("#start-error"), html`<div class="banner danger" role="alert">${icon("triangle")}
        <div><span class="banner-title">Could not start the run</span><p class="wrap-any">${err.message}</p></div></div>`);
    }
  });
}
