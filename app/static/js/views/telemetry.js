// One-line, human-readable summaries of trace events (live telemetry and the report timeline).
import { STEP_LABELS, fmtMs, plural } from "../util.js";

export function summarize(ev) {
  const d = ev.data || {};
  switch (ev.type) {
    case "node_start": return `${STEP_LABELS[ev.agent] || ev.agent} started`;
    case "node_end": return `${STEP_LABELS[ev.agent] || ev.agent} finished in ${fmtMs(d.duration_ms)}`;
    case "route": return `${ev.agent} → ${d.next}`;
    case "widen": return `Widen round ${d.round}: ${d.reason}`;
    case "llm_call": return `${d.provider}/${d.model} · ${d.input_tokens} in / ${d.output_tokens} out · ${fmtMs(d.latency_ms)}${d.ok ? "" : ` · failed: ${d.error}`}`;
    case "tool_call": return `${d.server}.${d.tool} · ${plural(d.attempts, "attempt")} · ${fmtMs(d.latency_ms)}${d.ok ? "" : ` · ${d.error}`}`;
    case "mcp_connected": return `${d.server || "MCP server"} connected${d.tools ? ` (${d.tools.length} tools)` : ""}`;
    case "status": return `status → ${d.status}${d.resume_from ? ` (from ${d.resume_from})` : ""}${d.error ? `: ${d.error}` : ""}`;
    case "warning": return d.message || "warning";
    case "topics": return `Topics (${d.provider}): ${(d.topics || []).join(", ")}`;
    case "candidates_found": return `${d.count} candidates (pool ${d.top_k}, round ${d.widen_round}, ${d.method})`;
    case "vetting_summary": return `Verdicts ${Object.entries(d.counts || {}).map(([k, v]) => `${k} ${v}`).join(", ")}; usable ${d.usable}`;
    case "shortlist": return `Shortlist of ${(d.shortlist || []).length} (${d.provider})`;
    case "interrupt": return "Paused: waiting for editor approval";
    case "approved": return `Approved by ${d.editor}: ${(d.reviewer_ids || []).length} reviewer(s), ${(d.override_ids || []).length} override(s)`;
    case "invitation": return `Invitation ${d.status} for ${d.reviewer}`;
    case "run_complete": return `Run complete: ${d.status}`;
    case "revetted": return `Re-vetted ${d.candidate}: ${d.before} → ${d.after}`;
    case "conflict_resolved": return `${d.candidate}: kept ${d.kept} (${d.rule})`;
    default: return JSON.stringify(d).slice(0, 160);
  }
}
