// Shared helpers: XSS-safe templating, icons, verdict/rule vocabulary, formatting, UI states.

// ------------------------------------------------------------ templating --
// `html` escapes every interpolated value unless it is itself the output of `html`/`raw`.
class Raw { constructor(s) { this.s = s; } toString() { return this.s; } }
export const raw = (s) => new Raw(String(s));

const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;" };
export const esc = (v) => String(v).replace(/[&<>"'`]/g, (c) => ESC[c]);

function part(v) {
  if (v === null || v === undefined || v === false) return "";
  if (v instanceof Raw) return v.s;
  if (Array.isArray(v)) return v.map(part).join("");
  return esc(v);
}

export function html(strings, ...values) {
  let out = strings[0];
  for (let i = 0; i < values.length; i++) out += part(values[i]) + strings[i + 1];
  return new Raw(out);
}

export function mount(el, tpl) { el.innerHTML = part(tpl); }

// ----------------------------------------------------------------- icons --
// Hand-drawn 24px stroke icons (no network dependency).
const P = {
  shield: '<path d="M12 3 5 6v5c0 4.4 3 8.4 7 10 4-1.6 7-5.6 7-10V6z"/>',
  inbox: '<path d="M4 13h4l1.5 3h5L16 13h4"/><path d="M5 5h14l1 8v6H4v-6z"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  pipeline: '<rect x="3" y="4" width="6" height="5" rx="1"/><rect x="15" y="4" width="6" height="5" rx="1"/><rect x="9" y="15" width="6" height="5" rx="1"/><path d="M6 9v3h12V9M12 12v3"/>',
  shortlist: '<path d="M4 6h10M4 12h10M4 18h6"/><path d="m15 17 2 2 4-4"/>',
  policy: '<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
  audit: '<path d="M7 3h8l4 4v14H7z"/><path d="M15 3v4h4M10 12h6M10 16h6"/><path d="M4 7v14h3" opacity=".6"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  checkCircle: '<circle cx="12" cy="12" r="9"/><path d="m8 12.5 3 3 5-6"/>',
  triangle: '<path d="M12 4 2.8 20h18.4z"/><path d="M12 10v4.5M12 17.5v.01"/>',
  question: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.6 2.6 0 0 1 5 .9c0 1.7-2.5 2.2-2.5 3.8M12 17.5v.01"/>',
  octagonX: '<path d="M8.2 3h7.6L21 8.2v7.6L15.8 21H8.2L3 15.8V8.2z"/><path d="m9 9 6 6M15 9l-6 6"/>',
  cycle: '<path d="M20 12a8 8 0 0 1-14.5 4.6M4 12a8 8 0 0 1 14.5-4.6"/><path d="M19 3v4.5h-4.5M5 21v-4.5h4.5"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.4-4.4"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
  play: '<path d="M7 4.5v15l12-7.5z"/>',
  eye: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  arrowRight: '<path d="M5 12h14M13 6l6 6-6 6"/>',
  arrowLeft: '<path d="M19 12H5M11 6l-6 6 6 6"/>',
  chevronDown: '<path d="m6 9 6 6 6-6"/>',
  chevronRight: '<path d="m9 6 6 6-6 6"/>',
  users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.6-3.6 3.2-5.5 6.5-5.5s5.9 1.9 6.5 5.5"/><path d="M16 4.6a3.5 3.5 0 0 1 0 6.8M18 14.8c2 .6 3.2 2.4 3.5 5.2"/>',
  user: '<circle cx="12" cy="8" r="4"/><path d="M4 21c.8-4 4-6 8-6s7.2 2 8 6"/>',
  file: '<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5M10 13h6M10 17h6"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
  mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3.5 6 8.5 7 8.5-7"/>',
  send: '<path d="M21 3 10 14M21 3l-7 18-4-7-7-4z"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  terminal: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.01"/>',
  external: '<path d="M14 4h6v6M20 4l-9 9"/><path d="M18 14v6H4V6h6"/>',
  loader: '<path d="M12 3a9 9 0 1 0 9 9"/>',
  widen: '<path d="M3 12h18M7 8l-4 4 4 4M17 8l4 4-4 4"/>',
  hourglass: '<path d="M6 3h12M6 21h12M7 3c0 5 10 5 10 9s-10 4-10 9M17 3c0 5-10 5-10 9"/>',
  gavel: '<path d="m14 4 6 6M10 8l6 6M12 6l-4 4 4 4 4-4zM3 21l6-6"/>',
  book: '<path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2z"/><path d="M4 19V5"/>',
  id: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="11" r="2"/><path d="M6 16c.5-1.5 1.6-2.2 3-2.2s2.5.7 3 2.2M15 10h3M15 14h3"/>',
  building: '<path d="M4 21V7l8-4 8 4v14"/><path d="M9 21v-5h6v5M8 10h.01M12 10h.01M16 10h.01M8 13h.01M12 13h.01M16 13h.01"/>',
  trash: '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>',
  chart: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
  filter: '<path d="M3 5h18l-7 8v6l-4 2v-8z"/>',
};
export function icon(name, cls = "") {
  return raw(`<svg class="icon ${cls}" viewBox="0 0 24 24" aria-hidden="true" focusable="false">${P[name] || P.info}</svg>`);
}
export function hydrateIcons(root = document) {
  root.querySelectorAll("[data-icon]").forEach((el) => {
    if (!el.firstElementChild) el.insertAdjacentHTML("afterbegin", icon(el.dataset.icon).s);
  });
}

// -------------------------------------------------------- vocabulary -----
export const SOURCE_LABEL = { search: "Search match", suggested: "Author-suggested", component: "Component match" };
export const VERDICT_ICON = { CLEAR: "check", FLAG: "triangle", UNVERIFIED: "question", CONFLICT: "octagonX", OVERLOADED: "cycle" };
export function verdictBadge(v, extra = "") {
  const label = v === "UNVERIFIED" ? "Unverified" : v.charAt(0) + v.slice(1).toLowerCase();
  return html`<span class="badge v-${v}">${icon(VERDICT_ICON[v] || "info")}<span>${label}${extra ? raw(` &middot; ${esc(extra)}`) : ""}</span></span>`;
}
export function overloadBadge() {
  return html`<span class="badge v-OVERLOADED">${icon("cycle")}<span>Overloaded</span></span>`;
}
export const COMPETITOR_TEXT = "Recent work closely overlaps this manuscript: possible competitor. Editor to judge.";
export function competitorBadge() {
  return html`<span class="badge v-COMPETITOR" title="${COMPETITOR_TEXT}">${icon("users")}<span>Possible competitor</span></span>`;
}

// Real rule meanings (app/conflict/rules.py). `short` is for chips; `title` for matrices.
export const RULES = {
  R1: { short: "Recent co-author", title: "Recent co-authorship", verdict: "CONFLICT",
        help: (p) => `Co-authored a paper with a manuscript author within ${p?.coauthor_window_years ?? "N"} years` },
  R2: { short: "Same institution", title: "Same current institution", verdict: "CONFLICT",
        help: () => "Currently at the same institution as a manuscript author" },
  R3: { short: "Shared institution", title: "Shared institution within window", verdict: "FLAG",
        help: (p) => `Was at the same institution as a manuscript author within ${p?.institution_window_years ?? "N"} years` },
  R4: { short: "Shared co-authors", title: "Shares recent co-authors", verdict: "FLAG",
        help: (p) => `Shares ${p?.second_degree_min_shared ?? "N"} or more recent co-authors with a manuscript author` },
  R5: { short: "Is an author", title: "Is a manuscript author", verdict: "CONFLICT",
        help: () => "The candidate is one of the manuscript's authors" },
  R6: { short: "Data missing", title: "Data missing or ambiguous", verdict: "UNVERIFIED",
        help: () => "Not found, no affiliation, same-name record without ORCID, a failed lookup, or an unresolved manuscript author" },
  R7: { short: "Suggested email", title: "Suggested-reviewer email", verdict: "FLAG",
        help: () => "Author-suggested reviewer given with a free-mail or mismatched email domain" },
  R8: { short: "Overloaded", title: "Review load", verdict: "OVERLOADED",
        help: (p) => `${p?.max_active_reviews ?? "N"} or more active reviews: shown, but not ranked (a badge, not a verdict)` },
  R9: { short: "Competitor", title: "Possible competitor", verdict: "FLAG",
        help: (p) => `At least ${p?.competitor_check?.min_papers ?? "N"} papers from the last ${p?.competitor_check?.window_years ?? "N"} years closely overlap the manuscript (only a rule when the policy says so)` },
};
export function ruleChip(id, verdict) {
  const r = RULES[id];
  const v = verdict || r?.verdict || "NEUTRAL";
  return html`<span class="chip v-${v}" title="${r ? r.help() : id}">${id}${r ? raw(` &middot; ${esc(r.short)}`) : ""}</span>`;
}

export const STATUS_LABEL = {
  pending: "Queued", running: "Running", awaiting_approval: "Awaiting approval", awaiting_topics: "Confirm topics",
  completed: "Invitations sent",
  completed_with_errors: "Sent with errors", failed: "Failed",
};
const STATUS_ICON = { pending: "clock", running: "loader", awaiting_approval: "hourglass", awaiting_topics: "search", completed: "checkCircle",
  completed_with_errors: "triangle", failed: "triangle" };
export function statusPill(status) {
  if (!status) return html`<span class="status s-none">${icon("file")}<span>Not screened</span></span>`;
  const spin = status === "running" ? "spin" : "";
  return html`<span class="status s-${status}">${icon(STATUS_ICON[status] || "info", spin)}<span>${STATUS_LABEL[status] || status}</span></span>`;
}

export const STEP_LABELS = {
  load_manuscript: "Load manuscript", extract_topics: "Extract topics", resolve_authors: "Identify manuscript authors",
  find_candidates: "Find candidate reviewers", vet_candidates: "Check conflicts (R1-R8)", rank_candidates: "Rank usable candidates",
  approval: "Editor approval", send_invitations: "Send invitations", widen: "Widen search", confirm_topics: "Confirm topics",
};
export const STEPS = ["load_manuscript", "extract_topics", "resolve_authors", "find_candidates", "vet_candidates",
  "rank_candidates", "approval", "send_invitations"];

// ------------------------------------------------------------ formatting --
export function initials(name = "") {
  const parts = name.replace(/[^\p{L}\s'-]/gu, " ").trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "?";
  return ((parts[0][0] || "") + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase();
}
export function avatar(name, size = "") { return html`<span class="avatar ${size}" aria-hidden="true">${initials(name)}</span>`; }
export const fmtMs = (ms) => (ms == null ? "" : ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)} s`);
export const fmtNum = (n, d = 0) => (n == null ? "–" : Number(n).toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d }));
export const fmtScore = (n) => (n == null ? "–" : Number(n).toFixed(2));
export function fmtTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}
export function fmtClock(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
export function ago(ts) {
  if (!ts) return "";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return fmtTime(ts);
}
export const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;
export const enc = encodeURIComponent;

// --------------------------------------------------------------- states --
export function loading(label = "Loading") {
  return html`<div class="stack" aria-busy="true"><span class="sr-only">${label}…</span>
    <div class="skeleton sk-line" style="width:40%"></div><div class="skeleton sk-line" style="width:65%"></div>
    <div class="skeleton sk-card"></div><div class="skeleton sk-card"></div></div>`;
}
export function emptyState(title, body, action = "") {
  return html`<div class="state">${icon("inbox")}<h3>${title}</h3><p>${body}</p>${action}</div>`;
}
export function errorState(err, retryLabel = "Try again") {
  const msg = err?.message || String(err);
  return html`<div class="state error" role="alert">${icon("triangle")}<h3>Something went wrong</h3>
    <p class="wrap-any">${msg}</p><button class="btn" type="button" data-action="retry">${icon("refresh")}${retryLabel}</button></div>`;
}

// ------------------------------------------------------------ live region --
let liveTimer = null;
export function announce(msg) {
  const el = document.getElementById("live");
  if (!el) return;
  clearTimeout(liveTimer);
  el.textContent = "";
  liveTimer = setTimeout(() => { el.textContent = msg; }, 50);
}
let toastTimer = null;
export function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 3200);
}

// --------------------------------------------------------- local storage --
export const store = {
  get(k, d = null) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
  del(k) { try { localStorage.removeItem(k); } catch { /* ignore */ } },
};

// Prompt-injection banner copy (fixed wording).
export const INJECTION_TEXT = "Instruction-like text found in the manuscript. Treated as data; conflict rules are unaffected.";
export const isInjectionWarning = (w) => /prompt injection/i.test(w);
