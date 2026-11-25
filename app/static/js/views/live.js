// #/runs/{id}: live pipeline. Fed by SSE /api/runs/{id}/events (trace events, then `end`).
import { api } from "../api.js";
import { summarize } from "./telemetry.js";
import {
  INJECTION_TEXT, RULES, STEP_LABELS, STEPS, announce, competitorBadge, emptyState, enc, errorState, fmtMs, html, icon,
  hydrateIcons, isInjectionWarning, loading, mount, overloadBadge, plural, ruleChip, statusPill, verdictBadge,
} from "../util.js";

const TERMINAL = new Set(["awaiting_approval", "awaiting_topics", "completed", "completed_with_errors", "failed"]);
const KINDS = ["method", "application", "data", "evaluation", "topic"];
const VERDICTS = ["CLEAR", "FLAG", "UNVERIFIED", "CONFLICT"];

export async function render(ctx) {
  const { main, params } = ctx;
  const rid = params.id;
  mount(main, loading("Loading run"));

  let view, ms;
  try {
    view = await api.run(rid);
    ms = await api.manuscript(view.manuscript_id).catch(() => null);
  } catch (e) {
    mount(main, html`<header class="page-head"><a class="back-link" href="#/queue">${icon("arrowLeft")}Back to queue</a>
      <h1 class="t-lg">Run ${rid}</h1></header>${e.status === 404 ? emptyState("Run not found", `There is no run ${rid}.`) : errorState(e)}`);
    return;
  }

  // ------------------------------------------------------------- state --
  const s = {
    lastId: 0, events: [], vetted: new Map(), order: [], fresh: new Set(), found: [], ended: false,
    live: !TERMINAL.has(view.status), retry: 0, es: null, sinceAnnounce: 0,
  };
  let refreshTimer = null; let tick = null; let reconnectTimer = null; let navTimer = null; let destroyed = false;

  // ------------------------------------------------------------ layout --
  mount(main, html`
  <header class="page-head">
    <a class="back-link" href="#/manuscripts/${enc(view.manuscript_id)}">${icon("arrowLeft")}${view.manuscript_id}</a>
    <div class="eyebrow" id="lv-eyebrow"></div>
    <h1 class="t-lg">${ms?.title || view.manuscript_id}</h1>
    <div class="row" id="lv-status"></div>
  </header>
  <div class="stack" id="lv-banners" style="margin-bottom:16px"></div>
  <div class="grid-12">
    <div class="col-5 stack sticky-col">
      <div class="tiles four" style="--n:4" id="lv-counters" aria-label="Verdict counters"></div>
      <section class="card" aria-labelledby="h-steps">
        <div class="card-head"><h2 id="h-steps" class="section-title">${icon("pipeline")}Pipeline (8 steps)</h2>
          <span class="label-sm" id="lv-stepof"></span></div>
        <ol class="stepper" id="lv-steps"></ol>
      </section>
      <div id="lv-cta"></div>
    </div>
    <div class="col-7 stack">
      <section aria-labelledby="h-ledger" class="stack-sm">
        <div class="row-between">
          <h2 id="h-ledger" class="t-md">Vetting ledger <span class="chip" id="lv-ledger-count"></span></h2>
          <span class="label-sm" id="lv-stream"></span>
        </div>
        <div class="progress" aria-hidden="true"><span id="lv-bar" style="width:0%"></span></div>
        <ol class="ledger" id="lv-ledger" aria-label="Vetted candidates, newest first"></ol>
      </section>
      <details class="disclosure" id="lv-tele">
        <summary><span class="section-title">${icon("terminal")}Execution telemetry <span class="chip" id="lv-tele-count"></span></span>${icon("chevronDown", "chev")}</summary>
        <div class="body"><ul class="telemetry" id="lv-tele-list"></ul></div>
      </details>
    </div>
  </div>`);
  const $ = (id) => main.querySelector(`#${id}`);

  // ------------------------------------------------------------ render --
  function counts() {
    const c = { CLEAR: 0, FLAG: 0, UNVERIFIED: 0, CONFLICT: 0, over: 0 };
    for (const v of s.vetted.values()) { c[v.verdict] = (c[v.verdict] || 0) + 1; if (v.overloaded) c.over += 1; }
    return c;
  }

  function drawHeader() {
    const p = view.policy || {};
    const n = ms?.authors?.length;
    mount($("lv-eyebrow"), html`<span class="chip chip-id">${view.manuscript_id}</span>
      ${n ? html`<span class="label-sm">${plural(n, "author")}</span><span class="label-sm">·</span>` : ""}
      <span class="label-sm">${p.coauthor_window_years}-year co-author window</span>
      ${view.widen_round ? html`<span class="chip v-OVERLOADED">${icon("widen")}Round ${view.widen_round + 1} of ${p.max_widen_rounds + 1}</span>` : ""}`);
    const end = TERMINAL.has(view.status) ? view.updated_at : Date.now() / 1000;
    mount($("lv-status"), html`${statusPill(view.status)}
      <span class="mono body-sm muted" aria-label="Elapsed time">${fmtMs(Math.max(0, (end - view.created_at) * 1000))} elapsed</span>
      ${view.llm_disclosure ? html`<span class="body-sm muted llm-line" title="Manuscript data shared with an external LLM in this run (policy llm_privacy)">${icon("lock")} ${view.ai_consent && view.ai_consent !== "granted" ? `Author consent: ${view.ai_consent === "refused" ? "refused" : "not given"}. Running offline.` : view.llm_disclosure.text}</span>` : ""}`);
  }

  function drawBanners() {
    const out = [];
    const p = view.policy || {};
    if (view.status === "failed") {
      out.push(html`<div class="banner danger" role="alert">${icon("triangle")}<div class="stack-xs grow">
        <span class="banner-title">Run failed at step ${view.progress.step_index}: ${STEP_LABELS[view.progress.current_node] || view.progress.current_node}</span>
        <p class="wrap-any">${view.error || "Unknown error"}</p>
        <p class="body-sm">Work already finished is checkpointed; resuming continues from this step.</p></div>
        <button class="btn btn-primary" type="button" data-resume>${icon("refresh")}Resume</button></div>`);
    }
    if (view.injection_detected || view.warnings.some(isInjectionWarning)) {
      out.push(html`<div class="banner danger" role="note">${icon("shield")}<div class="stack-xs">
        <span class="banner-title">Prompt-injection guard</span><p>${INJECTION_TEXT}</p></div></div>`);
    }
    if (view.widen_round) {
      out.push(html`<div class="banner info">${icon("widen")}<div class="stack-xs"><span class="banner-title">Search widened ${plural(view.widen_round, "time")}</span>
        <p>Fewer than ${p.min_clear_candidates} usable CLEAR candidates were found, so the candidate pool grew by ${p.widen_step}
        (at most ${p.max_widen_rounds} rounds).</p></div></div>`);
    }
    for (const w of view.warnings.filter((x) => !isInjectionWarning(x))) {
      out.push(html`<div class="banner warn">${icon("triangle")}<div class="stack-xs"><span class="banner-title">Warning</span><p class="wrap-any">${w}</p></div></div>`);
    }
    mount($("lv-banners"), out);
  }

  function drawCounters() {
    const c = counts();
    mount($("lv-counters"), html`${VERDICTS.map((v) => html`<div class="tile v-tile c-${v}">
      <span class="label">${icon(v === "CLEAR" ? "check" : v === "FLAG" ? "triangle" : v === "UNVERIFIED" ? "question" : "octagonX")}${v === "UNVERIFIED" ? "Unverif." : v}</span>
      <span class="num">${c[v]}</span></div>`)}`);
  }

  function stepState(i) {
    const p = view.progress;
    const st = view.status;
    if (st === "completed" || st === "completed_with_errors") return "done";
    if (i < p.step_index) return "done";
    if (i === p.step_index) {
      if (st === "failed") return "failed";
      if (st === "awaiting_approval") return "gate";
      return "active";
    }
    return "pending";
  }

  function stepDetail(node, state) {
    const p = view.progress;
    if (node === "extract_topics" && view.topics) {
      const prov = view.topics_provider === "offline" ? "offline heuristic" : view.topics_provider;
      return html`<div class="chips">${view.topics.topics.map((t) => html`<span class="chip">${t}</span>`)}
        <span class="chip v-NAVY">${prov}</span></div>`;
    }
    if (node === "resolve_authors" && ms && state !== "pending") {
      const missing = view.warnings.filter((w) => /not found in the author database/.test(w)).length;
      const ambiguous = view.warnings.filter((w) => /matches \d+ records/.test(w) && /Manuscript author/.test(w)).length;
      return html`${ms.authors.length - missing} of ${ms.authors.length} authors identified${ambiguous ? `, ${ambiguous} ambiguous` : ""}`;
    }
    if (node === "find_candidates" && s.found.length) {
      const last = s.found[s.found.length - 1];
      return html`${plural(p.total_candidates || last.count, "candidate")} gathered${s.found.length > 1 ? ` over ${s.found.length} rounds` : ""}
        · ${last.suggested} author-suggested`;
    }
    if (node === "vet_candidates" && state !== "pending") {
      return html`Vetted ${p.vetted} of ${p.total_candidates} in parallel (${view.policy.vetting_concurrency} at a time)`;
    }
    if (node === "rank_candidates" && state === "done" || node === "rank_candidates" && view.status === "awaiting_approval") {
      return html`${plural(view.shortlist.length, "reviewer")} recommended${view.ranker_provider ? ` · reasons: ${view.ranker_provider === "offline" ? "offline template" : view.ranker_provider}` : ""}`;
    }
    if (node === "approval") {
      if (view.approval) return html`Approved by ${view.approval.editor}: ${plural(view.approval.reviewer_ids.length, "reviewer")}`;
      if (state === "gate") return html`Waiting for the editor. Nothing is sent before approval.`;
    }
    if (node === "send_invitations" && view.invitations.length) {
      return html`${plural(view.invitations.length, "invitation")} recorded${view.send_errors.length ? `, ${view.send_errors.length} error(s)` : ""}`;
    }
    return "";
  }

  function drawSteps() {
    const p = view.progress;
    $("lv-stepof").textContent = view.status === "completed" || view.status === "completed_with_errors"
      ? "All steps done" : `Step ${p.step_index} of ${p.total_steps}`;
    mount($("lv-steps"), STEPS.map((node, idx) => {
      const i = idx + 1;
      const st = stepState(i);
      const ms_ = node === "find_candidates" ? (p.node_ms.find_candidates || 0) + (p.node_ms.widen || 0) : p.node_ms[node];
      const mark = st === "done" ? icon("check") : st === "active" ? icon("loader", "spin") : st === "failed" ? icon("x")
        : st === "gate" ? icon("hourglass") : html`<span class="label-sm">${i}</span>`;
      const stateText = { done: "done", active: "in progress", failed: "failed", gate: "waiting for editor", pending: "queued" }[st];
      return html`<li class="step ${st}" ${st === "active" || st === "gate" || st === "failed" ? 'aria-current="step"' : ""}>
        <span class="marker" aria-hidden="true">${mark}</span>
        <span class="name">${i}. ${STEP_LABELS[node]} <span class="sr-only">(${stateText})</span></span>
        <span class="dur">${ms_ != null && st !== "pending" ? fmtMs(ms_) : st === "pending" ? "Queued" : ""}</span>
        ${(() => { const d = stepDetail(node, st); return d ? html`<div class="detail">${d}</div>` : ""; })()}
      </li>`;
    }));
  }

  function drawLedger() {
    const p = view.progress;
    const total = Math.max(p.total_candidates, s.vetted.size);
    $("lv-ledger-count").textContent = `${s.vetted.size} of ${total}`;
    $("lv-bar").style.width = total ? `${Math.round((s.vetted.size / total) * 100)}%` : "0%";
    $("lv-stream").innerHTML = (s.ended || !s.live && TERMINAL.has(view.status)
      ? html`${icon("check")} Stream closed` : html`<span class="pulse">●</span> Streaming verdicts`).s;
    if (!s.vetted.size) {
      mount($("lv-ledger"), html`<li class="state">${icon("hourglass")}<p>${view.status === "failed" && view.progress.step_index < 5
        ? "The run stopped before vetting started." : "Vetted candidates appear here as each conflict check finishes."}</p></li>`);
      return;
    }
    const items = [...s.order].reverse().map((cid) => {
      const v = s.vetted.get(cid);
      const fresh = s.fresh.has(cid);
      const rules = (v.rules || []).filter((r, i, a) => a.indexOf(r) === i);
      const ruleVerdict = (r) => (r === "R6" ? "UNVERIFIED" : RULES[r]?.verdict);
      return html`<li><a class="ledger-item ${fresh ? "fresh" : ""}" href="#/runs/${enc(rid)}/candidates/${enc(cid)}">
        <div class="stack-xs" style="min-width:0">
          <span class="who">${v.name}</span>
          <span class="inst">${v.institution || (cid.startsWith("unresolved:") ? "Not found in the author database" : "No current affiliation on record")}</span>
          <div class="chips">${rules.length ? rules.map((r) => ruleChip(r, ruleVerdict(r))) : html`<span class="chip v-CLEAR">${icon("check")}R1-R7 passed</span>`}</div>
        </div>
        <div class="right">${verdictBadge(v.verdict)}${v.overloaded ? overloadBadge() : ""}${v.competitor ? competitorBadge() : ""}
          ${v.active_reviews != null ? html`<span class="label-sm">${plural(v.active_reviews, "active review")}</span>` : ""}</div>
      </a></li>`;
    });
    mount($("lv-ledger"), items);
    s.fresh.clear();
  }

  function drawTelemetry() {
    const evs = s.events.filter((e) => e.type !== "candidate_vetted");
    $("lv-tele-count").textContent = String(evs.length);
    const t0 = s.events[0]?.ts || view.created_at;
    mount($("lv-tele-list"), evs.map((e) => html`<li>
      <span>+${((e.ts - t0)).toFixed(2)}s</span><span class="t-agent">${e.agent || "run"}</span>
      <span><span class="t-type">${e.type}</span> <span class="${e.data?.ok === false || e.type === "warning" ? "bad" : ""}">${summarize(e)}</span></span></li>`));
  }

  function topicsForm() {
    const t = view.topics || { topics: [], keywords: [], components: [] };
    const max = view.policy?.topics?.max_topics ?? 10;
    const lines = (xs) => xs.join("\n");
    return html`<form class="card stack-sm accent-top" id="topics-form" novalidate aria-labelledby="h-topics">
      <h2 id="h-topics" class="section-title">${icon("search")}Confirm the topics</h2>
      <p class="body-sm">The ${view.topics_provider === "offline" ? "offline extractor" : "AI"} suggested these. Edit, add or remove items (one per line),
        then confirm: the reviewer search uses exactly this list. Both versions are kept in the audit log.</p>
      <div class="field"><label for="tp-topics">Topics (1–${max})</label>
        <textarea class="textarea" id="tp-topics" rows="4">${lines(t.topics)}</textarea></div>
      <div class="field"><label for="tp-keywords">Keywords (1–${max})</label>
        <textarea class="textarea" id="tp-keywords" rows="5">${lines(t.keywords)}</textarea></div>
      <div class="field"><label for="tp-components">Paper components for expertise coverage (one per line, “kind: name”; kinds: ${KINDS.join(", ")})</label>
        <textarea class="textarea" id="tp-components" rows="4">${lines((t.components || []).map((c) => `${c.kind}: ${c.name}`))}</textarea></div>
      <p class="field-error" id="tp-err" role="alert" hidden></p>
      <button class="btn btn-primary btn-lg" type="submit">${icon("check")}Confirm topics</button>
    </form>`;
  }

  function drawCta() {
    const st = view.status;
    let cta = "";
    if (st === "awaiting_topics") {
      if ($("topics-form")) return;  // keep what the editor is typing
      mount($("lv-cta"), topicsForm());
      hydrateIcons($("lv-cta"));
      $("topics-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const f = e.currentTarget;
        const list = (id) => f.querySelector(id).value.split("\n").map((x) => x.trim()).filter(Boolean);
        const err = f.querySelector("#tp-err");
        const components = list("#tp-components").map((line) => {
          const m = line.match(/^([a-z]+)\s*:\s*(.+)$/i);
          return m && KINDS.includes(m[1].toLowerCase()) ? { kind: m[1].toLowerCase(), name: m[2].trim() } : { kind: "topic", name: line };
        });
        const btn = f.querySelector("[type=submit]");
        btn.disabled = true;
        try {
          await api.confirmTopics(rid, { topics: list("#tp-topics"), keywords: list("#tp-keywords"), components });
          announce("Topics confirmed. The reviewer search continues.");
          ctx.rerender();
        } catch (ex) { err.textContent = ex.message; err.hidden = false; btn.disabled = false; }
      });
      return;
    }
    if (st === "awaiting_approval") {
      cta = html`<a class="btn btn-primary btn-lg btn-block" href="#/runs/${enc(rid)}/review">${icon("shortlist")}Review shortlist (${view.shortlist.length})</a>`;
    } else if (st === "completed" || st === "completed_with_errors") {
      cta = html`<div class="row"><a class="btn btn-primary btn-lg grow" href="#/runs/${enc(rid)}/invitations">${icon("send")}View invitations</a>
        <a class="btn btn-lg" href="#/runs/${enc(rid)}/report">${icon("chart")}Report</a></div>`;
    } else if (st === "failed") {
      cta = html`<button class="btn btn-primary btn-lg btn-block" type="button" data-resume>${icon("refresh")}Resume from step ${view.progress.step_index}</button>`;
    } else {
      cta = html`<div class="banner info">${icon("loader", "spin")}<div>Agents are working. You can leave this page; the run continues in the background.</div></div>`;
    }
    const report = st !== "pending" && st !== "running" && st !== "completed" && st !== "completed_with_errors"
      ? html`<a class="btn-text navy" href="#/runs/${enc(rid)}/report">${icon("chart")}Run report</a>` : "";
    mount($("lv-cta"), html`<div class="stack-sm">${cta}${report}</div>`);
  }

  function drawAll() {
    if (destroyed) return;
    drawHeader(); drawBanners(); drawCounters(); drawSteps(); drawLedger(); drawTelemetry(); drawCta();
  }

  let rafPending = false;
  function schedule() {
    if (rafPending) return;
    rafPending = true;
    requestAnimationFrame(() => { rafPending = false; drawAll(); });
  }

  async function refresh() {
    try {
      view = await api.run(rid);
      schedule();
    } catch { /* transient; the next event retries */ }
  }
  function refreshSoon() { clearTimeout(refreshTimer); refreshTimer = setTimeout(refresh, 150); }

  // ------------------------------------------------------------ stream --
  function handle(ev) {
    s.events.push(ev);
    const d = ev.data || {};
    switch (ev.type) {
      case "candidate_vetted":
        if (!s.vetted.has(d.candidate)) s.order.push(d.candidate);
        s.vetted.set(d.candidate, d);
        if (s.live) {
          s.fresh.add(d.candidate);
          s.sinceAnnounce += 1;
          if (s.sinceAnnounce >= 5) { s.sinceAnnounce = 0; announce(`Vetted ${s.vetted.size} candidates`); }
        }
        break;
      case "candidates_found": s.found.push(d); refreshSoon(); break;
      case "node_start": case "node_end": case "route": case "widen": case "topics": case "shortlist":
      case "interrupt": case "approved": case "invitation": case "run_complete": case "vetting_summary":
        refreshSoon(); break;
      case "status":
        refreshSoon();
        if (s.live) announce(`Run status: ${d.status}`);
        break;
      case "warning":
        refreshSoon();
        if (s.live) announce(`Warning: ${d.message}`);
        break;
      default: break;
    }
    schedule();
  }

  function connect() {
    if (destroyed) return;
    s.ended = false;
    const es = new EventSource(`/api/runs/${enc(rid)}/events?after=${s.lastId}`);
    s.es = es;
    es.addEventListener("trace", (e) => {
      s.retry = 0;
      const id = Number(e.lastEventId);
      if (id && id <= s.lastId) return; // already seen (replay after reconnect)
      if (id) s.lastId = id;
      try { handle(JSON.parse(e.data)); } catch { /* malformed event: skip */ }
    });
    es.addEventListener("end", async (e) => {
      es.close();
      s.ended = true;
      let status = null;
      try { status = JSON.parse(e.data).status; } catch { /* ignore */ }
      await refresh();
      if (status === "awaiting_approval" && s.live) {
        announce("Screening finished. Opening the shortlist for review.");
        navTimer = setTimeout(() => { if (!destroyed) ctx.navigate(`#/runs/${enc(rid)}/review`); }, 1200);
      } else if (status) {
        announce(`Run ${status.replace(/_/g, " ")}`);
      }
      schedule();
    });
    es.onerror = () => {
      if (s.ended || destroyed) return;
      es.close();
      s.retry += 1;
      const wait = Math.min(10000, 1000 * 2 ** Math.min(s.retry - 1, 4));
      $("lv-stream").textContent = `Connection lost, reconnecting in ${Math.round(wait / 1000)} s`;
      reconnectTimer = setTimeout(connect, wait);
    };
  }

  // ------------------------------------------------------------ events --
  async function onClick(e) {
    const btn = e.target.closest("[data-resume]");
    if (!btn) return;
    main.querySelectorAll("[data-resume]").forEach((b) => { b.disabled = true; });
    try {
      await api.resume(rid);
      s.live = true;
      announce("Run resumed");
      await refresh();
      if (s.es) s.es.close();
      connect();
    } catch (err) {
      main.querySelectorAll("[data-resume]").forEach((b) => { b.disabled = false; });
      mount($("lv-banners"), html`<div class="banner danger" role="alert">${icon("triangle")}<div><span class="banner-title">Resume failed</span><p>${err.message}</p></div></div>`);
    }
  }
  main.addEventListener("click", onClick);
  tick = setInterval(() => { if (!TERMINAL.has(view.status)) drawHeader(); }, 1000);

  ctx.onCleanup(() => {
    destroyed = true;
    main.removeEventListener("click", onClick);
    if (s.es) s.es.close();
    clearTimeout(refreshTimer); clearTimeout(reconnectTimer); clearTimeout(navTimer); clearInterval(tick);
  });

  drawAll();
  connect();

}
