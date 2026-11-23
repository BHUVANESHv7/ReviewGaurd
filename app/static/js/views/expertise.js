// "Research Expertise Coverage" section of the Review page: manuscript components x candidates (heatmap with
// publication evidence), the complementary panel with reasons, uncovered components, and editor controls
// (panel size, add/remove reviewers, use the panel for approval). Scores and panel come from the server;
// nothing here decides eligibility: CONFLICT reviewers cannot be added, and FLAG/UNVERIFIED still need the
// usual override with a justification at approval.
import { api } from "../api.js";
import { html, icon, mount, hydrateIcons, plural, verdictBadge, announce } from "../util.js";

const KIND_LABEL = { method: "Method", application: "Application", data: "Data", evaluation: "Evaluation", topic: "Topic" };
const ELIG = {
  eligible: { label: "Eligible", cls: "v-CLEAR" },
  overloaded: { label: "At review limit", cls: "v-OVERLOADED" },
  needs_override: { label: "Needs override", cls: "v-FLAG" },
  excluded: { label: "Excluded", cls: "v-CONFLICT" },
};
const VISIBLE_COLUMNS = 8;
const states = new Map(); // run id -> { size, include, exclude, result, showAll, cell }

function stateFor(rid, cov, policy) {
  if (!states.has(rid)) {
    states.set(rid, { size: cov.panel?.size || policy.panel_size || 3, include: [], exclude: [], result: cov.panel,
                      showAll: false, cell: null, busy: false, error: "" });
  }
  return states.get(rid);
}

const levelOf = (score, t) => (score >= t.high ? "High" : score >= t.medium ? "Medium" : "Low");

