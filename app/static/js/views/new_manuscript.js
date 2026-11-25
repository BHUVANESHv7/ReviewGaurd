// #/manuscripts/new: create a manuscript (POST /api/manuscripts) with inline 422 validation.
import { api, locKey } from "../api.js";
import { announce, enc, html, icon, mount } from "../util.js";

const YEAR = new Date().getFullYear();

function authorRow(i, a = {}) {
  return html`
  <div class="repeat-row" data-row="authors" data-i="${i}">
    <div class="field"><label for="a-name-${i}">Name ${i === 0 ? "(corresponding)" : ""}</label>
      <input class="input" id="a-name-${i}" name="authors.${i}.name" value="${a.name || ""}" required minlength="2" autocomplete="off"></div>
    <div class="field"><label for="a-email-${i}">Email</label>
      <input class="input" id="a-email-${i}" name="authors.${i}.email" type="email" value="${a.email || ""}" autocomplete="off"></div>
    <div class="field"><label for="a-orcid-${i}">ORCID</label>
      <input class="input mono" id="a-orcid-${i}" name="authors.${i}.orcid" value="${a.orcid || ""}" placeholder="0000-0000-0000-0000" autocomplete="off"></div>
    <button class="btn btn-ghost rm" type="button" data-remove="authors" data-i="${i}" aria-label="Remove author ${i + 1}">${icon("trash")}</button>
  </div>`;
}

function reviewerRow(i, s = {}) {
  return html`
  <div class="repeat-row two" data-row="suggested_reviewers" data-i="${i}">
    <div class="field"><label for="s-name-${i}">Name</label>
      <input class="input" id="s-name-${i}" name="suggested_reviewers.${i}.name" value="${s.name || ""}" autocomplete="off"></div>
    <div class="field"><label for="s-email-${i}">Email</label>
      <input class="input" id="s-email-${i}" name="suggested_reviewers.${i}.email" type="email" value="${s.email || ""}" autocomplete="off"></div>
    <button class="btn btn-ghost rm" type="button" data-remove="suggested_reviewers" data-i="${i}" aria-label="Remove suggested reviewer ${i + 1}">${icon("trash")}</button>
  </div>`;
}

