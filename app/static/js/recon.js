// Vocabulary for reviewer replies and declaration reconciliation (app/conflict/reconcile.py).
import { html, icon } from "./util.js";

export const DECL_TYPES = {
  coauthorship: "Co-authorship", institution: "Same or shared institution", advisor_student: "Advisor / student",
  family: "Family", personal: "Personal relationship", financial: "Financial interest", other: "Other",
};

// Outcome of one declared item or one detected relationship.
export const OUTCOME = {
  confirmed: { label: "Confirmed", cls: "v-CLEAR", icon: "checkCircle",
    help: "Declared, and our data shows the same relationship." },
  undeclared: { label: "Undeclared", cls: "v-CONFLICT", icon: "triangle",
    help: "Our data shows it, but the reviewer did not declare it." },
  data_gap: { label: "Data gap", cls: "v-UNVERIFIED", icon: "question",
    help: "Declared, and publication data should show it, but our checks did not." },
  outside_policy: { label: "Outside policy window", cls: "v-NEUTRAL", icon: "clock",
    help: "Declared, but older than the policy window, so the rules do not look for it." },
  outside_data: { label: "Outside our data", cls: "v-NEUTRAL", icon: "info",
    help: "Declared; publication data cannot show this kind of relationship." },
};

// Reply state of one invited reviewer, or the overall result of reconciling their declaration.
export const REPLY = {
  awaiting: { label: "Awaiting reply", cls: "v-NEUTRAL", icon: "clock" },
  declined: { label: "Declined", cls: "v-NEUTRAL", icon: "x" },
  not_reconciled: { label: "Reply not checked yet", cls: "v-OVERLOADED", icon: "hourglass" },
  consistent: { label: "Declaration consistent", cls: "v-CLEAR", icon: "checkCircle" },
  needs_attention: { label: "Needs attention", cls: "v-CONFLICT", icon: "triangle" },
  data_gap: { label: "Data gap", cls: "v-UNVERIFIED", icon: "question" },
  // answered in the reviewer portal; the declaration is handled under Declarations
  portal_accepted: { label: "Accepted in reviewer portal", cls: "v-CLEAR", icon: "checkCircle" },
  portal_declined: { label: "Declined in reviewer portal", cls: "v-NEUTRAL", icon: "x" },
  portal_withdrawn: { label: "Invitation withdrawn", cls: "v-UNVERIFIED", icon: "x" },
};

export function replyKey(r) {
  if (r.reply !== "accepted") return r.reply;
  return r.reconciliation ? r.reconciliation.status : "not_reconciled";
}

export function chip(map, key, extra = "") {
  const m = map[key] || { label: key, cls: "v-NEUTRAL", icon: "info" };
  return html`<span class="chip ${m.cls}" title="${m.help || ""}">${icon(m.icon)}${m.label}${extra}</span>`;
}

export function declaredText(item) {
  if (!item) return "";
  const parts = [DECL_TYPES[item.type] || item.type];
  if (item.author_name) parts.push(`with ${item.author_name}`);
  if (item.year) parts.push(`(${item.year})`);
  return parts.join(" ");
}
