// #/queue: manuscripts with their latest run, stat tiles, search and status filters.
import { api } from "../api.js";
import {
  ago, announce, emptyState, enc, errorState, html, icon, loading, mount, plural, statusPill, STEP_LABELS,
  store, toast, verdictBadge,
} from "../util.js";

const FILTERS = [
  { id: "all", label: "All" },
  { id: "none", label: "Not screened", dot: "var(--slate)" },
  { id: "active", label: "Running", dot: "var(--overloaded)" },
  { id: "awaiting_approval", label: "Awaiting approval", dot: "var(--flag-accent)" },
  { id: "failed", label: "Failed", dot: "var(--error)" },
  { id: "done", label: "Invitations sent", dot: "var(--clear)" },
];

function bucket(m) {
  const s = m.latest_run?.status;
  if (!s) return "none";
  if (s === "pending" || s === "running") return "active";
  if (s === "completed" || s === "completed_with_errors") return "done";
  if (s === "awaiting_topics") return "awaiting_approval";  // also waits for the editor
  return s;
}

function counts(vc) {
  if (!vc) return "";
  const parts = ["CLEAR", "FLAG", "UNVERIFIED", "CONFLICT"].filter((k) => vc[k]);
  if (!parts.length) return "";
  return html`<div class="counts" aria-label="Verdict counts">${parts.map((k) => verdictBadge(k, String(vc[k])))}</div>`;
}

function action(m) {
  const r = m.latest_run;
  const mid = enc(m.id);
  if (!r) return html`<a class="btn btn-primary" href="#/manuscripts/${mid}">${icon("play")}Start screening</a>`;
  const rid = enc(r.id);
  switch (r.status) {
    case "pending":
    case "running":
      return html`<a class="btn-text" href="#/runs/${rid}">Watch live run ${icon("arrowRight")}</a>`;
    case "awaiting_approval":
      return html`<a class="btn btn-primary" href="#/runs/${rid}/review">Review candidates ${icon("arrowRight")}</a>`;
    case "awaiting_topics":
      return html`<a class="btn btn-primary" href="#/runs/${rid}">Confirm topics ${icon("arrowRight")}</a>`;
    case "failed":
      return html`<button class="btn btn-danger" type="button" data-resume="${r.id}">${icon("refresh")}Resume</button>`;
    default:
      return html`<a class="btn-text navy" href="#/runs/${rid}/invitations">View invitations ${icon("chevronRight")}</a>`;
  }
}

function card(m) {
  const r = m.latest_run;
  const b = bucket(m);
  const authors = m.authors || [];
  const shown = authors.slice(0, 3).join(", ");
  const cls = b === "awaiting_approval" ? "attention" : b === "failed" ? "failed" : "";
  return html`
  <article class="card ms-card ${cls}" aria-labelledby="t-${m.id}">
    <div class="row-between">
      <div class="row"><span class="chip chip-id">${m.id}</span><span class="label-sm">Submitted ${m.submitted_year}</span></div>
      ${statusPill(r?.status)}
    </div>
    <h2 id="t-${m.id}"><a href="#/manuscripts/${enc(m.id)}">${m.title}</a></h2>
    <p class="meta">${icon("users")}<span>${shown || "No authors listed"}${authors.length > 3 ? ` +${authors.length - 3} more` : ""}</span></p>
    ${r && r.status !== "failed" ? html`
      <div class="inset stack-sm">
        <div class="row-between">
          <span class="label">${r.status === "awaiting_approval" || r.status?.startsWith("completed")
            ? `${plural(r.shortlist_size, "recommended reviewer")}` : "Screening in progress"}</span>
          ${r.warnings ? html`<span class="chip v-FLAG">${icon("triangle")}${plural(r.warnings, "warning")}</span>` : ""}
        </div>
        ${counts(r.verdict_counts)}
        ${r.invitations ? html`<span class="body-sm muted">${plural(r.invitations, "invitation")} recorded</span>` : ""}
      </div>` : ""}
    ${r && r.status === "failed" ? html`
      <div class="err-box" role="group" aria-label="Run failure">
        <div class="grow stack-xs">
          <span class="code">Stopped at: ${STEP_LABELS[r.next_node] || r.next_node || "unknown step"}</span>
          <p>${r.error || "The run failed."}</p>
        </div>
      </div>` : ""}
    <div class="foot">
      <span class="body-sm muted">${r ? html`${icon("clock", "")} Updated ${ago(r.updated_at)}` : "No screening run yet"}</span>
      ${action(m)}
    </div>
  </article>`;
}