/** Mount the section into `el`. `onUsePanel(ids)` hands the panel to the approval selection. */
export function mountExpertise(el, { rid, view, canAct, dossierHref, onUsePanel }) {
  const cov = view.expertise_coverage;
  if (!el) return;
  if (!cov) { mount(el, ""); return; }
  if (cov.error || !cov.matrix) {
    mount(el, html`<section class="card stack-sm" aria-labelledby="h-exp">
      <h2 id="h-exp" class="section-title">${icon("users")}Research expertise coverage</h2>
      <div class="banner warn">${icon("triangle")}<p>${cov.error || "No expertise coverage for this run."}</p></div></section>`);
    hydrateIcons(el);
    return;
  }
  const st = stateFor(rid, cov, view.policy);
  const t = cov.thresholds;
  const comps = cov.components;
  const rv = Object.fromEntries(cov.reviewers.map((r) => [r.author_id, r]));
  const M = cov.matrix;

  function columns() {
    const panelIds = st.result.members.map((m) => m.author_id);
    const rest = cov.reviewers.map((r) => r.author_id).filter((id) => !panelIds.includes(id));
    return { panelIds, rest, shown: [...panelIds, ...(st.showAll ? rest : rest.slice(0, VISIBLE_COLUMNS))] };
  }

  function memberCard(m) {
    const r = rv[m.author_id];
    const ev = Object.entries(m.evidence || {});
    return html`<li class="panel-member">
      <div class="row-between row-top">
        <div class="stack-xs" style="min-width:0">
          <span class="label-sm">#${m.rank} · ${m.author_id}${m.manual ? " · added by you" : ""}</span>
          <a class="strong" href="${dossierHref(m.author_id)}">${m.name}</a>
        </div>
        <div class="row">${verdictBadge(r.verdict)}${canAct() ? html`<button class="btn btn-sm" type="button" data-x-remove="${m.author_id}"
          aria-label="Remove ${m.name} from the panel">${icon("x")}Remove</button>` : ""}</div>
      </div>
      <p class="body-sm">${m.reason}</p>
      ${ev.length ? html`<details class="evidence-more"><summary class="body-sm">Supporting publications</summary>
        <ul class="works">${ev.map(([c, ws]) => ws.map((w) => html`<li>${icon("file")}<span><strong>${c}:</strong> ${w.title}
          <span class="mono muted">(${w.year}, similarity ${w.similarity.toFixed(2)})</span></span></li>`))}</ul></details>` : ""}
    </li>`;
  }

  function uncoveredBlock(u) {
    const be = u.best_eligible;
    const ba = u.best_any;
    const other = ba && (!be || ba.author_id !== be.author_id) && ba.score > (be?.score || 0)
      ? html` Best of all candidates: ${ba.name} (${ba.score}, ${ba.verdict}${ba.eligibility === "excluded" ? ", excluded" : ba.eligibility === "eligible" ? "" : `, ${ELIG[ba.eligibility].label.toLowerCase()}`}).`
      : "";
    return html`<li><strong>${u.component}</strong>: best in the panel ${u.best_panel_score} (Low).
      ${be ? html`Best eligible candidate: ${be.name} (${be.score}).` : "No eligible candidate has matching papers."}${other}</li>`;
  }

  function matrixTable() {
    const { panelIds, rest, shown } = columns();
    const head = shown.map((id) => {
      const r = rv[id];
      const inPanel = panelIds.includes(id);
      const action = !canAct() || r.eligibility === "excluded" ? ""
        : inPanel ? html`<button class="btn-link body-sm" type="button" data-x-remove="${id}">Remove</button>`
          : html`<button class="btn-link body-sm" type="button" data-x-add="${id}">Add</button>`;
      return html`<th scope="col" class="heat-col ${inPanel ? "in-panel" : ""} ${r.eligibility === "excluded" ? "excluded" : ""}">
        <a href="${dossierHref(id)}" class="heat-name">${r.name}</a>
        <span class="chip ${ELIG[r.eligibility].cls}" title="${r.eligibility_reason}">${r.verdict}${r.eligibility === "overloaded" ? " · limit" : ""}</span>
        <span class="heat-load">${r.active_reviews == null ? "load ?" : `${r.active_reviews} active`}</span>
        ${inPanel ? html`<span class="heat-tag">In panel</span>` : ""}${action}</th>`;
    });
    const rows = comps.map((c) => html`<tr><th scope="row" class="heat-comp"><span class="label-sm">${KIND_LABEL[c.kind] || c.kind}</span>${c.name}</th>
      ${shown.map((id) => {
        const cell = M[id][c.name];
        const lv = levelOf(cell.score, t);
        const sel = st.cell && st.cell.id === id && st.cell.comp === c.name;
        const tip = cell.evidence.length ? cell.evidence.map((e) => `${e.title} (${e.year})`).join("\n") : "No matching papers";
        return html`<td class="heat ${lv.toLowerCase()} ${rv[id].eligibility === "excluded" ? "excluded" : ""}">
          <button type="button" class="heat-cell ${sel ? "on" : ""}" data-x-cell="${id}" data-x-comp="${c.name}" title="${tip}"
            aria-label="${rv[id].name}, ${c.name}: ${cell.score}, ${lv}. Show evidence">
            <span class="heat-score">${cell.score}</span><span class="heat-level">${lv}</span></button></td>`;
      })}</tr>`);
    const more = rest.length > VISIBLE_COLUMNS
      ? html`<button class="btn-link body-sm" type="button" data-x-all>${st.showAll ? "Show fewer candidates" : `Show all ${plural(panelIds.length + rest.length, "candidate")}`}</button>`
      : "";
    return html`<div class="table-wrap"><table class="data heatmap">
      <caption class="sr-only">Expertise score (0 to 100) of each candidate in each research component</caption>
      <thead><tr><th scope="col">Component</th>${head}</tr></thead><tbody>${rows}</tbody></table></div>${more}`;
  }

  function evidenceBox() {
    if (!st.cell || !M[st.cell.id] || !M[st.cell.id][st.cell.comp]) return "";
    const { id, comp } = st.cell;
    const cell = M[id][comp];
    return html`<div class="inset stack-xs" id="x-evidence" tabindex="-1">
      <div class="row-between"><strong>${rv[id].name} · ${comp}</strong>
        <span class="mono">${cell.score} · ${levelOf(cell.score, t)}</span></div>
      ${cell.evidence.length ? html`<ul class="works">${cell.evidence.map((w) => html`<li>${icon("file")}<span>${w.title}
        <span class="mono muted">(${w.year}, similarity ${w.similarity.toFixed(2)})</span></span></li>`)}</ul>`
        : html`<p class="body-sm muted">No paper of this reviewer from the last 10 years matches this component.</p>`}
    </div>`;
  }

  function draw() {
    const res = st.result;
    const usable = res.members.filter((m) => m.eligibility !== "excluded");
    mount(el, html`<section class="card stack" aria-labelledby="h-exp" id="expertise-coverage">
      <div class="group-head"><h2 id="h-exp" class="section-title">${icon("users")}Research expertise coverage</h2>
        <span class="label-sm">${res.covered} of ${res.total} components covered</span></div>
      <p class="help">${cov.method} High from ${t.high}, Medium from ${t.medium}; a component counts as covered from Medium.
        Conflict verdicts are applied as they are: CONFLICT reviewers are never chosen, FLAG and UNVERIFIED only if you add them.</p>

      <div class="stack-xs"><span class="label">Research components</span>
        <div class="chips">${comps.map((c) => html`<span class="chip"><span class="muted">${KIND_LABEL[c.kind] || c.kind}</span>&nbsp;${c.name}</span>`)}</div></div>

      <div class="panel-controls row">
        <label class="row" for="x-size"><span class="label">Panel size</span>
          <input class="input mono" id="x-size" type="number" min="1" max="10" value="${st.size}" style="width:72px" ${st.busy ? "disabled" : ""}></label>
        ${st.include.length || st.exclude.length ? html`<button class="btn btn-sm" type="button" data-x-reset>${icon("refresh")}Reset changes</button>` : ""}
        ${canAct() ? html`<button class="btn btn-sm btn-primary" type="button" data-x-use ${usable.length ? "" : "disabled"}>${icon("check")}Use this panel for approval</button>` : ""}
      </div>
      ${st.error ? html`<div class="banner danger" role="alert">${icon("triangle")}<p>${st.error}</p></div>` : ""}

      <div class="stack-sm"><h3 class="label">Recommended panel (${res.members.length} of ${res.size})</h3>
        ${res.members.length ? html`<ol class="panel-list">${res.members.map(memberCard)}</ol>`
          : html`<p class="body-sm muted">No reviewer can be chosen automatically.</p>`}</div>

      ${res.uncovered.length ? html`<div class="banner warn">${icon("triangle")}<div><span class="banner-title">Not covered (${res.uncovered.length})</span>
        <ul class="plain">${res.uncovered.map(uncoveredBlock)}</ul></div></div>`
        : html`<div class="banner ok">${icon("checkCircle")}<p>Every component is covered at Medium or High by the panel.</p></div>`}
      ${res.notes.map((n) => html`<p class="help">${icon("info")} ${n}</p>`)}

      <div class="stack-sm"><h3 class="label">Expertise matrix</h3>
        <p class="help">Select a cell to see the publications behind the score.</p>
        ${matrixTable()}${evidenceBox()}</div>
    </section>`);
    hydrateIcons(el);
  }

  async function recompute(change) {
    Object.assign(st, change, { busy: true, error: "" });
    draw();
    try {
      st.result = await api.panel(rid, { size: st.size, include: st.include, exclude: st.exclude });
      announce(`Panel updated: ${st.result.covered} of ${st.result.total} components covered`);
    } catch (e) {
      st.error = e.message || String(e);
    }
    st.busy = false;
    draw();
  }

  el.onclick = (e) => {
    const b = e.target.closest("button");
    if (!b || !el.contains(b)) return;
    if (b.dataset.xCell) {
      const same = st.cell && st.cell.id === b.dataset.xCell && st.cell.comp === b.dataset.xComp;
      st.cell = same ? null : { id: b.dataset.xCell, comp: b.dataset.xComp };
      draw();
      el.querySelector("#x-evidence")?.focus();
    } else if (b.dataset.xAdd) {
      const id = b.dataset.xAdd;
      recompute({ include: [...st.include.filter((x) => x !== id), id], exclude: st.exclude.filter((x) => x !== id) });
    } else if (b.dataset.xRemove) {
      const id = b.dataset.xRemove;
      recompute({ include: st.include.filter((x) => x !== id), exclude: [...new Set([...st.exclude, id])] });
    } else if ("xReset" in b.dataset) {
      recompute({ include: [], exclude: [] });
    } else if ("xAll" in b.dataset) {
      st.showAll = !st.showAll;
      draw();
    } else if ("xUse" in b.dataset) {
      const ids = st.result.members.filter((m) => m.eligibility !== "excluded").map((m) => m.author_id);
      onUsePanel(ids);
      announce(`${plural(ids.length, "reviewer")} from the panel selected for approval`);
    }
  };
  el.onchange = (e) => {
    if (e.target.id !== "x-size") return;
    const n = Math.max(1, Math.min(10, parseInt(e.target.value, 10) || st.size));
    recompute({ size: n });
  };
  draw();
}

