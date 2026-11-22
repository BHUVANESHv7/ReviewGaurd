"""Independent ground-truth oracle for the `realistic` dataset.

It computes what the conflict policy says *should* happen, from the TRUE world the generator keeps (true people,
true careers, true co-authorships), not from the noisy database ReviewGuard sees. It deliberately imports nothing
from `app` (in particular not `app.conflict`): the policy definitions are re-implemented here from their written
meaning in `config/policy.yaml` and the README, so agreement with the rules is evidence, not circularity.

Policy, per (manuscript, true person), at a co-authorship window of W years (submission year Y):
    R5 conflict  the person is a manuscript author
    R1 conflict  co-authored a paper with a manuscript author in [Y-W, Y]
    R2 conflict  currently at the same institution as a manuscript author
    R3 flag      shared an institution (not both currently) with overlap ending in [Y-I, Y]; I = institution window
    R4 flag      shares >= N co-authors (excluding manuscript authors) with one manuscript author, all in the window
    R7 flag      author-suggested with a free-mail address, or a domain that is not one of the person's
Verdict: conflict if R1/R2/R5, else flag if R3/R4/R7, else clear. A suggested person who does not exist is
"unidentifiable" (the only correct answer is UNVERIFIED).

Co-authorship that exists only through large-collaboration papers (consortium, >= 30 authors) still counts under
the written policy; it is labelled `consortium_only` so the evaluation can show how often that happens.

For each non-clear label the oracle also lists possible reasons the system might not see it (split profile of
the candidate, an author or a shared co-author; name variant; missing affiliation or end year; wrong year; an
author the system's lookup resolves to the wrong person or cannot identify), from the generator's noise log. Labels are keyed by observed record id (a split person has two records, and what each
record shows differs), plus `unresolved:<email>` for every author-suggested reviewer.
"""
from __future__ import annotations

import unicodedata
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFLICT, FLAG, CLEAR, UNIDENTIFIABLE = "CONFLICT", "FLAG", "CLEAR", "UNIDENTIFIABLE"
CONFLICT_RULES, FLAG_RULES = ("R1", "R2", "R5"), ("R3", "R4", "R7")


def load_policy(path: Path | str | None = None) -> dict:
    p = yaml.safe_load(Path(path or ROOT / "config" / "policy.yaml").read_text(encoding="utf-8")) or {}
    return {"institution_window_years": int(p.get("institution_window_years", 3)),
            "second_degree_enabled": bool(p.get("second_degree_enabled", True)),
            "second_degree_min_shared": int(p.get("second_degree_min_shared", 2)),
            "free_mail_domains": [d.lower() for d in p.get("free_mail_domains", [])]}


def norm_name(name: str) -> str:
    """Accent-, case- and punctuation-insensitive name (own copy: the oracle shares no code with the app)."""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return " ".join(s.replace(".", " ").replace("-", " ").split())


class World:
    """Indexes over the plain-dict true world: persons, institutions, papers."""

    def __init__(self, w: dict):
        self.persons: dict[str, dict] = w["persons"]
        self.inst_domain: dict[str, str] = {i: d["domain"] for i, d in w["institutions"].items()}
        self.papers: dict[str, dict] = w["papers"]
        self.papers_of: dict[str, list[str]] = defaultdict(list)
        for wid, p in self.papers.items():
            for a in p["authors"]:
                self.papers_of[a].append(wid)
        self.at_inst: dict[str, list[tuple[str, int, int | None]]] = defaultdict(list)
        for pid, p in self.persons.items():
            for inst, s, e in p["career"]:
                self.at_inst[inst].append((pid, s, e))
        self._co: dict[tuple, dict[str, list[str]]] = {}

    def co(self, pid: str, since: int, until: int, consortium: bool = True) -> dict[str, list[str]]:
        """True co-authors of pid on papers in [since, until] -> the papers."""
        key = (pid, since, until, consortium)
        if key not in self._co:
            out: dict[str, list[str]] = defaultdict(list)
            for wid in self.papers_of.get(pid, []):
                p = self.papers[wid]
                if since <= p["year"] <= until and (consortium or not p["consortium"]):
                    for q in p["authors"]:
                        if q != pid:
                            out[q].append(wid)
            self._co[key] = dict(out)
        return self._co[key]

    def current(self, pid: str, year: int) -> list[str]:
        return [i for i, s, e in self.persons[pid]["career"] if e is None and s <= year]

    def domains(self, pid: str, year: int) -> set[str]:
        d = {self.inst_domain[i] for i in self.current(pid, year)}
        email = self.persons[pid].get("email")
        if email:
            d.add(email.rsplit("@", 1)[-1].lower())
        return d