export async function render(ctx) {
  const { main } = ctx;
  let data = [];
  let filter = store.get("rg.queueFilter", "all");
  let q = "";
  let timer = null;

  mount(main, html`<div class="page-head"><h1 class="t-xl">Editorial queue</h1></div>${loading("Loading manuscripts")}`);

  function view() {
    const ql = q.trim().toLowerCase();
    const n = (id) => data.filter((m) => id === "all" || bucket(m) === id).length;
    const items = data.filter((m) => (filter === "all" || bucket(m) === filter) &&
      (!ql || [m.id, m.title, ...(m.authors || [])].join(" ").toLowerCase().includes(ql)));
    const active = n("active");
    const awaiting = n("awaiting_approval");
    const failed = n("failed");
    mount(main, html`
      <header class="page-head">
        <div class="eyebrow"><span class="label">Triage desk</span><span class="dot" aria-hidden="true"></span>
          <span class="label-sm">${plural(data.length, "manuscript")}</span></div>
        <div class="row-between">
          <h1 class="t-xl">Editorial queue</h1>
          <a class="btn btn-primary" href="#/manuscripts/new">${icon("plus")}New manuscript</a>
        </div>
      </header>
      <div class="stack">
        <div class="tiles" style="--n:3" role="group" aria-label="Run summary">
          <button class="tile" type="button" data-filter="active"><span class="label">Active runs</span><span class="num">${active}</span></button>
          <button class="tile ${awaiting ? "warn" : ""}" type="button" data-filter="awaiting_approval"><span class="label">Awaiting approval</span><span class="num">${awaiting}</span></button>
          <button class="tile ${failed ? "err" : ""}" type="button" data-filter="failed"><span class="label">Failed</span><span class="num">${failed}</span></button>
        </div>
        <div class="stack-sm">
          <div class="search-box">
            ${icon("search")}
            <label class="sr-only" for="ms-search">Search manuscripts</label>
            <input id="ms-search" class="input" type="search" placeholder="Search by ID, title or author (e.g. MS-R001)" value="${q}" autocomplete="off">
            ${q ? html`<button class="btn btn-ghost clear" type="button" data-clear aria-label="Clear search">${icon("x")}</button>` : ""}
          </div>
          <div class="filters" role="group" aria-label="Filter by status">
            ${FILTERS.map((f) => html`<button type="button" class="filter" data-filter="${f.id}" aria-pressed="${filter === f.id}">
              ${f.dot ? html`<span class="dot" style="background:${f.dot}" aria-hidden="true"></span>` : ""}${f.label} (${n(f.id)})</button>`)}
          </div>
        </div>
        ${items.length ? html`<div class="ms-list">${items.map(card)}</div>` :
          data.length ? emptyState("No manuscripts match", "Change the search or the status filter.",
            html`<button class="btn" type="button" data-filter="all">Show all</button>`) :
            emptyState("No manuscripts yet", "Add a manuscript to start screening reviewers.",
              html`<a class="btn btn-primary" href="#/manuscripts/new">${icon("plus")}New manuscript</a>`)}
      </div>`);
    const input = main.querySelector("#ms-search");
    input.addEventListener("input", () => {
      q = input.value;
      const pos = input.selectionStart;
      view();
      const again = main.querySelector("#ms-search");
      again.focus();
      again.setSelectionRange(pos, pos);
    });
  }

  async function load(initial = false) {
    try {
      data = await api.manuscripts();
      view();
      const busy = data.some((m) => bucket(m) === "active");
      clearTimeout(timer);
      if (busy) timer = setTimeout(load, 3000);
    } catch (e) {
      if (initial) mount(main, html`<div class="page-head"><h1 class="t-xl">Editorial queue</h1></div>${errorState(e)}`);
      else toast(`Refresh failed: ${e.message}`);
    }
  }

  main.addEventListener("click", onClick);
  ctx.onCleanup(() => { main.removeEventListener("click", onClick); clearTimeout(timer); });

  async function onClick(e) {
    const f = e.target.closest("[data-filter]");
    if (f) {
      filter = f.dataset.filter;
      store.set("rg.queueFilter", filter);
      view();
      main.querySelector(`.filter[data-filter="${filter}"]`)?.focus();
      announce(`Showing ${FILTERS.find((x) => x.id === filter)?.label || filter}`);
      return;
    }
    if (e.target.closest("[data-clear]")) { q = ""; view(); main.querySelector("#ms-search").focus(); return; }
    const res = e.target.closest("[data-resume]");
    if (res) {
      res.disabled = true;
      try {
        await api.resume(res.dataset.resume);
        ctx.navigate(`#/runs/${enc(res.dataset.resume)}`);
      } catch (err) {
        res.disabled = false;
        toast(`Resume failed: ${err.message}`);
      }
    }
  }

  await load(true);
}
