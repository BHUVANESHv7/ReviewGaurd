// ReviewGuard single-page app: hash router, navigation state, view lifecycle.
import { api } from "./api.js";
import { hydrateIcons, store } from "./util.js";
import * as queue from "./views/queue.js";
import * as newMs from "./views/new_manuscript.js";
import * as manuscript from "./views/manuscript.js";
import * as live from "./views/live.js";
import * as review from "./views/review.js";
import * as invitations from "./views/invitations.js";
import * as report from "./views/report.js";
import * as policy from "./views/policy.js";
import * as audit from "./views/audit.js";

const ROUTES = [
  { re: /^\/queue$/, view: queue, nav: "queue", title: "Editorial queue" },
  { re: /^\/manuscripts\/new$/, view: newMs, nav: "new", title: "New manuscript" },
  { re: /^\/manuscripts\/([^/]+)$/, view: manuscript, nav: "queue", title: "Manuscript", names: ["id"] },
  { re: /^\/runs\/([^/]+)$/, view: live, nav: "pipeline", title: "Live pipeline", names: ["id"] },
  { re: /^\/runs\/([^/]+)\/review$/, view: review, nav: "shortlist", title: "Review shortlist", names: ["id"] },
  { re: /^\/runs\/([^/]+)\/candidates\/(.+)$/, view: review, nav: "shortlist", title: "Reviewer dossier", names: ["id", "cid"] },
  { re: /^\/runs\/([^/]+)\/invitations$/, view: invitations, nav: "shortlist", title: "Invitations", names: ["id"] },
  { re: /^\/runs\/([^/]+)\/report$/, view: report, nav: "pipeline", title: "Run report", names: ["id"] },
  { re: /^\/policy$/, view: policy, nav: "policy", title: "Policy" },
  { re: /^\/audit$/, view: audit, nav: "audit", title: "Audit log" },
];

const main = document.getElementById("main");
let current = null; // { route, key, instance, cleanups }
let lastPath = null; // popstate and hashchange both fire for hash links; route once per path

function parse() {
  const path = decodeURI(location.hash.replace(/^#/, "")) || "/queue";
  for (const route of ROUTES) {
    const m = path.match(route.re);
    if (m) {
      const params = {};
      (route.names || []).forEach((n, i) => { params[n] = decodeURIComponent(m[i + 1]); });
      return { route, params };
    }
  }
  return null;
}

export function navigate(hash, { replace = false } = {}) {
  if (replace) history.replaceState(null, "", hash);
  else history.pushState(null, "", hash);
  route();
}

export function rememberRun(runId) {
  if (runId) store.set("rg.lastRun", runId);
  updateRunLinks();
}

function updateRunLinks() {
  const rid = store.get("rg.lastRun");
  document.querySelectorAll("[data-run-link]").forEach((a) => {
    if (!rid) {
      a.setAttribute("href", "#/queue");
      a.title = "No run yet: start one from the queue";
      return;
    }
    const suffix = a.dataset.runLink === "review" ? "/review" : "";
    a.setAttribute("href", `#/runs/${encodeURIComponent(rid)}${suffix}`);
    a.removeAttribute("title");
  });
}

function setNav(nav) {
  document.querySelectorAll("[data-nav]").forEach((a) => {
    if (a.dataset.nav === nav) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
}

function cleanup() {
  if (!current) return;
  for (const fn of current.cleanups) { try { fn(); } catch { /* ignore */ } }
  current.cleanups = [];
}

async function route(force = false) {
  const path = location.hash || "#/queue";
  if (!force && path === lastPath) return;
  lastPath = path;
  const found = parse();
  if (!found) { navigate("#/queue", { replace: true }); return; }
  const { route: r, params } = found;
  setNav(r.nav);
  document.title = `${r.title} · ReviewGuard`;
  const key = r.view.key ? r.view.key(params) : null;
  // Same view instance (e.g. review <-> dossier panel of one run): update in place.
  if (current && key && current.key === key && current.instance?.update) {
    current.route = r;
    current.instance.update(params);
    return;
  }
  cleanup();
  const cleanups = [];
  const ctx = {
    main, params, navigate,
    onCleanup: (fn) => cleanups.push(fn),
    rerender: () => { current = null; route(true); },
  };
  current = { route: r, key, instance: null, cleanups };
  window.scrollTo(0, 0);
  if (params.id && r.names?.[0] === "id" && r.re.source.includes("runs")) rememberRun(params.id);
  try {
    const instance = await r.view.render(ctx);
    if (current && current.cleanups === cleanups) current.instance = instance || null;
  } catch (e) {
    console.error(e); // eslint-disable-line no-console
  }
  hydrateIcons(main);
  // Move focus to the new page heading for screen-reader and keyboard users (not on in-place updates).
  const h1 = main.querySelector("h1");
  if (h1 && document.activeElement === document.body) { h1.tabIndex = -1; h1.focus({ preventScroll: true }); }
}

// Delegated "retry" for error states.
main.addEventListener("click", (e) => {
  if (e.target.closest("[data-action='retry']")) { current = null; route(true); }
});

window.addEventListener("popstate", () => route());
window.addEventListener("hashchange", () => route());

hydrateIcons(document);
updateRunLinks();
api.policy().then((p) => {
  const el = document.getElementById("journal-name");
  if (el && p?.journal) el.textContent = p.journal;
}).catch(() => { /* sidebar label stays generic */ });
route();
