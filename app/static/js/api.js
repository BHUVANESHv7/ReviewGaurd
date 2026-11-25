// Thin fetch wrapper. Non-2xx responses throw ApiError with the server's {error, details}.

export class ApiError extends Error {
  constructor(status, message, details) {
    super(message);
    this.status = status;
    this.details = details;
  }
}

async function request(method, url, body) {
  let res;
  try {
    res = await fetch(url, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : {},
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch (e) {
    throw new ApiError(0, "Cannot reach the ReviewGuard server. Is it running?");
  }
  let data = null;
  const text = await res.text();
  if (text) {
    try { data = JSON.parse(text); } catch { data = { error: text }; }
  }
  if (res.status === 401 && !url.startsWith("/api/auth/login")) {
    window.dispatchEvent(new CustomEvent("rg:signed-out"));  // the app shows the sign-in screen
  }
  if (!res.ok) {
    const msg = data?.error || `${res.status} ${res.statusText}`;
    throw new ApiError(res.status, msg, data?.details);
  }
  return data;
}

const enc = encodeURIComponent;
export const api = {
  manuscripts: () => request("GET", "/api/manuscripts"),
  manuscript: (id) => request("GET", `/api/manuscripts/${enc(id)}`),
  createManuscript: (body) => request("POST", "/api/manuscripts", body),
  setConsent: (mid, ai_consent, note) => request("POST", `/api/manuscripts/${enc(mid)}/consent`, { ai_consent, note }),
  policy: () => request("GET", "/api/policy"),
  savePolicy: (body, editor) => request("PUT", `/api/policy${editor ? `?editor=${enc(editor)}` : ""}`, body),
  runs: (manuscriptId) => request("GET", `/api/runs${manuscriptId ? `?manuscript_id=${enc(manuscriptId)}` : ""}`),
  run: (id) => request("GET", `/api/runs/${enc(id)}`),
  startRun: (manuscript_id, policy_overrides) => request("POST", "/api/runs", { manuscript_id, policy_overrides }),
  approve: (id, body) => request("POST", `/api/runs/${enc(id)}/approve`, body),
  resume: (id) => request("POST", `/api/runs/${enc(id)}/resume`, {}),
  sendChecklist: (id, selection) => request("GET", `/api/runs/${enc(id)}/send-checklist?selection=${enc(JSON.stringify(selection))}`),
  confirmTopics: (id, body) => request("POST", `/api/runs/${enc(id)}/topics`, body),
  report: (id) => request("GET", `/api/runs/${enc(id)}/report`),
  trace: (id) => request("GET", `/api/runs/${enc(id)}/trace`),
  candidate: (rid, cid) => request("GET", `/api/runs/${enc(rid)}/candidates/${enc(cid)}`),
  audit: (limit = 100) => request("GET", `/api/audit?limit=${limit}`),
  replies: (id) => request("GET", `/api/runs/${enc(id)}/responses`),
  recordReply: (id, body) => request("POST", `/api/runs/${enc(id)}/responses`, body),
  reconcile: (id, editor) => request("POST", `/api/runs/${enc(id)}/reconcile${editor ? `?editor=${enc(editor)}` : ""}`, {}),
  coverage: () => request("GET", "/api/coverage"),
  me: () => request("GET", "/api/auth/me"),
  login: (username, password) => request("POST", "/api/auth/login", { username, password }),
  logout: () => request("POST", "/api/auth/logout", {}),
  demoUsers: () => request("GET", "/api/auth/demo-users"),
  demoSwitch: (username) => request("POST", "/api/auth/demo-switch", { username }),
  myInvitations: () => request("GET", "/api/reviewer/invitations"),
  myInvitation: (iid) => request("GET", `/api/reviewer/invitations/${enc(iid)}`),
  cases: (status) => request("GET", `/api/declarations/cases${status ? `?status=${enc(status)}` : ""}`),
  caseDetail: (cid) => request("GET", `/api/declarations/cases/${enc(cid)}`),
  caseAction: (cid, body) => request("POST", `/api/declarations/cases/${enc(cid)}/actions`, body),
  myRespond: (iid, response) => request("POST", `/api/reviewer/invitations/${enc(iid)}/respond`, { response }),
  myDeclare: (iid, body) => request("POST", `/api/reviewer/invitations/${enc(iid)}/declaration`, body),
  myManuscript: (iid) => request("GET", `/api/reviewer/invitations/${enc(iid)}/manuscript`),
  myClarify: (iid, body) => request("POST", `/api/reviewer/invitations/${enc(iid)}/clarification`, body),
  panel: (id, body) => request("POST", `/api/runs/${enc(id)}/panel`, body),
  health: () => request("GET", "/api/health"),
  followups: (id) => request("GET", `/api/runs/${enc(id)}/followups`),
  followupCheck: (id) => request("POST", `/api/runs/${enc(id)}/followups/check`, {}),
  noticeInvite: (nid, editor) => request("POST", `/api/notices/${enc(nid)}/invite`, { editor }),
  noticeWiden: (nid, editor) => request("POST", `/api/notices/${enc(nid)}/widen`, { editor }),
  noticeDismiss: (nid, editor) => request("POST", `/api/notices/${enc(nid)}/dismiss`, { editor }),
  devClock: (hours) => request("POST", "/api/dev/clock", { advance_hours: hours }),
  devResponse: (iid, response) => request("POST", `/api/dev/invitations/${enc(iid)}/response`, { response }),
};

// Pydantic error loc -> dotted key, e.g. ["authors", 0, "name"] -> "authors.0.name"
export function locKey(loc) {
  return (loc || []).filter((p) => p !== "body").join(".");
}