def _hits(world: World, authors: list[str], suggestions: list[dict], year: int, window: int,
          policy: dict) -> dict[str, dict]:
    """person -> {rule: detail} for one manuscript and window, on true data."""
    since = year - window
    A = set(authors)
    hits: dict[str, dict] = defaultdict(dict)
    for a in authors:
        hits[a]["R5"] = {"with": [a]}
    for consortium in (True, False):  # second pass tells which links survive without consortium papers
        tag = "" if consortium else "_nc"
        for a in authors:
            for q, papers in world.co(a, since, year, consortium).items():
                if q in A:
                    continue
                h = hits[q].setdefault("R1" + tag, {"with": [], "papers": []})
                h["with"].append(a)
                h["papers"] += papers
        if policy["second_degree_enabled"]:
            for a in authors:
                ca = set(world.co(a, since, year, consortium)) - A
                shared: dict[str, set[str]] = defaultdict(set)
                co_a = world.co(a, since, year, consortium)
                for b in ca:
                    for q in world.co(b, since, year, consortium):
                        if q not in A:
                            shared[q].add(b)
                for q, bridges in shared.items():
                    if len(bridges) >= policy["second_degree_min_shared"]:
                        h = hits[q].setdefault("R4" + tag, {"with": [], "bridges": [], "papers": []})
                        h["with"].append(a)
                        h["bridges"] += sorted(bridges)
                        for b in bridges:  # the papers that make each bridge: author-bridge and bridge-candidate
                            h["papers"] += co_a[b] + world.co(b, since, year, consortium)[q]
    for a in authors:
        mine = world.persons[a]["career"]
        for inst, s1, e1 in mine:
            for q, s2, e2 in world.at_inst.get(inst, []):
                if q in A:
                    continue
                if e1 is None and e2 is None and s1 <= year and s2 <= year:
                    hits[q].setdefault("R2", {"with": [], "institutions": []})
                    hits[q]["R2"]["with"].append(a)
                    hits[q]["R2"]["institutions"].append(inst)
                    continue
                if policy["institution_window_years"] == 0 or (e1 is None and e2 is None):
                    continue
                start, end = max(s1, s2), min(e1 if e1 is not None else year, e2 if e2 is not None else year)
                if start <= end and end >= year - policy["institution_window_years"]:
                    hits[q].setdefault("R3", {"with": [], "institutions": []})
                    hits[q]["R3"]["with"].append(a)
                    hits[q]["R3"]["institutions"].append(inst)
    for s in suggestions:
        q = s.get("person")
        if not q or q in A:
            continue
        domain = s["email"].rsplit("@", 1)[-1].lower()
        if domain in policy["free_mail_domains"]:
            hits[q]["R7"] = {"email": s["email"], "why": "free-mail address"}
        elif domain not in world.domains(q, year):
            hits[q]["R7"] = {"email": s["email"], "why": "domain is not the person's"}
    return hits


def _verdict(rules: set[str]) -> str:
    if rules & set(CONFLICT_RULES):
        return CONFLICT
    if rules & set(FLAG_RULES):
        return FLAG
    return CLEAR


