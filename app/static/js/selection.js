// Per-run reviewer selection shared by the Review page and the Dossier panel.
// Kept in sessionStorage so a reload does not lose the editor's work (best effort).
import { MIN_JUSTIFICATION } from "./constants.js";

const KEY = (rid) => `rg.sel.${rid}`;
const cache = new Map();
const listeners = new Set();

function load(rid) {
  if (cache.has(rid)) return cache.get(rid);
  let s = { ids: [], just: {} };
  try {
    const v = JSON.parse(sessionStorage.getItem(KEY(rid)) || "null");
    if (v && Array.isArray(v.ids)) s = { ids: v.ids, just: v.just || {} };
  } catch { /* storage unavailable */ }
  cache.set(rid, s);
  return s;
}
function save(rid) {
  try { sessionStorage.setItem(KEY(rid), JSON.stringify(cache.get(rid))); } catch { /* ignore */ }
  listeners.forEach((fn) => fn(rid));
}

export const selection = {
  get(rid) { return load(rid); },
  has(rid, cid) { return load(rid).ids.includes(cid); },
  set(rid, cid, on) {
    const s = load(rid);
    const has = s.ids.includes(cid);
    if (on && !has) s.ids.push(cid);
    if (!on && has) s.ids = s.ids.filter((x) => x !== cid);
    save(rid);
  },
  justify(rid, cid, text) { load(rid).just[cid] = text; save(rid); },
  justification(rid, cid) { return load(rid).just[cid] || ""; },
  clear(rid) { cache.set(rid, { ids: [], just: {} }); save(rid); },
  onChange(fn) { listeners.add(fn); return () => listeners.delete(fn); },
  // ids not present in `reports` (e.g. stale storage) are dropped
  prune(rid, reports) {
    const s = load(rid);
    const before = s.ids.length;
    s.ids = s.ids.filter((id) => reports[id] && reports[id].verdict !== "CONFLICT" && !id.startsWith("unresolved:"));
    if (s.ids.length !== before) save(rid);
  },
};

export const needsOverride = (rep) => rep && (rep.verdict === "FLAG" || rep.verdict === "UNVERIFIED");
export const justOk = (text) => (text || "").trim().length >= MIN_JUSTIFICATION;
