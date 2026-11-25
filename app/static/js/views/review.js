// #/runs/{id}/review (+ #/runs/{id}/candidates/{cid} as a side panel): shortlist, judgement, approval.
import { api } from "../api.js";
import { MIN_JUSTIFICATION } from "../constants.js";
import { justOk, needsOverride, selection } from "../selection.js";
import {
  INJECTION_TEXT, SOURCE_LABEL, announce, competitorBadge, avatar, emptyState, enc, errorState, fmtScore, hydrateIcons, html, icon, isInjectionWarning,
  loading, mount, overloadBadge, plural, ruleChip, statusPill, store, verdictBadge,
} from "../util.js";
import { dossierHtml, evidenceList } from "./dossier.js";
import { mountExpertise } from "./expertise.js";

export const key = (p) => `review:${p.id}`;

const byExpertise = (a, b) => (b.expertise || 0) - (a.expertise || 0) || a.candidate_name.localeCompare(b.candidate_name);

export async function render(ctx) {
  const { main } = ctx;
  let params = ctx.params;
  const rid = params.id;
  let view; let ms;
  let panel = null; // { el, cid, lastFocus }
  let unsub = null;

  mount(main, loading("Loading shortlist"));
  try {
    view = await api.run(rid);
    ms = await api.manuscript(view.manuscript_id).catch(() => null);
  } catch (e) {
    mount(main, html`<header class="page-head"><a class="back-link" href="#/queue">${icon("arrowLeft")}Back to queue</a>
      <h1 class="t-lg">Run ${rid}</h1></header>${e.status === 404 ? emptyState("Run not found", `There is no run ${rid}.`) : errorState(e)}`);
    return null;
  }
  const canAct = () => view.status === "awaiting_approval";
  selection.prune(rid, view.reports);

  // -------------------------------------------------------------- groups --
  const isSuggested = (r) => (r.sources || []).includes("suggested");
  const VERDICT_ORDER = { CLEAR: 0, FLAG: 1, UNVERIFIED: 2, CONFLICT: 3 };

  // Every candidate by verdict (the matrix counts these). With `sectioned`, author-suggested reviewers who are not
  // in the top-N shortlist are taken out of the verdict groups and listed in their own section (`sugg`).
  function groups(sectioned = false) {
    const reps = view.reports;
    const short = view.shortlist;
    const shortIds = new Set(short.map((s) => s.author_id));
    const own = (r) => sectioned && isSuggested(r) && !shortIds.has(r.candidate_id);
    const all = Object.values(reps);
    const rest = all.filter((r) => !own(r));
    return {
      rec: short,
      judge: rest.filter((r) => r.verdict === "FLAG" || r.verdict === "UNVERIFIED")
        .sort((a, b) => (a.verdict === b.verdict ? byExpertise(a, b) : a.verdict === "FLAG" ? -1 : 1)),
      over: rest.filter((r) => r.verdict === "CLEAR" && r.overloaded).sort(byExpertise),
      other: rest.filter((r) => r.verdict === "CLEAR" && !r.overloaded && !shortIds.has(r.candidate_id)).sort(byExpertise),
      conf: rest.filter((r) => r.verdict === "CONFLICT").sort(byExpertise),
      sugg: all.filter(own).sort((a, b) => VERDICT_ORDER[a.verdict] - VERDICT_ORDER[b.verdict] || byExpertise(a, b)),
      suggShort: short.filter((s) => reps[s.author_id] && isSuggested(reps[s.author_id])),
      suggAll: all.filter(isSuggested),
    };
  }

  function suggestedCard(rep) {
    if (rep.verdict === "CONFLICT") return conflictCard(rep);
    if (rep.verdict === "CLEAR") return simpleCard(rep, rep.overloaded ? "over" : "other");
    return judgeCard(rep);
  }

  // --------------------------------------------------------------- cards --
  const approvedIds = () => new Set(view.approval?.reviewer_ids || []);
  const dossierHref = (cid) => `#/runs/${enc(rid)}/candidates/${enc(cid)}`;

  function pickBox(cid, label) {
    if (approvedIds().has(cid)) return html`<span class="chip v-CLEAR" title="Approved">${icon("check")}</span>`;
    if (!canAct()) return html`<span></span>`;
    return html`<label class="pick"><span class="sr-only">${label}</span>
      <input type="checkbox" data-pick="${cid}" ${selection.has(rid, cid) ? "checked" : ""}></label>`;
  }

  function sources(rep) {
    return html`${(rep.sources || []).map((s) => html`<span class="chip ${s === "suggested" ? "v-FLAG" : ""}">${SOURCE_LABEL[s] || s}</span>`)}`;
  }
  function load(rep) {
    const lim = view.policy.max_active_reviews;
    return rep.active_reviews == null ? "Review load unknown" : `Active reviews: ${rep.active_reviews} (limit ${lim})`;
  }
  function affNow(rep) {
    const a = (rep.profile?.affiliations || []).filter((x) => x.end_year == null).map((x) => x.name);
    return a.length ? a.join("; ") : rep.candidate_id.startsWith("unresolved:") ? "Not found in the author database" : "No current affiliation on record";
  }

  function recCard(s) {
    const rep = view.reports[s.author_id];
    const cand = view.candidates[s.author_id] || {};
    const sel = selection.has(rid, s.author_id);
    const p = view.policy;
    return html`<article class="card cand ${sel ? "selected" : ""}" aria-labelledby="n-${s.author_id}">
      <div class="cand-head">${pickBox(s.author_id, `Select ${s.name}`)}
        <div class="stack-xs" style="min-width:0">
          <span class="label-sm">Rank #${s.rank} · ${s.author_id}</span>
          <h3 class="cand-name" id="n-${s.author_id}"><a href="${dossierHref(s.author_id)}">${s.name}</a></h3>
          <span class="sub">${affNow(rep)}</span>
        </div>
        <div class="stack-xs" style="align-items:flex-end">${verdictBadge("CLEAR")}${rep.competitor ? competitorBadge() : ""}</div>
      </div>
      <div class="chips">${sources(rep)}</div>
      <div class="score" aria-label="Score ${fmtScore(s.score)}">
        <span>Expertise</span><span class="bar"><span style="width:${Math.round(s.expertise * 100)}%"></span></span><span class="val">${fmtScore(s.expertise)} × ${p.weight_expertise}</span>
        <span>Availability</span><span class="bar avail"><span style="width:${Math.round(s.availability * 100)}%"></span></span><span class="val">${fmtScore(s.availability)} × ${p.weight_availability}</span>
        <strong>Score</strong><span></span><strong class="val">${fmtScore(s.score)}</strong>
      </div>
      <p class="reason">${s.reason}</p>
      ${cand.matched_works?.length ? html`<div class="stack-xs"><span class="label-sm">Matched papers</span><ul class="works">
        ${cand.matched_works.map((w) => html`<li>${icon("file")}<span>${w.title} <span class="mono muted">(${w.year}, similarity ${fmtScore(w.score)})</span></span></li>`)}</ul></div>` : ""}
      <div class="row-between"><span class="body-sm muted">${icon("clock")} ${load(rep)}</span>
        <a class="btn-text navy" href="${dossierHref(s.author_id)}">Dossier ${icon("chevronRight")}</a></div>
    </article>`;
  }

  function overrideBlock(rep) {
    const cid = rep.candidate_id;
    if (approvedIds().has(cid)) {
      const j = view.approval?.justifications?.[cid];
      return html`<div class="banner ok">${icon("checkCircle")}<div><span class="banner-title">Overridden and approved</span>${j ? html`<p>“${j}”</p>` : ""}</div></div>`;
    }
    if (!canAct()) return "";
    if (cid.startsWith("unresolved:")) {
      return html`<div class="lockline">${icon("lock")}<span>Not in the author database: cannot be invited.</span></div>`;
    }
    const sel = selection.has(rid, cid);
    const just = selection.justification(rid, cid);
    return html`<div class="override ${sel ? "on" : ""}">
      <label class="switch"><input type="checkbox" data-pick="${cid}" ${sel ? "checked" : ""}>
        <span><strong>Override and include</strong> <span class="help">· needs a written justification</span></span></label>
      <div class="field" data-just-wrap="${cid}" ${sel ? "" : "hidden"}>
        <label for="j-${cid}">Why is this acceptable? (at least ${MIN_JUSTIFICATION} characters)</label>
        <textarea class="textarea" id="j-${cid}" data-just="${cid}" rows="2" aria-describedby="jc-${cid}"
          ${sel && !justOk(just) ? 'aria-invalid="true"' : ""}>${just}</textarea>
        <span class="counter ${justOk(just) ? "ok" : ""}" id="jc-${cid}">${just.trim().length} / ${MIN_JUSTIFICATION} minimum</span>
      </div>
    </div>`;
  }

  function judgeCard(rep) {
    const rules = rep.hits.map((h) => h.rule_id).filter((x, i, a) => a.indexOf(x) === i);
    return html`<article class="card cand ${selection.has(rid, rep.candidate_id) ? "selected" : ""}" aria-labelledby="n-${rep.candidate_id}">
      <div class="row-between row-top">
        <div class="stack-xs" style="min-width:0">
          <span class="label-sm">${rep.candidate_id.startsWith("unresolved:") ? "Unresolved" : rep.candidate_id} · expertise ${fmtScore(rep.expertise)}</span>
          <h3 class="cand-name" id="n-${rep.candidate_id}"><a href="${dossierHref(rep.candidate_id)}">${rep.candidate_name}</a></h3>
          <span class="sub">${affNow(rep)}</span>
        </div>
        <div class="stack-xs" style="align-items:flex-end">${verdictBadge(rep.verdict, rules.join(" "))}${rep.overloaded ? overloadBadge() : ""}${rep.competitor ? competitorBadge() : ""}</div>
      </div>
      ${rep.hits.map((h) => html`<div class="hit inset v-${h.verdict}"><div class="row">${ruleChip(h.rule_id, h.verdict)}<span class="msg">${h.message}</span></div>
        ${evidenceList(h, { max: 2 })}</div>`)}
      <div class="chips">${sources(rep)}</div>
      ${overrideBlock(rep)}
      <div class="row-between"><span class="body-sm muted">${load(rep)}</span>
        <a class="btn-text navy" href="${dossierHref(rep.candidate_id)}">Dossier ${icon("chevronRight")}</a></div>
    </article>`;
  }

  function simpleCard(rep, kind) {
    const sel = selection.has(rid, rep.candidate_id);
    const lim = view.policy.max_active_reviews;
    return html`<article class="card cand ${sel ? "selected" : ""}" aria-labelledby="n-${rep.candidate_id}">
      <div class="cand-head">${pickBox(rep.candidate_id, `Invite ${rep.candidate_name} anyway`)}
        <div class="stack-xs" style="min-width:0">
          <span class="label-sm">${rep.candidate_id} · expertise ${fmtScore(rep.expertise)}</span>
          <h3 class="cand-name" id="n-${rep.candidate_id}"><a href="${dossierHref(rep.candidate_id)}">${rep.candidate_name}</a></h3>
          <span class="sub">${affNow(rep)}</span>
        </div>
        <div class="stack-xs" style="align-items:flex-end">${verdictBadge("CLEAR")}${kind === "over" ? overloadBadge() : ""}${rep.competitor ? competitorBadge() : ""}</div>
      </div>
      ${kind === "over" ? html`<div class="inset row-between"><span class="label">Review load</span>
        <span class="mono strong" style="color:var(--overloaded)">${rep.active_reviews} active (limit ${lim})</span></div>
        <p class="body-sm muted">Conflict-free but at or over the review limit (R8), so not ranked. Tick to invite anyway.</p>` : ""}
      <div class="row-between"><div class="chips">${sources(rep)}</div>
        <a class="btn-text navy" href="${dossierHref(rep.candidate_id)}">Dossier ${icon("chevronRight")}</a></div>
    </article>`;
  }

  function conflictCard(rep) {
    return html`<article class="card cand locked accent-left-conflict" aria-labelledby="n-${rep.candidate_id}">
      <div class="row-between row-top">
        <div class="stack-xs" style="min-width:0"><span class="label-sm">${rep.candidate_id}</span>
          <h3 class="cand-name" id="n-${rep.candidate_id}"><a href="${dossierHref(rep.candidate_id)}">${rep.candidate_name}</a></h3>
          <span class="sub">${affNow(rep)}</span></div>
        ${verdictBadge("CONFLICT", [...new Set(rep.hits.filter((h) => h.verdict === "CONFLICT").map((h) => h.rule_id))].join(" "))}
      </div>
      ${rep.hits.map((h) => html`<div class="hit inset v-${h.verdict}"><div class="row">${ruleChip(h.rule_id, h.verdict)}<span class="msg">${h.message}</span></div>${evidenceList(h, { max: 3 })}</div>`)}
      <div class="lockline">${icon("lock")}<span>Ineligible for this manuscript. Override not allowed.</span></div>
    </article>`;
  }

  // ---------------------------------------------------------------- page --
  function summary() {
    const s = selection.get(rid);
    const ids = s.ids.filter((id) => view.reports[id]);
    const overrides = ids.filter((id) => needsOverride(view.reports[id]));
    const missing = overrides.filter((id) => !justOk(s.just[id]));
    return { ids, overrides, missing };
  }

  function statusBanner() {
    const st = view.status;
    if (st === "awaiting_approval") return "";
    if (st === "pending" || st === "running") {
      return html`<div class="banner info">${icon("loader", "spin")}<div class="grow"><span class="banner-title">Still screening</span>
        <p>The shortlist is ready once every candidate is vetted. <a href="#/runs/${enc(rid)}">Watch the live pipeline</a>.</p></div></div>`;
    }
    if (st === "failed") {
      return html`<div class="banner danger" role="alert">${icon("triangle")}<div class="grow"><span class="banner-title">Run failed</span>
        <p class="wrap-any">${view.error}</p><p><a href="#/runs/${enc(rid)}">Open the pipeline to resume</a>.</p></div></div>`;
    }
    return html`<div class="banner ok">${icon("checkCircle")}<div class="grow"><span class="banner-title">Approved by ${view.approval?.editor || "editor"}</span>
      <p>${plural(view.approval?.reviewer_ids?.length || 0, "reviewer")} approved. <a href="#/runs/${enc(rid)}/invitations">See invitation results</a>.</p></div></div>`;
  }

  function emptyShortlistExplanation(g) {
    const unresolvedAuthor = view.warnings.filter((w) => /Manuscript author .* not found/.test(w));
    const p = view.policy;
    return html`<div class="state">${icon("info")}<h3>No reviewer can be recommended</h3>
      <p>${unresolvedAuthor.length
        ? "A manuscript author could not be identified in the author database, so conflicts with that author cannot be checked. Every candidate is therefore UNVERIFIED instead of CLEAR (rule R6)."
        : `No candidate is both CLEAR and under the review limit, even after widening the search ${plural(view.widen_round, "time")} (policy minimum: ${p.min_clear_candidates} usable CLEAR candidates).`}</p>
      ${unresolvedAuthor.map((w) => html`<p class="mono body-sm">${w}</p>`)}
      <p class="body-sm muted">Options: override individual candidates under “Needs judgement” with a written justification, or fix the author's
        record (email or ORCID) in a new manuscript and start a new run.</p>
      ${g.judge.length ? html`<a class="btn" href="#needs-judgement">Go to Needs judgement (${g.judge.length})</a>` : ""}</div>`;
  }

  function draw() {
    const g = groups();         // matrix: every candidate by verdict
    const sec = groups(true);   // sections: author-suggested reviewers in their own
    const p = view.policy;
    const total = Object.keys(view.reports).length;
    const seg = (n, cls) => (n ? html`<span class="${cls}" style="flex:${n}"></span>` : "");
    const injection = view.injection_detected || view.warnings.some(isInjectionWarning);
    const otherWarnings = view.warnings.filter((w) => !isInjectionWarning(w));
    const editor = store.get("rg.editor", "");

    mount(main, html`
    <header class="page-head">
      <a class="back-link" href="#/runs/${enc(rid)}">${icon("arrowLeft")}Pipeline</a>
      <div class="eyebrow"><span class="chip v-NAVY">${icon("shield")}Shortlist vetting</span>${statusPill(view.status)}</div>
      <div class="row"><span class="chip chip-id">${view.manuscript_id}</span><span class="label-sm">${rid}</span></div>
      <h1 class="t-xl">${ms?.title || view.manuscript_id}</h1>
      ${view.llm_disclosure ? html`<p class="body-sm muted llm-line" title="Manuscript data shared with an external LLM in this run (policy llm_privacy)">${icon("lock")} ${view.ai_consent && view.ai_consent !== "granted" ? `Author consent: ${view.ai_consent === "refused" ? "refused" : "not given"}. Running offline.` : view.llm_disclosure.text}</p>` : ""}
    </header>
    <div class="grid-12">
      <aside class="col-4 stack sticky-col" aria-label="Run summary">
        ${statusBanner()}
        <section class="card stack-sm">
          <div class="row-between"><h2 class="section-title">Shortlist matrix</h2><span class="label-sm">${plural(total, "candidate")} vetted</span></div>
          <div class="matrix-bar" role="img" aria-label="${g.rec.length} recommended, ${g.judge.length} need judgement, ${g.over.length} overloaded, ${g.other.length} other clear, ${g.conf.length} conflicts">
            ${seg(g.rec.length, "seg-rec")}${seg(g.other.length, "seg-clear")}${seg(g.judge.length, "seg-judge")}${seg(g.over.length, "seg-over")}${seg(g.conf.length, "seg-conf")}</div>
          <ul class="legend">
            <li><span class="sw seg-rec"></span>${g.rec.length} Recommended</li>
            <li><span class="sw seg-judge"></span>${g.judge.length} Need judgement</li>
            <li><span class="sw seg-over"></span>${g.over.length} Overloaded</li>
            <li><span class="sw seg-conf"></span>${g.conf.length} Hard conflicts</li>
            ${g.other.length ? html`<li><span class="sw seg-clear"></span>${g.other.length} Other clear</li>` : ""}
          </ul>
          ${g.suggAll.length ? html`<p class="help">${icon("user")} ${plural(g.suggAll.length, "author-suggested reviewer")} among these, listed in their own section.</p>` : ""}
        </section>
        <section class="card stack-sm">
          <h2 class="section-title">${icon("policy")}Policy for this run</h2>
          <div class="chips">
            <span class="chip">R1 co-author ≤ ${p.coauthor_window_years} y</span>
            <span class="chip">R3 institution ≤ ${p.institution_window_years} y</span>
            <span class="chip">R4 ${p.second_degree_enabled ? `≥ ${p.second_degree_min_shared} shared co-authors` : "off"}</span>
            <span class="chip">R8 limit ${p.max_active_reviews}</span>
            <span class="chip">Top ${p.shortlist_size}</span>
          </div>
          <p class="help">Ranked by ${p.weight_expertise} × expertise + ${p.weight_availability} × availability. Only CLEAR, non-overloaded candidates are ranked.</p>
          ${view.widen_round ? html`<p class="help">${icon("widen")} Search widened ${plural(view.widen_round, "time")}: fewer than ${p.min_clear_candidates} usable CLEAR candidates.</p>` : ""}
        </section>
        ${injection ? html`<div class="banner danger">${icon("shield")}<div><span class="banner-title">Prompt-injection guard</span><p>${INJECTION_TEXT}</p></div></div>` : ""}
        ${otherWarnings.map((w) => html`<div class="banner warn">${icon("triangle")}<p class="wrap-any">${w}</p></div>`)}
      </aside>

      <div class="col-8 stack" id="groups">
        <section class="stack-sm" aria-labelledby="h-rec">
          <div class="group-head"><h2 id="h-rec"><span class="sw seg-rec"></span>Recommended</h2>
            <span class="label-sm">${plural(g.rec.length, "reviewer")} · ranked by score</span></div>
          ${g.rec.length ? g.rec.map(recCard) : emptyShortlistExplanation(sec)}
        </section>

        <div id="x-coverage"></div>

        ${sec.sugg.length || sec.suggShort.length ? html`<section class="stack-sm" aria-labelledby="h-sugg" id="author-suggested">
          <div class="group-head"><h2 id="h-sugg">${icon("user")}Author-suggested reviewers</h2>
            <span class="label-sm">${["CLEAR", "FLAG", "UNVERIFIED", "CONFLICT"].map((v) => [v, g.suggAll.filter((r) => r.verdict === v).length])
              .filter(([, n]) => n).map(([v, n]) => `${n} ${v.toLowerCase()}`).join(" · ")}</span></div>
          <p class="help">Proposed by the manuscript's authors and vetted like everyone else. Authors may suggest people they know,
            so check the email rule (R7) and the evidence before inviting.</p>
          ${sec.suggShort.length ? html`<p class="body-sm muted">${icon("check")} ${sec.suggShort.map((s) => s.name).join(", ")}
            ${sec.suggShort.length === 1 ? "is" : "are"} in the recommended top ${p.shortlist_size} above.</p>` : ""}
          ${sec.sugg.map(suggestedCard)}
        </section>` : ""}

        ${sec.judge.length ? html`<section class="stack-sm" aria-labelledby="h-judge" id="needs-judgement">
          <div class="group-head"><h2 id="h-judge"><span class="sw seg-judge"></span>Needs judgement</h2>
            <span class="label-sm">${sec.judge.filter((r) => r.verdict === "FLAG").length} flag · ${sec.judge.filter((r) => r.verdict === "UNVERIFIED").length} unverified</span></div>
          ${sec.judge.map(judgeCard)}
        </section>` : ""}

        ${sec.over.length ? html`<section class="stack-sm" aria-labelledby="h-over">
          <div class="group-head"><h2 id="h-over"><span class="sw seg-over"></span>Clear but overloaded</h2><span class="label-sm">R8 badge, not a verdict</span></div>
          ${sec.over.map((r) => simpleCard(r, "over"))}
        </section>` : ""}

        ${sec.other.length ? html`<details class="disclosure">
          <summary><span class="section-title">${icon("check")}Other clear candidates (${sec.other.length})</span>${icon("chevronDown", "chev")}</summary>
          <div class="body stack-sm"><p class="help">CLEAR and under the review limit, but below the top ${p.shortlist_size} by score.</p>
            ${sec.other.map((r) => simpleCard(r, "other"))}</div>
        </details>` : ""}

        ${sec.conf.length ? html`<details class="disclosure">
          <summary><span class="row"><span class="section-title" style="color:var(--conflict)">${icon("octagonX")}Hard conflicts</span>
            <span class="chip v-CONFLICT">${sec.conf.length} disqualified</span>${icon("lock")}</span>${icon("chevronDown", "chev")}</summary>
          <div class="body stack-sm">${sec.conf.map(conflictCard)}</div>
        </details>` : ""}
      </div>
    </div>
    ${canAct() ? html`<div class="approve-bar" id="approve-bar" role="region" aria-label="Approval">
      <div class="inner">
        <div class="sum" id="bar-sum"></div>
        <div class="fields">
          <div class="field"><label class="sr-only" for="ed-name">Editor name</label>
            <input class="input" id="ed-name" placeholder="Editor name" value="${editor}" maxlength="80" autocomplete="name"></div>
          <div class="field"><label class="sr-only" for="ed-note">Editor note</label>
            <input class="input" id="ed-note" placeholder="Note for the audit log (optional)" maxlength="1000"></div>
        </div>
        <div class="err" id="bar-err" aria-live="polite"></div>
        <div class="send-check" id="bar-check" aria-live="polite"></div>
        <button class="btn btn-primary btn-lg" type="button" id="approve-btn">${icon("send")}<span><span class="hide-mobile">Approve &amp; send invitations</span><span class="show-mobile">Approve &amp; send</span>
          (<span id="approve-count">0</span>)</span></button>
      </div></div>` : ""}`);
    if (canAct()) main.querySelector("#groups").style.paddingBottom = "120px";
    mountExpertise(main.querySelector("#x-coverage"), {
      rid, view, canAct, dossierHref,
      onUsePanel(ids) {
        selection.clear(rid);
        ids.forEach((id) => selection.set(rid, id, true));
        draw();
        main.querySelector("#approve-bar")?.scrollIntoView({ block: "nearest" });
      },
    });
    updateBar();
    hydrateIcons(main);
  }

  // Send checklist (Check 3): fetched for the current selection; the Send button stays disabled until every item
  // passes. The server re-runs the same checks on send, so this is guidance, not the guard.
  let checkTimer = null;
  let checkSeq = 0;
  let checkOk = false;
  function selectionBody() {
    const s = selection.get(rid);
    const { ids, overrides } = summary();
    return { reviewer_ids: ids, override_ids: overrides,
             justifications: Object.fromEntries(overrides.map((id) => [id, (s.just[id] || "").trim()])) };
  }
  function drawChecklist(res) {
    const box = main.querySelector("#bar-check");
    if (!box) return;
    mount(box, html`<details class="send-checklist" ${res.ok ? "" : "open"}>
      <summary class="body-sm">${res.ok ? html`${icon("checkCircle")} Send checklist: all ${res.items.length} items pass`
        : html`${icon("triangle")} Send checklist: ${res.failing.length} item(s) to fix`}</summary>
      <ul class="plain">${res.items.map((i) => html`<li class="check-${i.status}"><span aria-hidden="true">${i.status === "pass" ? "✓" : "✗"}</span>
        <strong>${i.label}</strong> <span class="muted">${i.reason}</span>
        ${i.fix ? html` <a class="btn-link" href="${i.fix}">Fix</a>` : ""}</li>`)}</ul></details>`);
    hydrateIcons(box);
  }
  function refreshChecklist() {
    clearTimeout(checkTimer);
    checkTimer = setTimeout(async () => {
      const seq = ++checkSeq;
      const body = selectionBody();
      if (!body.reviewer_ids.length) { checkOk = false; mount(main.querySelector("#bar-check") || document.createElement("div"), ""); applyBtn(); return; }
      try {
        const res = await api.sendChecklist(rid, body);
        if (seq !== checkSeq) return;
        checkOk = res.ok;
        drawChecklist(res);
      } catch (e) { checkOk = false; }
      applyBtn();
    }, 300);
  }
  function applyBtn() {
    const btn = main.querySelector("#approve-btn");
    if (!btn) return;
    const { ids, missing } = summary();
    btn.disabled = !ids.length || missing.length > 0 || !checkOk;
    btn.title = !ids.length ? "Select at least one reviewer" : missing.length ? "Every override needs a justification"
      : !checkOk ? "Every item of the send checklist must pass" : "";
  }

  function updateBar() {
    const sum = main.querySelector("#bar-sum");
    if (!sum) return;
    const { ids, overrides, missing } = summary();
    mount(sum, html`${plural(ids.length, "reviewer")} selected<small>${plural(overrides.length, "override")}${missing.length
      ? ` · ${missing.length} missing justification` : ""}</small>`);
    checkOk = false;
    applyBtn();
    main.querySelector("#approve-count").textContent = String(ids.length);
    refreshChecklist();
  }

  // -------------------------------------------------------------- modal --
  function confirmModal() {
    const { ids, overrides } = summary();
    const s = selection.get(rid);
    const editor = main.querySelector("#ed-name").value.trim() || "editor";
    const note = main.querySelector("#ed-note").value.trim();
    const root = document.getElementById("overlay-root");
    const last = document.activeElement;
    mount(root, html`<div class="modal-wrap" data-close-modal>
      <div class="modal" role="dialog" aria-modal="true" aria-labelledby="m-title" aria-describedby="m-desc">
        <h2 id="m-title">Send ${plural(ids.length, "invitation")}?</h2>
        <p id="m-desc" class="muted">These reviewers will be emailed an invitation for ${view.manuscript_id}. Invitations are idempotent:
          anyone already invited for this manuscript will not get a second email.</p>
        <ul class="recipients">${ids.map((id) => {
          const r = view.reports[id];
          return html`<li>${avatar(r.candidate_name, "sm")}
            <div class="stack-xs grow"><div class="row"><strong>${r.candidate_name}</strong>${verdictBadge(r.verdict)}${r.overloaded ? overloadBadge() : ""}${r.competitor ? competitorBadge() : ""}</div>
              ${overrides.includes(id) ? html`<span class="body-sm">Override: “${s.just[id]}”</span>` : ""}</div></li>`;
        })}</ul>
        <div class="form-grid">
          <div class="field"><label for="m-editor">Editor</label><input class="input" id="m-editor" value="${editor === "editor" ? "" : editor}" placeholder="editor" maxlength="80" autocomplete="name"></div>
          <div class="field"><label for="m-note">Note for the audit log</label><input class="input" id="m-note" value="${note}" maxlength="1000"></div>
        </div>
        <div id="m-err"></div>
        <div class="row" style="justify-content:flex-end">
          <button class="btn" type="button" data-close-modal-btn>Cancel</button>
          <button class="btn btn-primary" type="button" id="m-send">${icon("send")}Send ${plural(ids.length, "invitation")}</button>
        </div>
      </div></div>`);
    const modal = root.querySelector(".modal");
    const close = () => { mount(root, ""); document.removeEventListener("keydown", onKey, true); last?.focus?.(); };
    const onKey = (e) => {
      if (e.key === "Escape") { e.preventDefault(); close(); }
      if (e.key === "Tab") trap(e, modal);
    };
    document.addEventListener("keydown", onKey, true);
    root.querySelector("[data-close-modal-btn]").addEventListener("click", close);
    root.querySelector(".modal-wrap").addEventListener("click", (e) => { if (e.target === e.currentTarget) close(); });
    root.querySelector("#m-send").focus();
    root.querySelector("#m-send").addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      const editorNow = root.querySelector("#m-editor").value.trim() || "editor";
      const noteNow = root.querySelector("#m-note").value.trim();
      store.set("rg.editor", editorNow === "editor" ? "" : editorNow);
      try {
        await api.approve(rid, {
          reviewer_ids: ids, override_ids: overrides, editor: editorNow, note: noteNow,
          justifications: Object.fromEntries(overrides.map((id) => [id, s.just[id].trim()])),
        });
        close();
        selection.clear(rid);
        announce("Approved. Sending invitations.");
        ctx.navigate(`#/runs/${enc(rid)}/invitations`);
      } catch (err) {
        btn.disabled = false;
        if (err.status === 409 && Array.isArray(err.details)) {  // the server's own checklist refused the send
          close();
          showBarError(err.message);
          refreshChecklist();
          return;
        }
        if (err.status === 422 && Array.isArray(err.details)) {
          close();
          for (const d of err.details) {
            const cid = d.loc?.[1];
            const ta = cid && main.querySelector(`[data-just="${CSS.escape(cid)}"]`);
            if (ta) {
              ta.setAttribute("aria-invalid", "true");
              ta.closest(".field").insertAdjacentHTML("beforeend", html`<span class="field-error">${icon("triangle")}${d.msg}</span>`.s);
            }
          }
          showBarError(err.message);
        } else {
          mount(root.querySelector("#m-err"), html`<div class="banner danger" role="alert">${icon("triangle")}<div>
            <span class="banner-title">${err.status === 409 ? "Run is no longer awaiting approval" : "Approval rejected"}</span>
            <p class="wrap-any">${err.message}</p>${err.status === 409 ? html`<p><a href="#/runs/${enc(rid)}/invitations">See what happened</a></p>` : ""}</div></div>`);
        }
      }
    });
  }

  function showBarError(msg) {
    const el = main.querySelector("#bar-err");
    if (el) mount(el, html`<span class="field-error" role="alert">${icon("triangle")}${msg}</span>`);
  }

  // --------------------------------------------------------- dossier panel --
  function trap(e, container) {
    const f = [...container.querySelectorAll('a[href], button:not([disabled]), input:not([disabled]), textarea, select, [tabindex]:not([tabindex="-1"])')]
      .filter((x) => x.offsetParent !== null || x === document.activeElement);
    if (!f.length) return;
    const first = f[0]; const lastEl = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); lastEl.focus(); }
    else if (!e.shiftKey && document.activeElement === lastEl) { e.preventDefault(); first.focus(); }
  }

  function closePanel(nav = true) {
    if (!panel) return;
    const { cid } = panel;
    const y = window.scrollY;
    document.removeEventListener("keydown", panel.onKey, true);
    mount(document.getElementById("overlay-root"), "");
    panel = null;
    document.body.style.overflow = "";
    if (nav) ctx.navigate(`#/runs/${enc(rid)}/review`);
    draw();
    window.scrollTo(0, y);
    const back = [...main.querySelectorAll("a[href]")].find((a) => a.getAttribute("href") === dossierHref(cid));
    (back || main.querySelector("h1"))?.focus?.({ preventScroll: true });
  }

  async function openPanel(cid) {
    const root = document.getElementById("overlay-root");
    const lastFocus = panel?.lastFocus || document.activeElement;
    if (panel) document.removeEventListener("keydown", panel.onKey, true);
    mount(root, html`<div class="scrim" data-panel-close></div>
      <aside class="panel" role="dialog" aria-modal="true" aria-labelledby="dossier-title" aria-label="Reviewer dossier">
        <div class="panel-head"><button class="btn btn-ghost" type="button" data-panel-close>${icon("arrowLeft")}Back to shortlist</button>
          <span class="chip v-NAVY">Dossier</span></div>
        <div class="panel-body" id="panel-body">${loading("Loading dossier")}</div>
      </aside>`);
    const el = root.querySelector(".panel");
    const onKey = (e) => {
      if (e.key === "Escape") { e.preventDefault(); closePanel(); }
      if (e.key === "Tab") trap(e, el);
    };
    panel = { el, cid, lastFocus, onKey };
    document.addEventListener("keydown", onKey, true);
    document.body.style.overflow = "hidden";
    root.querySelectorAll("[data-panel-close]").forEach((b) => b.addEventListener("click", () => closePanel()));
    el.querySelector(".panel-head button").focus();
    try {
      const d = await api.candidate(rid, cid);
      if (!panel || panel.cid !== cid) return;
      mount(el.querySelector("#panel-body"), dossierHtml(d, view));
      wirePanel(el, d);
      announce(`Dossier for ${d.report?.candidate_name || cid}: ${d.report?.verdict || "not vetted"}`);
    } catch (e) {
      if (!panel || panel.cid !== cid) return;
      mount(el.querySelector("#panel-body"), e.status === 404 ? emptyState("Candidate not found", `${cid} is not part of this run.`) : errorState(e));
    }
  }

  function wirePanel(el, d) {
    const cid = d.candidate_id;
    const pick = el.querySelector("[data-d-pick]");
    const ta = el.querySelector("[data-d-just]");
    pick?.addEventListener("change", () => {
      selection.set(rid, cid, pick.checked);
      const wrap = el.querySelector("[data-d-just-wrap]");
      if (wrap) { wrap.hidden = !pick.checked; wrap.closest(".override").classList.toggle("on", pick.checked); if (pick.checked) ta.focus(); }
      announce(pick.checked ? `${d.report.candidate_name} added to the batch` : `${d.report.candidate_name} removed from the batch`);
    });
    ta?.addEventListener("input", () => {
      selection.justify(rid, cid, ta.value);
      const c = el.querySelector("#d-just-count");
      c.textContent = `${ta.value.trim().length} / ${MIN_JUSTIFICATION} minimum`;
      c.classList.toggle("ok", justOk(ta.value));
      ta.removeAttribute("aria-invalid");
    });
  }

  // -------------------------------------------------------------- events --
  function onClick(e) {
    if (e.target.closest("#approve-btn")) {
      const { ids, missing } = summary();
      if (!ids.length) return showBarError("Select at least one reviewer.");
      if (missing.length) {
        showBarError("Every override needs a justification.");
        main.querySelector(`[data-just="${CSS.escape(missing[0])}"]`)?.focus();
        return;
      }
      main.querySelector("#bar-err") && mount(main.querySelector("#bar-err"), "");
      confirmModal();
    }
  }
  function onChange(e) {
    const pick = e.target.closest("[data-pick]");
    if (!pick) return;
    const cid = pick.dataset.pick;
    selection.set(rid, cid, pick.checked);
    pick.closest(".cand")?.classList.toggle("selected", pick.checked);
    const wrap = main.querySelector(`[data-just-wrap="${CSS.escape(cid)}"]`);
    if (wrap) {
      wrap.hidden = !pick.checked;
      wrap.closest(".override").classList.toggle("on", pick.checked);
      if (pick.checked) wrap.querySelector("textarea").focus();
    }
    updateBar();
  }
  function onInput(e) {
    const ta = e.target.closest("[data-just]");
    if (ta) {
      const cid = ta.dataset.just;
      selection.justify(rid, cid, ta.value);
      const c = main.querySelector(`#jc-${CSS.escape(cid)}`);
      if (c) { c.textContent = `${ta.value.trim().length} / ${MIN_JUSTIFICATION} minimum`; c.classList.toggle("ok", justOk(ta.value)); }
      ta.setAttribute("aria-invalid", String(!justOk(ta.value)));
      ta.closest(".field").querySelectorAll(".field-error").forEach((x) => x.remove());
      updateBar();
    }
    if (e.target.id === "ed-name") store.set("rg.editor", e.target.value.trim());
  }
  main.addEventListener("click", onClick);
  main.addEventListener("change", onChange);
  main.addEventListener("input", onInput);
  unsub = selection.onChange(() => updateBar());

  // Live-refresh while the run is not at the gate yet (e.g. approval sent from elsewhere, or still running).
  let poll = null;
  if (view.status === "pending" || view.status === "running") {
    poll = setInterval(async () => {
      try {
        const v = await api.run(rid);
        if (v.status !== view.status) { view = v; if (!panel) draw(); }
        if (v.status !== "pending" && v.status !== "running") clearInterval(poll);
      } catch { /* keep polling */ }
    }, 2000);
  }

  ctx.onCleanup(() => {
    main.removeEventListener("click", onClick);
    main.removeEventListener("change", onChange);
    main.removeEventListener("input", onInput);
    unsub?.();
    clearInterval(poll);
    if (panel) { document.removeEventListener("keydown", panel.onKey, true); panel = null; }
    document.body.style.overflow = "";
    mount(document.getElementById("overlay-root"), "");
  });

  draw();
  if (params.cid) openPanel(params.cid);

  return {
    update(p) {
      params = p;
      if (p.cid) openPanel(p.cid);
      else if (panel) closePanel(false);
    },
  };
}