def author_identity(a: str, ms: dict, obs: dict) -> str:
    """How the system's documented lookup order (ORCID, then email, then exact name; the first key that matches
    wins and every matching record is used) resolves one manuscript author against the observed records:
    "ok", "author_resolved_to_wrong_person" (conflicts with the real author go unchecked) or
    "author_not_identifiable" (nothing matches, so the system can only answer UNVERIFIED)."""
    g = ms["given"][a]
    mine = set(obs["person_records"][a])
    for key, index in (("orcid", "orcid_index"), ("email", "email_index"), ("name", "name_index")):
        val = g.get(key)
        if not val:
            continue
        k = norm_name(val) if key == "name" else val.lower() if key == "email" else val
        matches = set(obs.get(index, {}).get(k, []))
        if matches:
            return "ok" if matches & mine else "author_resolved_to_wrong_person"
    return "author_not_identifiable"


def _reasons(rules: dict, q: str, rid: str, ms: dict, obs: dict, year: int, window: int,
             identity: dict[str, str]) -> list[str]:
    """Possible reasons the system might not see this person's relationship, for one observed record."""
    out: set[str] = set()
    split = obs["split"]                      # person -> {"primary", "secondary", "moved": [wid]}
    moved = {p: set(v["moved"]) for p, v in split.items()}
    since = year - window

    def on_record(person: str, wid: str) -> str:
        sp = split.get(person)
        if sp and wid in moved[person]:
            return sp["secondary"]
        return obs["person_records"][person][0]

    if "R1" in rules:
        papers = sorted(set(rules["R1"]["papers"]))
        if not any(on_record(q, w) == rid for w in papers):
            out.add("split_profile")
        if all(w in obs["wrong_year"] and obs["wrong_year"][w] < since for w in papers):
            out.add("wrong_year")
        for a in set(rules["R1"]["with"]):
            if a in split and all(on_record(a, w) == split[a]["secondary"] for w in papers):
                out.add("split_profile_author")
    if "R4" in rules:
        if q in split:
            out.add("split_profile")
        if any(a in split for a in rules["R4"]["with"]):
            out.add("split_profile_author")
        if any(b in split for b in rules["R4"]["bridges"]):
            out.add("split_profile_bridge")  # the shared co-author's papers are spread over two records
        if any(w in obs["wrong_year"] and obs["wrong_year"][w] < since for w in rules["R4"].get("papers", [])):
            out.add("wrong_year")  # a bridging paper's shown year falls outside the window
    for rule in ("R2", "R3"):
        if rule not in rules:
            continue
        if rid in obs["no_affiliations"]:
            out.add("missing_affiliations")
        if q in split and rid == split[q]["secondary"]:
            out.add("split_profile")
        for a in set(rules[rule]["with"]):
            if all(r in obs["no_affiliations"] for r in obs["person_records"][a][:1]):
                out.add("missing_affiliations_author")
        recs = [rid] + [obs["person_records"][a][0] for a in rules[rule]["with"]]
        if any(obs["missing_end_year"].get(r) for r in recs):
            out.add("missing_end_year")
    if "R5" in rules and rid != obs["person_records"][q][0]:
        out.add("split_profile_author")
    if "R7" in rules:
        if q in obs["name_variant"]:
            out.add("name_variant")
        if q in split:
            out.add("split_profile")
    if any(r.endswith("_consortium_only") for r in rules.get("_flags", [])):
        out.add("consortium")
    involved = {a for r, v in rules.items() if r != "_flags" and isinstance(v, dict) for a in v.get("with", [])}
    for a in involved:
        if identity.get(a, "ok") != "ok":
            out.add(identity[a])
    return sorted(out)


