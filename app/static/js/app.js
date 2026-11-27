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
import * as login from "./views/login.js";
import * as reviewer from "./views/reviewer.js";
import * as declarations from "./views/declarations.js";

// role: who may open the page (the server enforces the same rule on every API call).
const ROUTES = [
  { re: /^\/my$/, view: reviewer, nav: "my", title: "My reviews", role: "reviewer" },
  { re: /^\/my\/invitations\/([^/]+)$/, view: reviewer, nav: "my", title: "Invitation", role: "reviewer", names: ["iid"] },
  { re: /^\/queue$/, view: queue, nav: "queue", title: "Editorial queue" },
  { re: /^\/manuscripts\/new$/, view: newMs, nav: "new", title: "New manuscript" },
  { re: /^\/manuscripts\/([^/]+)$/, view: manuscript, nav: "queue", title: "Manuscript", names: ["id"] },
  { re: /^\/runs\/([^/]+)$/, view: live, nav: "pipeline", title: "Live pipeline", names: ["id"] },
  { re: /^\/runs\/([^/]+)\/review$/, view: review, nav: "shortlist", title: "Review shortlist", names: ["id"] },
  { re: /^\/runs\/([^/]+)\/candidates\/(.+)$/, view: review, nav: "shortlist", title: "Reviewer dossier", names: ["id", "cid"] },
  { re: /^\/runs\/([^/]+)\/invitations$/, view: invitations, nav: "shortlist", title: "Invitations", names: ["id"] },
  { re: /^\/runs\/([^/]+)\/report$/, view: report, nav: "pipeline", title: "Run report", names: ["id"] },
  { re: /^\/declarations$/, view: declarations, nav: "declarations", title: "Declarations" },
  { re: /^\/declarations\/([^/]+)$/, view: declarations, nav: "declarations", title: "Declaration case", names: ["cid"] },
  { re: /^\/policy$/, view: policy, nav: "policy", title: "Policy" },
  { re: /^\/audit$/, view: audit, nav: "audit", title: "Audit log" },
];

const main = document.getElementById("main");
let me = null; // { user, demo_mode }
let demoMode = false;
let dataset = null; // { source: "openalex" | "synthetic", queries }
const home = () => (me?.user?.role === "reviewer" ? "#/my" : "#/queue");
let current = null; // { route, key, instance, cleanups }
let lastPath = null; // popstate and hashchange both fire for hash links; route once per path

function parse() {
  const path = decodeURI(location.hash.replace(/^#/, "")) || home().slice(1);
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
  if (!me) return;
  const path = location.hash || home();
  if (!force && path === lastPath) return;
  lastPath = path;
  const found = parse();
  if (!found) { navigate(home(), { replace: true }); return; }
  const { route: r, params } = found;
  if ((r.role || "editor") !== me.user.role) { navigate(home(), { replace: true }); return; }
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
    // Stop the old view's streams and timers first, or it keeps drawing into the replaced page.
    rerender: () => { cleanup(); current = null; route(true); },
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

// ------------------------------------------------------------- session --
function esc(s) { return String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`); }

async function userMenu() {
  const u = me.user;
  let demo = "";
  if (me.demo_mode) {
    const users = await api.demoUsers().catch(() => []);
    demo = `<label class="demo-switch"><span class="label-sm">Demo: view as</span>
      <select class="select" id="demo-switch">${users.map((x) => `<option value="${esc(x.username)}" ${x.username === u.username ? "selected" : ""}>${esc(x.name)} (${x.role === "editor" ? (x.is_senior ? "editor-in-chief" : "editor") : "reviewer"})</option>`).join("")}</select></label>`;
  }
  const ds = me.dataset?.source === "openalex"
    ? `<span class="chip dataset-chip" title="Real data imported from OpenAlex${me.dataset.queries?.length ? `: ${esc(me.dataset.queries.join(", "))}` : ""}">Data: OpenAlex</span>`
    : `<span class="chip dataset-chip" title="Synthetic sample data">Data: synthetic</span>`;
  const html = `${ds}<span class="who"><strong>${esc(u.name)}</strong><span class="label-sm">${u.role === "editor" ? (u.is_senior ? "Editor-in-chief" : "Editor") : "Reviewer"}</span></span>
    ${demo}<button class="btn btn-sm" type="button" data-logout>Sign out</button>`;
  for (const id of ["side-user", "top-user"]) document.getElementById(id).innerHTML = html;
}

function showSignedIn() {
  document.body.dataset.role = me.user.role;
  document.body.classList.remove("signed-out");
  userMenu();
  if (me.user.role === "editor") {
    api.policy().then((p) => {
      const el = document.getElementById("journal-name");
      if (el && p?.journal) el.textContent = p.journal;
    }).catch(() => { /* sidebar label stays generic */ });
  }
  lastPath = null;
  route(true);
}

function showLogin(message = "") {
  me = null;
  cleanup();
  current = null;
  document.body.dataset.role = "";
  document.body.classList.add("signed-out");
  document.title = "Sign in · ReviewGuard";
  login.render({ main, message, demoMode, onSignedIn: (res) => { me = { demo_mode: demoMode, dataset, ...res }; showSignedIn(); } });
}

document.addEventListener("click", async (e) => {
  if (e.target.closest("[data-logout]")) {
    await api.logout().catch(() => {});
    history.replaceState(null, "", "#/");
    showLogin("You are signed out.");
  }
});
document.addEventListener("change", async (e) => {
  if (e.target.id === "demo-switch") {
    const res = await api.demoSwitch(e.target.value).catch(() => null);
    if (res) { me = { ...me, user: res.user }; history.replaceState(null, "", home()); showSignedIn(); }
  }
});
window.addEventListener("rg:signed-out", () => { if (me) showLogin("Your session has ended. Please sign in again."); });

hydrateIcons(document);
updateRunLinks();
api.me().then((res) => {
  demoMode = Boolean(res.demo_mode);
  dataset = res.dataset || null;
  if (res.user) { me = res; showSignedIn(); } else showLogin();
}).catch(() => showLogin());