export async function render(ctx) {
  const { main } = ctx;
  const state = { authors: [{}], suggested_reviewers: [] };

  function readForm(form) {
    const fd = new FormData(form);
    const get = (k) => (fd.get(k) || "").toString().trim();
    const authors = state.authors.map((_, i) => ({ name: get(`authors.${i}.name`), email: get(`authors.${i}.email`) || null,
      orcid: get(`authors.${i}.orcid`) || null }));
    const sugg = state.suggested_reviewers.map((_, i) => ({ name: get(`suggested_reviewers.${i}.name`),
      email: get(`suggested_reviewers.${i}.email`) }));
    return {
      id: get("id") || null, title: get("title"), abstract: get("abstract"),
      keywords: get("keywords").split(",").map((k) => k.trim()).filter(Boolean),
      submitted_year: Number(get("submitted_year")) || YEAR,
      authors, suggested_reviewers: sugg,
      ai_consent: main.querySelector("#ai-consent")?.checked ? "granted" : "not_asked",
    };
  }

  function draw(values = null) {
    mount(main, html`
    <header class="page-head">
      <a class="back-link" href="#/queue">${icon("arrowLeft")}Back to queue</a>
      <h1 class="t-xl">New manuscript</h1>
      <p class="muted body-lg">Add the submission details. Conflict screening uses the author names, emails and ORCIDs exactly as entered.</p>
    </header>
    <form class="stack" novalidate id="ms-form">
      <div id="form-error"></div>
      <section class="card pad-lg stack" aria-labelledby="h-sub">
        <h2 id="h-sub" class="section-title">${icon("file")}Submission</h2>
        <div class="form-grid">
          <div class="field"><label for="f-id">Manuscript ID (optional)</label>
            <input class="input mono" id="f-id" name="id" value="${values?.id || ""}" placeholder="Generated if empty" autocomplete="off">
            <span class="help">Letters, digits, - and _ only.</span></div>
          <div class="field"><label for="f-year">Submitted year</label>
            <input class="input mono" id="f-year" name="submitted_year" type="number" min="1990" max="2100" value="${values?.submitted_year || YEAR}">
            <span class="help">Co-authorship and institution windows count back from this year.</span></div>
          <div class="field full"><label for="f-title">Title</label>
            <input class="input" id="f-title" name="title" required minlength="5" value="${values?.title || ""}"></div>
          <div class="field full"><label for="f-abstract">Abstract</label>
            <textarea class="textarea" id="f-abstract" name="abstract" rows="7" required minlength="50">${values?.abstract || ""}</textarea>
            <span class="help">At least 50 characters. Treated as data: instructions inside it cannot change conflict rules.</span></div>
          <div class="field full"><label for="f-kw">Keywords</label>
            <input class="input" id="f-kw" name="keywords" value="${(values?.keywords || []).join(", ")}" placeholder="graph neural networks, traffic forecasting">
            <span class="help">Comma-separated, up to 15.</span></div>
        </div>
      </section>
      <section class="card pad-lg stack" aria-labelledby="h-auth">
        <div class="row-between"><h2 id="h-auth" class="section-title">${icon("users")}Authors</h2>
          <button class="btn" type="button" data-add="authors">${icon("plus")}Add author</button></div>
        <p class="help">Email or ORCID makes identity matching reliable. A name we cannot match makes every candidate UNVERIFIED.</p>
        <div class="stack-sm" id="authors">${state.authors.map((a, i) => authorRow(i, a))}</div>
        <div data-err="authors"></div>
      </section>
      <section class="card pad-lg stack" aria-labelledby="h-sugg">
        <div class="row-between"><h2 id="h-sugg" class="section-title">${icon("user")}Author-suggested reviewers</h2>
          <button class="btn" type="button" data-add="suggested_reviewers">${icon("plus")}Add reviewer</button></div>
        <p class="help">Optional. Each is vetted like any other candidate; a free-mail or mismatched email domain is flagged (R7).</p>
        <div class="stack-sm" id="sugg">${state.suggested_reviewers.length ? state.suggested_reviewers.map((s, i) => reviewerRow(i, s))
          : html`<p class="muted">None added.</p>`}</div>
        <div data-err="suggested_reviewers"></div>
      </section>
      <section class="card pad-lg stack-sm" aria-labelledby="h-consent">
        <h2 id="h-consent" class="section-title">${icon("lock")}AI use</h2>
        <label class="check"><input type="checkbox" id="ai-consent" ${state.ai_consent ? "checked" : ""}>
          <span><strong>Author consent obtained</strong><br><span class="body-sm">I allow ReviewGuard to send this manuscript's title and abstract (with author names removed) to an external AI service to identify research topics. Without consent, ReviewGuard works offline.</span></span></label>
        <p class="help">Leave it unticked unless the author agreed. The journal's own data-sharing policy still applies.</p>
      </section>
      <div class="row-between">
        <a class="btn" href="#/queue">Cancel</a>
        <button class="btn btn-primary btn-lg" type="submit">${icon("check")}Create manuscript</button>
      </div>
    </form>`);
  }

  function snapshot() {
    const form = main.querySelector("#ms-form");
    const v = readForm(form);
    state.authors = v.authors;
    state.suggested_reviewers = v.suggested_reviewers;
    state.ai_consent = v.ai_consent === "granted";
    return v;
  }

  function showErrors(details, fallback) {
    main.querySelectorAll(".field-error").forEach((e) => e.remove());
    main.querySelectorAll("[aria-invalid]").forEach((e) => e.removeAttribute("aria-invalid"));
    const box = main.querySelector("#form-error");
    let first = null;
    const unplaced = [];
    for (const d of details || []) {
      const key = locKey(d.loc);
      const input = main.querySelector(`[name="${CSS.escape(key)}"]`);
      const err = html`<span class="field-error" id="err-${key.replace(/\W/g, "-")}">${icon("triangle")}${d.msg}</span>`;
      if (input) {
        input.setAttribute("aria-invalid", "true");
        input.setAttribute("aria-describedby", `err-${key.replace(/\W/g, "-")}`);
        input.closest(".field").insertAdjacentHTML("beforeend", err.s);
        first = first || input;
      } else {
        const slot = main.querySelector(`[data-err="${CSS.escape(String(d.loc?.[0] ?? ""))}"]`);
        if (slot) slot.insertAdjacentHTML("beforeend", err.s);
        else unplaced.push(`${key || "form"}: ${d.msg}`);
      }
    }
    const msgs = [fallback, ...unplaced].filter(Boolean);
    mount(box, msgs.length ? html`<div class="banner danger" role="alert">${icon("triangle")}<div class="stack-xs">
      <span class="banner-title">Could not create the manuscript</span>${msgs.map((m) => html`<p>${m}</p>`)}</div></div>` : "");
    (first || box).focus?.();
    if (!first) box.scrollIntoView({ block: "center" });
    announce(`${(details || []).length || 1} problem(s) to fix`);
  }

  draw();
  main.addEventListener("click", onClick);
  main.addEventListener("submit", onSubmit);
  ctx.onCleanup(() => { main.removeEventListener("click", onClick); main.removeEventListener("submit", onSubmit); });

  function onClick(e) {
    const add = e.target.closest("[data-add]");
    const rm = e.target.closest("[data-remove]");
    if (!add && !rm) return;
    const v = snapshot();
    if (add) state[add.dataset.add].push({});
    if (rm) state[rm.dataset.remove].splice(Number(rm.dataset.i), 1);
    if (!state.authors.length) state.authors.push({});
    draw(v);
    const list = add ? add.dataset.add : rm.dataset.remove;
    const rows = main.querySelectorAll(`[data-row="${list}"] input`);
    (add ? rows[rows.length - (list === "authors" ? 3 : 2)] : main.querySelector(`[data-add="${list}"]`))?.focus();
  }

  // Same limits as CreateManuscript in app/schemas.py; the server re-validates (422) regardless.
  function validate(b) {
    const errs = [];
    const add = (loc, msg) => errs.push({ loc, msg });
    const email = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
    if (b.id && !/^[A-Za-z0-9_-]{1,40}$/.test(b.id)) add(["id"], "Use 1-40 letters, digits, - or _");
    if (b.title.length < 5) add(["title"], "Title needs at least 5 characters");
    if (b.abstract.length < 50) add(["abstract"], `Abstract needs at least 50 characters (${b.abstract.length} so far)`);
    if (b.submitted_year < 1990 || b.submitted_year > 2100) add(["submitted_year"], "Year must be between 1990 and 2100");
    if (b.keywords.length > 15) add(["keywords"], "At most 15 keywords");
    b.authors.forEach((a, i) => {
      if (a.name.length < 2) add(["authors", i, "name"], "Author name needs at least 2 characters");
      if (a.email && !email.test(a.email)) add(["authors", i, "email"], "Not a valid email address");
    });
    b.suggested_reviewers.forEach((r, i) => {
      if (r.name.length < 2) add(["suggested_reviewers", i, "name"], "Name needs at least 2 characters");
      if (!email.test(r.email)) add(["suggested_reviewers", i, "email"], "A valid email is required for suggested reviewers");
    });
    return errs;
  }

  async function onSubmit(e) {
    e.preventDefault();
    const form = e.target;
    const body = snapshot();
    if (!body.id) delete body.id;
    const local = validate(body);
    if (local.length) { showErrors(local, null); return; }
    const btn = form.querySelector("[type=submit]");
    btn.disabled = true;
    btn.setAttribute("aria-busy", "true");
    try {
      const res = await api.createManuscript(body);
      announce(`Manuscript ${res.id} created`);
      ctx.navigate(`#/manuscripts/${enc(res.id)}`);
    } catch (err) {
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
      if (err.status === 422 && Array.isArray(err.details)) showErrors(err.details, null);
      else if (err.status === 409) showErrors([{ loc: ["id"], msg: err.message }], null);
      else showErrors([], err.message);
    }
  }
  return null;
}