def manuscript_labels(world: World, ms: dict, obs: dict, policy: dict, window: int) -> dict[str, dict]:
    """observed record id (or `unresolved:<email>`) -> label, for every non-clear person and every suggestion."""
    year = ms["submitted_year"]
    hits = _hits(world, ms["authors"], ms["suggestions"], year, window, policy)
    identity = {a: author_identity(a, ms, obs) for a in ms["authors"]}
    labels: dict[str, dict] = {}
    person_label: dict[str, dict] = {}
    for q, h in hits.items():
        rules = {r: v for r, v in h.items() if not r.endswith("_nc")}
        verdict = _verdict(set(rules))
        if verdict == CLEAR:
            continue
        flags = []
        for r in ("R1", "R4"):
            if r in rules and r + "_nc" not in h:
                flags.append(f"{r}_consortium_only")
        cons_only = bool(flags) and _verdict({r for r in rules if f"{r}_consortium_only" not in flags}) != verdict
        base = {"expected": verdict, "rules": sorted(rules), "consortium_only": cons_only,
                "with_authors": sorted({a for v in rules.values() for a in v.get("with", [])})}
        if "R1" in rules:
            base["papers"] = sorted(set(rules["R1"]["papers"]))[:5]
        person_label[q] = base
        for rid in obs["person_records"][q]:
            labels[rid] = {**base, "person": q,
                           "reasons": _reasons({**rules, "_flags": flags}, q, rid, ms, obs, year, window, identity)}
    for s in ms["suggestions"]:
        key = f"unresolved:{s['email'].lower()}"
        q = s.get("person")
        if q is None:
            labels[key] = {"expected": UNIDENTIFIABLE, "rules": [], "person": None, "reasons": ["unknown_person"],
                           "consortium_only": False}
        else:
            lab = person_label.get(q, {"expected": CLEAR, "rules": [], "consortium_only": False})
            labels[key] = {**lab, "person": q, "reasons": ["suggestion_not_resolved"]}
    return labels


def ground_truth(world_dict: dict, observed: dict, manuscripts: list[dict], policy: dict | None = None,
                 windows: tuple[int, ...] = (3, 5)) -> dict:
    """Labels for every manuscript at every window, plus the policy used."""
    policy = policy or load_policy()
    world = World(world_dict)
    out = {}
    for ms in manuscripts:
        out[ms["id"]] = {f"labels@{w}": manuscript_labels(world, ms, observed, policy, w) for w in windows}
    return {"policy": policy, "windows": list(windows), "manuscripts": out}


def score(expected: str, predicted: str) -> str:
    """Scoring category for one (expected, predicted) verdict pair."""
    if expected == UNIDENTIFIABLE:
        return "correct" if predicted == "UNVERIFIED" else ("unsafe_miss" if predicted == CLEAR else "imprecise")
    if expected == predicted:
        return "correct"
    if expected in (CONFLICT, FLAG):
        if predicted == CLEAR:
            return "unsafe_miss"
        if predicted == "UNVERIFIED":
            return "safe_imprecise"
        return "downgraded" if expected == CONFLICT else "upgraded"
    # expected CLEAR
    return "false_alarm" if predicted in (CONFLICT, FLAG) else "cautious"


def score_linkage(links: list[tuple[str, str, str]], record_person: dict[str, str], noise: list[dict]) -> dict:
    """Compare record links (a, b, strength) with the truth: which records belong to the same person.

    Returns, per strength and for both together: links made, correct, precision, and recall over all pairs of
    records of one person; plus wrong links between people who share a name (the common-name collisions)."""
    by_person: dict[str, list[str]] = defaultdict(list)
    for rid, pid in record_person.items():
        by_person[pid].append(rid)
    true_pairs = {tuple(sorted((x, y))) for rs in by_person.values() for i, x in enumerate(rs) for y in rs[i + 1:]}
    collision: dict[str, int] = {}
    for i, n in enumerate(x for x in noise if x.get("type") == "name_collision"):
        for pid in n["persons"]:
            collision[pid] = i
    out: dict[str, dict] = {"true_pairs": len(true_pairs)}
    for name, keep in (("same_person", {"same_person"}), ("possible", {"possible"}),
                       ("either", {"same_person", "possible"})):
        made = {tuple(sorted((a, b))) for a, b, s in links if s in keep}
        right = made & true_pairs
        wrong = made - true_pairs
        out[name] = {
            "links": len(made), "correct": len(right), "wrong": len(wrong),
            "precision": round(len(right) / len(made), 3) if made else None,
            "recall": round(len(right) / len(true_pairs), 3) if true_pairs else None,
            "wrong_within_name_collisions": sum(
                1 for a, b in wrong if record_person[a] in collision
                and collision.get(record_person[a]) == collision.get(record_person[b])),
        }
    return out
