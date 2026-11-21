// #/runs/{id}/report: totals, time per step (inline SVG), tool and LLM tables, event timeline.
import { api } from "../api.js";
import {
  STEP_LABELS, emptyState, enc, errorState, fmtClock, fmtMs, fmtNum, html, icon, loading, mount, raw, statusPill,
} from "../util.js";
import { summarize } from "./telemetry.js";

const ORDER = ["load_manuscript", "extract_topics", "resolve_authors", "find_candidates", "widen", "vet_candidates",
  "rank_candidates", "send_invitations"];

function barChart(nodeMs) {
  const rows = ORDER.filter((k) => nodeMs[k] != null).map((k) => ({ k, v: nodeMs[k] }));
  Object.keys(nodeMs).filter((k) => !ORDER.includes(k)).forEach((k) => rows.push({ k, v: nodeMs[k] }));
  if (!rows.length) return html`<p class="muted">No step has finished yet.</p>`;
  const max = Math.max(...rows.map((r) => r.v), 1);
  const rowH = 30; const labelW = 190; const w = 640; const valW = 70; const barW = w - labelW - valW;
  const h = rows.length * rowH + 8;
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const bars = rows.map((r, i) => {
    const y = i * rowH + 4;
    const bw = Math.max(2, (r.v / max) * barW);
    return `<text x="0" y="${y + 17}">${esc(STEP_LABELS[r.k] || r.k)}</text>
      <rect class="bar ${r.k === "vet_candidates" ? "vet" : ""}" x="${labelW}" y="${y + 5}" width="${bw.toFixed(1)}" height="16" rx="2"><title>${esc(STEP_LABELS[r.k] || r.k)}: ${esc(fmtMs(r.v))}</title></rect>
      <text x="${(labelW + bw + 6).toFixed(1)}" y="${y + 17}">${esc(fmtMs(r.v))}</text>`;
  }).join("");
  return raw(`<svg class="chart" viewBox="0 0 ${w} ${h}" width="100%" role="img" aria-label="Time per step in milliseconds"
    preserveAspectRatio="xMinYMin meet"><line class="grid" x1="${labelW}" x2="${labelW}" y1="0" y2="${h}"/>${bars}</svg>`);
}

export async function render(ctx) {
  const { main, params } = ctx;
  const rid = params.id;
  mount(main, loading("Loading report"));
  let rep, trace, view;
  try {
    [rep, trace, view] = await Promise.all([api.report(rid), api.trace(rid), api.run(rid)]);
  } catch (e) {
    mount(main, html`<h1 class="t-lg">Run report</h1>${e.status === 404 ? emptyState("Run not found", `There is no run ${rid}.`) : errorState(e)}`);
    return;
  }
  const t = rep.totals;
  const tokens = (t.input_tokens || 0) + (t.output_tokens || 0);
  const t0 = trace[0]?.ts || view.created_at;
  const shown = trace.filter((e) => e.type !== "candidate_vetted");
  const vetted = trace.length - shown.length;

  mount(main, html`
  <header class="page-head">
    <a class="back-link" href="#/runs/${enc(rid)}">${icon("arrowLeft")}Pipeline</a>
    <div class="eyebrow"><span class="chip chip-id">${view.manuscript_id}</span><span class="label-sm">${rid}</span>${statusPill(view.status)}</div>
    <h1 class="t-xl">Run report</h1>
  </header>
  <div class="stack">
    <div class="tiles four" style="--n:4">
      <div class="tile"><span class="label">Wall time</span><span class="num">${fmtNum(t.wall_seconds, 1)}<small>s</small></span></div>
      <div class="tile"><span class="label">Tool calls</span><span class="num">${fmtNum(t.tool_calls)}</span></div>
      <div class="tile ${t.tool_retries ? "warn" : ""}"><span class="label">Retries</span><span class="num">${fmtNum(t.tool_retries)}</span></div>
      <div class="tile ${t.tool_failures ? "err" : ""}"><span class="label">Tool failures</span><span class="num">${fmtNum(t.tool_failures)}</span></div>
      <div class="tile"><span class="label">LLM calls</span><span class="num">${fmtNum(t.llm_calls)}</span></div>
      <div class="tile"><span class="label">Tokens in / out</span><span class="num" style="font-size:18px">${fmtNum(t.input_tokens)} / ${fmtNum(t.output_tokens)}</span></div>
      <div class="tile"><span class="label">Total tokens</span><span class="num">${fmtNum(tokens)}</span></div>
      <div class="tile"><span class="label">Est. cost</span><span class="num">$${fmtNum(t.cost_usd, 4)}</span></div>
    </div>
    <p class="help">Wall time runs from creation to the last update, including any time waiting for editor approval. Costs are estimates from app/observability.py.</p>

    <div class="grid-12">
      <section class="card col-7 stack-sm" aria-labelledby="h-chart">
        <h2 id="h-chart" class="section-title">${icon("chart")}Time per step</h2>
        ${barChart(rep.node_ms)}
      </section>
      <section class="card col-5 stack-sm" aria-labelledby="h-llm">
        <h2 id="h-llm" class="section-title">${icon("terminal")}LLM calls</h2>
        ${rep.per_agent_llm.length ? html`<div class="table-wrap"><table class="data">
          <thead><tr><th scope="col">Agent</th><th scope="col">Provider</th><th scope="col" class="num">Tokens</th><th scope="col" class="num">Cost</th></tr></thead>
          <tbody>${rep.per_agent_llm.map((r) => html`<tr class="${r.failures ? "bad" : ""}"><td>${r.agent}</td>
            <td>${r.provider}<br><span class="mono body-sm muted">${r.model}</span></td>
            <td class="num">${fmtNum(r.input_tokens)} in<br>${fmtNum(r.output_tokens)} out</td><td class="num">$${fmtNum(r.cost_usd, 4)}</td></tr>`)}</tbody>
        </table></div><p class="help">“offline” means the deterministic fallback ran (no API key or all providers failed); token counts are estimated.</p>`
          : html`<p class="muted">No LLM calls recorded.</p>`}
      </section>
    </div>

    <section class="stack-sm" aria-labelledby="h-tools">
      <h2 id="h-tools" class="section-title">${icon("pipeline")}MCP tool calls</h2>
      ${rep.per_tool.length ? html`<div class="table-wrap"><table class="data">
        <thead><tr><th scope="col">Server</th><th scope="col">Tool</th><th scope="col" class="num">Calls</th><th scope="col" class="num">Avg latency</th>
          <th scope="col" class="num">Max latency</th><th scope="col" class="num">Retries</th><th scope="col" class="num">Failures</th></tr></thead>
        <tbody>${rep.per_tool.map((r) => html`<tr class="${r.failures ? "bad" : ""}"><td class="mono">${r.server}</td><td class="mono">${r.tool}</td>
          <td class="num">${r.calls}</td><td class="num">${fmtMs(r.avg_latency_ms)}</td><td class="num">${fmtMs(r.max_latency_ms)}</td>
          <td class="num">${r.retries}</td><td class="num">${r.failures}</td></tr>`)}</tbody>
      </table></div>` : html`<p class="muted">No tool calls recorded.</p>`}
    </section>

    <details class="disclosure" open>
      <summary><span class="section-title">${icon("clock")}Event timeline (${shown.length} events${vetted ? `, plus ${vetted} candidate verdicts` : ""})</span>${icon("chevronDown", "chev")}</summary>
      <div class="body"><ol class="timeline">${shown.map((e) => html`<li class="k-${e.type === "status" && e.data?.status === "failed" ? "failed" : e.type}">
        <span class="ts" title="${fmtClock(e.ts)}">+${(e.ts - t0).toFixed(2)}s</span>
        <span class="ty">${e.type}<span class="ag muted" style="font-weight:400"> ${e.agent || ""}</span></span>
        <span class="tx wrap-any">${summarize(e)}</span></li>`)}</ol></div>
    </details>
  </div>`);
}
