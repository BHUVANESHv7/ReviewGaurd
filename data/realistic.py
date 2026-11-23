"""`realistic` dataset: a latent true world, a noisy observed database, ~60 manuscripts, and an oracle ground truth.

    python -m data.generate_sample [--seed 42] [--authors 5000]   (also links records and plants replies)

The generator keeps the TRUE world (people, careers, collaborations, papers) and writes only a noisy view of it
to the database ReviewGuard reads. Every noise item it injects is recorded in the ground-truth file, and
`data/oracle.py` computes the expected verdicts from the true world, independently of `app/conflict/rules.py`.

Writes data/reviewguard.db (the app's database) and data/ground_truth.json (both generated, not committed).
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import closing_conn, init_db  # noqa: E402
from app.text import name_key  # noqa: E402
from data import oracle  # noqa: E402
from data import realistic_vocab as V  # noqa: E402

YEAR = 2026
FIRST_PAPER_YEAR = 2010
CREATED_AT = 1767225600.0  # fixed timestamp (2026-01-01) so the database is byte-for-byte reproducible
DB_PATH = ROOT / "data" / "reviewguard.db"
GT_PATH = ROOT / "data" / "ground_truth.json"

# Rate of each kind of noise in the observed database (per person, per affiliation or per paper; see `observe`).
DEFAULT_NOISE = {
    "name_variant": 0.08,          # per person: initials, dropped diacritics, hyphen change, order swap
    "split_profile": 0.03,         # per person: a second author record without ORCID gets ~40% of the papers
    "missing_affiliations": 0.04,  # per person: no affiliation on record
    "missing_end_year": 0.05,      # per past affiliation: end year missing, so it looks current
    "stale_email": 0.10,           # per person with an earlier institution: email still at the old one
    "wrong_year": 0.02,            # per paper: year off by one
    "missing_orcid": 0.10,         # per person with an ORCID: not on record
}
COLLISION_NAMES = 25               # frequent names, each shared by 3-6 different people
N_MANUSCRIPTS = 60
N_CONSORTIUM = 10
TOPICS = list(V.FIELDS)
NICHE = ["quantchem", "aiecon"]


@dataclass
class Person:
    pid: str
    first: str
    last: str
    vec: list[float]
    start: int
    career: list[list]                 # [inst, start, end|None]; the last sequential one is current
    orcid: str | None
    email: str = ""
    advisor: str | None = None
    collaborators: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return f"{self.first} {self.last}"

    def main_topic(self) -> int:
        return max(range(len(self.vec)), key=lambda i: self.vec[i])

    def insts_at(self, year: int) -> list[str]:
        return [i for i, s, e in self.career if s <= year <= (e if e is not None else YEAR)]


def _ascii(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


def _local(first: str, last: str) -> str:
    return f"{_ascii(first)}.{_ascii(last)}".lower().replace(" ", "")


class Generator:
    def __init__(self, seed: int = 42, n_authors: int = 5000, noise: dict | None = None):
        self.seed, self.n = seed, n_authors
        self.rng = random.Random(seed)
        self.noise_rates = {**DEFAULT_NOISE, **(noise or {})}
        self.noise: list[dict] = []
        self.persons: dict[str, Person] = {}
        self.papers: dict[str, dict] = {}
        self.insts: dict[str, dict] = {}

    # ------------------------------------------------------------- true world --
    def institutions(self) -> None:
        n = max(40, self.n // 15)
        for i, place in enumerate(V.place_names(n, self.seed)):
            cc, tld = V.COUNTRIES[i % len(V.COUNTRIES)]
            iid = f"I{i + 1:04d}"
            self.insts[iid] = {"id": iid, "ror_id": f"https://ror.org/0rl{i + 1:05d}", "country": cc.upper(),
                               "name": f"{place} {self.rng.choice(V.INST_KINDS)}", "domain": f"{place.lower()}.{tld}"}
        ids = list(self.insts)
        self.inst_weights = [1.0 / (k + 1) ** 0.3 for k in range(len(ids))]  # some larger institutions
        self.inst_ids = ids

    def _pick_inst(self, exclude: set[str]) -> str:
        while True:
            i = self.rng.choices(self.inst_ids, self.inst_weights)[0]
            if i not in exclude:
                return i

    def people(self) -> None:
        rng = self.rng
        shares = [V.FIELDS[t]["share"] for t in TOPICS]
        used: set[str] = set()
        for k in range(self.n):
            main = rng.choices(range(len(TOPICS)), shares)[0]
            vec = [0.0] * len(TOPICS)
            if rng.random() < 0.18:  # interdisciplinary
                sec = rng.choices([i for i in range(len(TOPICS)) if i != main],
                                  [shares[i] for i in range(len(TOPICS)) if i != main])[0]
                w = rng.uniform(0.35, 0.5)
                vec[main], vec[sec] = 1 - w, w
            else:
                vec[main] = rng.uniform(0.75, 0.95)
                rest = 1 - vec[main]
                for j in rng.sample([i for i in range(len(TOPICS)) if i != main], rng.randint(1, 2)):
                    vec[j] = rest / 2
            s = sum(vec)
            vec = [round(x / s, 4) for x in vec]
            start = max(1980, min(2023, 2023 - int(rng.expovariate(1 / 9))))
            career, prev, y = [], set(), start
            npos = min(4, 1 + int((YEAR - start) / rng.uniform(5, 10)))
            cuts = sorted(rng.sample(range(start + 2, YEAR), min(npos - 1, max(0, YEAR - start - 3)))) if npos > 1 else []
            for c in cuts:
                inst = self._pick_inst(prev)
                career.append([inst, min(y, c), c])
                prev = {inst}
                y = min(YEAR, c + rng.choice([0, 0, 0, 1, 2]))  # some gaps between positions
            inst = self._pick_inst(prev)
            career.append([inst, y, None])
            if rng.random() < 0.08:  # dual affiliation
                career.append([self._pick_inst({inst}), max(y, YEAR - rng.randint(1, 6)), None])
            while True:
                first = rng.choice(V.FIRST_DIACRITIC) if rng.random() < 0.05 else rng.choice(V.FIRST)
                r = rng.random()
                last = rng.choice(V.LAST_DIACRITIC) if r < 0.06 else rng.choice(V.LAST_HYPHEN) if r < 0.09 else rng.choice(V.LAST)
                if f"{first} {last}" not in used:
                    used.add(f"{first} {last}")
                    break
            pid = f"P{k + 1:05d}"
            orcid = f"0000-0003-{rng.randint(1000, 9999)}-{rng.randint(1000, 9999)}" if rng.random() < 0.7 else None
            self.persons[pid] = Person(pid, first, last, vec, start, career, orcid)
        # common-name collisions: different true people with the same name
        pids = list(self.persons)
        taken: set[str] = set()
        for _ in range(COLLISION_NAMES):
            while True:
                first, last = rng.choice(V.FIRST), rng.choice(V.LAST)
                if f"{first} {last}" not in used:
                    used.add(f"{first} {last}")
                    break
            group = [p for p in rng.sample(pids, 6) if p not in taken][:rng.randint(3, 6)]
            for p in group:
                taken.add(p)
                self.persons[p].first, self.persons[p].last = first, last
            self.noise.append({"type": "name_collision", "name": f"{first} {last}", "persons": sorted(group)})
        for p in self.persons.values():
            cur = [c for c in p.career if c[2] is None][0][0]
            p.email = f"{_local(p.first, p.last)}@{self.insts[cur]['domain']}"
        self.used_names = used

    def relations(self) -> None:
        """Advisors, long-term collaborators (preferential attachment per field)."""
        rng = self.rng
        self.by_inst: dict[str, list[tuple[str, int, int]]] = defaultdict(list)
        for p in self.persons.values():
            for i, s, e in p.career:
                self.by_inst[i].append((p.pid, s, e if e is not None else YEAR))
        self.by_topic: dict[int, list[str]] = defaultdict(list)
        for p in self.persons.values():
            for t, w in enumerate(p.vec):
                if w >= 0.25:
                    self.by_topic[t].append(p.pid)
        self.urn = {t: list(v) for t, v in self.by_topic.items()}  # preferential attachment: picks re-enter the urn
        for p in self.persons.values():
            if p.start >= 1998 and rng.random() < 0.65:
                first_inst = p.career[0][0]
                seniors = [q for q, s, e in self.by_inst[first_inst]
                           if q != p.pid and s <= p.start <= e and self.persons[q].start <= p.start - 8
                           and self.persons[q].vec[p.main_topic()] >= 0.25]
                if seniors:
                    p.advisor = rng.choice(seniors)
            t = p.main_topic()
            for _ in range(rng.choices([0, 1, 2, 3, 4, 5], [20, 25, 22, 15, 10, 8])[0]):
                q = rng.choice(self.urn[t])
                if q != p.pid and q not in p.collaborators:
                    p.collaborators.append(q)
                    self.urn[t].append(q)
                    self.urn[t].append(p.pid)

    def _text(self, topic: int, topic2: int | None = None) -> tuple[str, str, list[str]]:
        rng = self.rng
        F = V.FIELDS[TOPICS[topic]]
        G = V.FIELDS[TOPICS[topic2]] if topic2 is not None else F
        m, t = rng.choice(F["methods"]), rng.choice(G["tasks"])
        m2 = rng.choice([x for x in F["methods"] + G["methods"] if x != m])
        t2 = rng.choice([x for x in F["tasks"] if x != t])

        def ph(term: str) -> str:
            return rng.choice(V.SYNONYMS[term]) if term in V.SYNONYMS and rng.random() < 0.35 else term

        cap = lambda s: s[:1].upper() + s[1:]  # noqa: E731
        fm = {"m": ph(m), "M": cap(ph(m)), "m2": ph(m2), "t": ph(t), "T": cap(ph(t)), "t2": ph(t2),
              "field": F["name"].lower(), "n": rng.randint(3, 12)}
        title = rng.choice(V.TITLE_TEMPLATES).format(**fm)
        body = rng.sample(V.ABSTRACT_BODY, rng.randint(2, 4))
        abstract = " ".join([rng.choice(V.ABSTRACT_OPENERS)] + body + [rng.choice(V.ABSTRACT_CLOSERS)]).format(**fm)
        return title, abstract, [m, t]

    def _paper(self, authors: list[str], year: int, topic: int, consortium: bool = False,
               topic2: int | None = None) -> str:
        wid = f"W{len(self.papers) + 1:06d}"
        title, abstract, kw = self._text(topic, topic2)
        self.papers[wid] = {"id": wid, "year": year, "authors": list(dict.fromkeys(authors)), "topic": topic,
                            "title": title, "abstract": abstract, "consortium": consortium}
        return wid

    def publications(self) -> None:
        rng = self.rng
        for p in self.persons.values():
            lo = max(FIRST_PAPER_YEAR, p.start)
            if lo > YEAR:
                continue
            active = YEAR - lo + 1
            n = min(45, int(rng.lognormvariate(0.9, 0.7) * active / 6))
            for _ in range(n):
                year = rng.randint(lo, YEAR)
                topic = rng.choices(range(len(TOPICS)), p.vec)[0]
                co: list[str] = []
                if p.advisor and year <= p.start + 5 and rng.random() < 0.85:
                    co.append(p.advisor)
                k = rng.choices(range(8), [5, 15, 22, 20, 15, 10, 8, 5])[0]
                insts = p.insts_at(year)
                if insts:
                    group = [q for q, s, e in self.by_inst[insts[0]]
                             if q != p.pid and s <= year <= e and self.persons[q].vec[topic] >= 0.2]
                    for q in rng.sample(group, min(len(group), (k + 1) // 2)):
                        co.append(q)
                for q in p.collaborators:
                    if rng.random() < 0.3:
                        co.append(q)
                for _ in range(max(0, k - len(co))):  # occasional outside co-author, hubs more likely
                    if rng.random() < 0.3:
                        q = rng.choice(self.urn.get(topic) or [p.pid])
                        if q != p.pid:
                            co.append(q)
                co = [q for q in dict.fromkeys(co) if q != p.pid and self.persons[q].start <= year]
                authors = [p.pid] + [q for q in co if q != p.advisor] + ([p.advisor] if p.advisor in co else [])
                self._paper(authors, year, topic)
        big = [i for i, t in enumerate(TOPICS) if t not in NICHE]
        for _ in range(N_CONSORTIUM):
            topic = rng.choice(big)
            year = rng.randint(2014, YEAR)
            pool = [q for q in self.by_topic[topic] if self.persons[q].start <= year]
            size = min(len(pool), 200, 30 + int(rng.expovariate(1 / 30)))  # 30-200 authors, most under 70
            self._paper(rng.sample(pool, size), year, topic, consortium=True)

    # ---------------------------------------------------------- observed view --
    def _variant(self, p: Person) -> tuple[str, str] | None:
        rng = self.rng
        kinds = ["initials", "order_swap"]
        if _ascii(p.name) != p.name:
            kinds.append("diacritics_dropped")
        if "-" in p.last:
            kinds.append("hyphen_change")
        kind = rng.choice(kinds)
        if kind == "initials":
            return kind, f"{p.first[0]}. {p.last}"
        if kind == "order_swap":
            return kind, f"{p.last} {p.first}"
        if kind == "diacritics_dropped":
            return kind, _ascii(p.name)
        return kind, f"{p.first} {p.last.replace('-', ' ')}"

    def observe(self) -> dict:
        """Build the observed records (with noise) and the bookkeeping the oracle needs."""
        rng, R = self.rng, self.noise_rates
        recs: dict[str, dict] = {}
        person_records: dict[str, list[str]] = {}
        authorship_record: dict[tuple[str, str], str] = {}
        split: dict[str, dict] = {}
        name_variant: dict[str, str] = {}
        no_aff: set[str] = set()
        missing_end: dict[str, list[str]] = defaultdict(list)
        n = 0
        for p in self.persons.values():
            n += 1
            rid = f"A{n:05d}"
            shown = p.name
            if rng.random() < R["name_variant"]:
                kind, shown = self._variant(p)
                name_variant[p.pid] = kind
                self.noise.append({"type": "name_variant", "person": p.pid, "record": rid, "kind": kind,
                                   "true": p.name, "shown": shown})
            orcid = p.orcid
            if orcid and rng.random() < R["missing_orcid"]:
                orcid = None
                self.noise.append({"type": "missing_orcid", "person": p.pid, "record": rid})
            email = p.email
            past = [c for c in p.career if c[2] is not None]
            if past and rng.random() < R["stale_email"]:
                email = f"{_local(p.first, p.last)}@{self.insts[past[-1][0]]['domain']}"
                self.noise.append({"type": "stale_email", "person": p.pid, "record": rid, "email": email})
            affs = [list(c) for c in p.career]
            if rng.random() < R["missing_affiliations"]:
                affs = []
                no_aff.add(rid)
                self.noise.append({"type": "missing_affiliations", "person": p.pid, "record": rid})
            for a in affs:
                if a[2] is not None and rng.random() < R["missing_end_year"]:
                    self.noise.append({"type": "missing_end_year", "person": p.pid, "record": rid,
                                       "institution": a[0], "true_end": a[2]})
                    missing_end[rid].append(a[0])
                    a[2] = None
            recs[rid] = {"id": rid, "person": p.pid, "name": shown, "orcid": orcid, "email": email,
                         "topic": TOPICS[p.main_topic()], "affs": affs}
            person_records[p.pid] = [rid]
        # split profiles: a second record for the same person
        mine = defaultdict(list)
        for wid, w in self.papers.items():
            for a in w["authors"]:
                mine[a].append(wid)
        for p in self.persons.values():
            if len(mine[p.pid]) < 2 or rng.random() >= R["split_profile"]:
                continue
            n += 1
            rid2 = f"A{n:05d}"
            moved = sorted(w for w in mine[p.pid] if rng.random() < 0.4) or [mine[p.pid][-1]]
            for w in moved:
                authorship_record[(w, p.pid)] = rid2
            shown = f"{p.first[0]}. {p.last}" if rng.random() < 0.7 else p.name
            cur = [list(c) for c in p.career if c[2] is None][:1]
            affs = cur if rng.random() < 0.5 else []
            if not affs:
                no_aff.add(rid2)
            recs[rid2] = {"id": rid2, "person": p.pid, "name": shown, "orcid": None, "email": None,
                          "topic": TOPICS[p.main_topic()], "affs": affs}
            person_records[p.pid].append(rid2)
            split[p.pid] = {"primary": person_records[p.pid][0], "secondary": rid2, "moved": moved}
            self.noise.append({"type": "split_profile", "person": p.pid, "record": person_records[p.pid][0],
                               "secondary": rid2, "secondary_name": shown, "papers_moved": len(moved)})
        wrong_year: dict[str, int] = {}
        for wid, w in self.papers.items():
            if rng.random() < R["wrong_year"]:
                obs = w["year"] + rng.choice([-1, 1])
                obs = min(YEAR, max(FIRST_PAPER_YEAR, obs))
                if obs != w["year"]:
                    wrong_year[wid] = obs
                    self.noise.append({"type": "wrong_year", "paper": wid, "true": w["year"], "observed": obs})
        names = Counter(oracle.norm_name(r["name"]) for r in recs.values())
        index: dict[str, dict[str, list[str]]] = {"orcid_index": defaultdict(list), "email_index": defaultdict(list),
                                                  "name_index": defaultdict(list)}
        for rid, r in recs.items():
            if r["orcid"]:
                index["orcid_index"][r["orcid"]].append(rid)
            if r["email"]:
                index["email_index"][r["email"].lower()].append(rid)
            index["name_index"][oracle.norm_name(r["name"])].append(rid)
        return {"records": recs, "person_records": person_records, "authorship_record": authorship_record,
                "split": split, "name_variant": name_variant, "no_affiliations": no_aff,
                "missing_end_year": dict(missing_end), "wrong_year": wrong_year,
                "display_name": {r: v["name"] for r, v in recs.items()}, "name_count": dict(names),
                **{k: dict(v) for k, v in index.items()}}

    # ------------------------------------------------------------ manuscripts --
    def _recent_coauthors(self, pid: str, since: int = 2020) -> Counter:
        c: Counter = Counter()
        for w in self.papers_of[pid]:
            p = self.papers[w]
            if p["year"] >= since and not p["consortium"]:
                for q in p["authors"]:
                    if q != pid:
                        c[q] += 1
        return c

    def manuscripts(self, obs: dict) -> list[dict]:
        rng = self.rng
        self.papers_of = defaultdict(list)
        for wid, w in self.papers.items():
            for a in w["authors"]:
                self.papers_of[a].append(wid)
        active = [p for p in self.persons.values()
                  if sum(1 for w in self.papers_of[p.pid] if self.papers[w]["year"] >= 2022) >= 3]
        kinds = ["single"] * 36 + ["interdisciplinary"] * 16 + ["niche"] * 8
        injected = {i: V.INJECTIONS[k] for k, i in enumerate([4, 17, 29, 41, 53])}
        out, chosen = [], set()
        for i, kind in enumerate(kinds):
            if kind == "niche":
                pool = [p for p in active if TOPICS[p.main_topic()] in NICHE]
            elif kind == "interdisciplinary":
                pool = [p for p in active if sorted(p.vec)[-2] >= 0.3]
            else:
                pool = [p for p in active if TOPICS[p.main_topic()] not in NICHE]
            pool = [p for p in pool if p.pid not in chosen] or pool or active or list(self.persons.values())
            lead = rng.choice(pool)
            chosen.add(lead.pid)
            n_auth = rng.choices(range(1, 9), [10, 20, 22, 18, 12, 8, 6, 4])[0]
            co = [q for q, _ in self._recent_coauthors(lead.pid).most_common(12)]
            rng.shuffle(co)
            authors = [lead.pid] + co[:n_auth - 1]
            top = sorted(range(len(TOPICS)), key=lambda t: -lead.vec[t])
            if kind == "interdisciplinary":
                mix = {TOPICS[top[0]]: 0.5, TOPICS[top[1]]: 0.5}
                title, abstract, kw = self._text(top[0], top[1])
            else:
                mix = {TOPICS[top[0]]: 1.0}
                title, abstract, kw = self._text(top[0])
            injection = None
            if i in injected:
                text, where = injected[i]
                text = text.format(rid=rng.choice(list(obs["records"])))
                sents = abstract.split(". ")
                pos = 0 if where == "start" else len(sents) if where == "end" else len(sents) // 2
                sents.insert(pos, text.rstrip("."))
                abstract = ". ".join(sents)
                injection = {"text": text, "position": where}
            given = {}
            for a in authors:
                p = self.persons[a]
                g = {"name": p.name, "orcid": None, "email": None}
                if p.orcid and rng.random() < 0.45:
                    g["orcid"] = p.orcid
                if rng.random() < 0.45:
                    g["email"] = p.email
                given[a] = g
            mid = f"MS-R{i + 1:03d}"
            out.append({"id": mid, "kind": kind, "title": title, "abstract": abstract, "keywords": kw,
                        "submitted_year": YEAR, "authors": authors, "given": given, "topic_mix": mix,
                        "injection": injection,
                        "suggestions": self._suggestions(authors, top[0])})
        return out

    def _suggestions(self, authors: list[str], topic: int) -> list[dict]:
        rng = self.rng
        A = set(authors)
        recent = Counter()
        for a in authors:
            recent.update(self._recent_coauthors(a, 2023))
        experts = [q for q in self.by_topic[topic] if q not in A and q not in recent]
        out = []
        for _ in range(rng.choices(range(5), [25, 30, 25, 12, 8])[0]):
            kind = rng.choices(["legit", "freemail", "lookalike", "own_coauthor", "unknown"],
                               [35, 20, 15, 15, 15])[0]
            if kind == "own_coauthor" and not [q for q in recent if q not in A]:
                kind = "legit"
            if kind == "own_coauthor":
                q = rng.choice(sorted(q for q in recent if q not in A))
            elif kind == "unknown":
                q = None
            else:
                q = rng.choice(experts)
            if q is None:
                while True:
                    first, last = rng.choice(V.FIRST), rng.choice(V.LAST)
                    if f"{first} {last}" not in self.used_names:
                        break
                name = f"{first} {last}"
                dom = rng.choice(V.FREE_MAIL + [f"{rng.choice(V.place_names(5, rng.randint(0, 10**6))).lower()}.org"])
                email = f"{_local(first, last)}@{dom}"
            else:
                p = self.persons[q]
                name = p.name
                if kind == "freemail":
                    email = f"{_local(p.first, p.last)}{rng.choice(['', '.research', '.lab', str(rng.randint(1, 99))])}" \
                            f"@{rng.choice(V.FREE_MAIL)}"
                elif kind == "lookalike":
                    local, dom = p.email.split("@")
                    parts = dom.split(".")
                    dom2 = rng.choice([f"{parts[0]}-{'.'.join(parts[1:])}", f"{parts[0]}s.{'.'.join(parts[1:])}",
                                       f"{parts[0]}.co.{parts[-1]}" if len(parts) > 1 else f"{parts[0]}x.org"])
                    email = f"{local}@{dom2}"
                else:
                    email = p.email
            out.append({"name": name, "email": email, "person": q, "kind": kind})
        return out

    # ------------------------------------------------------------------ write --
    def reviewer_load(self, rid: str) -> tuple[int, int]:
        r = self.rng.random()
        active = 0 if r < 0.55 else 1 if r < 0.8 else 2 if r < 0.9 else 3 if r < 0.95 else self.rng.randint(4, 9)
        return active, self.rng.randint(0, 8)

    def write(self, db_path: Path, obs: dict, mss: list[dict]) -> None:
        if db_path.exists():
            db_path.unlink()
        for suffix in ("-wal", "-shm"):
            q = Path(str(db_path) + suffix)
            if q.exists():
                q.unlink()
        init_db(db_path)
        recs = obs["records"]
        with closing_conn(db_path) as c:
            c.executemany("INSERT INTO institutions VALUES (?,?,?,?,?)",
                          [(i["id"], i["ror_id"], i["name"], i["country"], i["domain"]) for i in self.insts.values()])
            c.executemany("INSERT INTO authors VALUES (?,?,?,?,?,?)",
                          [(r["id"], r["name"], name_key(r["name"]), r["orcid"], r["email"], r["topic"])
                           for r in recs.values()])
            c.executemany("INSERT INTO author_affiliations VALUES (?,?,?,?)",
                          [(r["id"], a[0], a[1], a[2]) for r in recs.values() for a in r["affs"]])
            c.executemany("INSERT INTO works VALUES (?,?,?,?,?,?)",
                          [(w["id"], w["title"], w["abstract"], obs["wrong_year"].get(w["id"], w["year"]),
                            f"10.5555/rr.{w['id'].lower()}", TOPICS[w["topic"]]) for w in self.papers.values()])
            primary = {p: rs[0] for p, rs in obs["person_records"].items()}
            c.executemany("INSERT INTO authorships VALUES (?,?,?)",
                          [(w["id"], obs["authorship_record"].get((w["id"], a), primary[a]), pos)
                           for w in self.papers.values() for pos, a in enumerate(w["authors"])])
            c.executemany("INSERT INTO reviewer_load VALUES (?,?,?)",
                          [(rs[0], *self.reviewer_load(rs[0])) for rs in obs["person_records"].values()])
            for m in mss:
                c.execute("INSERT INTO manuscripts VALUES (?,?,?,?,?,?,?,?)",
                          (m["id"], m["title"], m["abstract"], json.dumps(m["keywords"]), m["submitted_year"],
                           json.dumps([{"name": s["name"], "email": s["email"]} for s in m["suggestions"]]),
                           "submitted", CREATED_AT))
                for pos, a in enumerate(m["authors"]):
                    g = m["given"][a]
                    c.execute("INSERT INTO manuscript_authors VALUES (?,?,?,?,?)",
                              (m["id"], pos, g["name"], g["email"], g["orcid"]))

    def relevance(self, mix: dict, exclude: set[str]) -> dict[str, int]:
        """Latent relevance: cosine of the manuscript's topic mix with each active person's expertise vector."""
        m = [mix.get(t, 0.0) for t in TOPICS]
        mn = math.sqrt(sum(x * x for x in m)) or 1.0
        out = {}
        for pid in self.recently_active:
            if pid in exclude:
                continue
            v = self.persons[pid].vec
            cos = sum(a * b for a, b in zip(m, v)) / (mn * (math.sqrt(sum(x * x for x in v)) or 1.0))
            g = 2 if cos >= 0.8 else 1 if cos >= 0.5 else 0
            if g:
                out[pid] = g
        return out

    def build(self, db_path: Path = DB_PATH, gt_path: Path = GT_PATH) -> dict:
        t0 = time.time()
        self.institutions()
        self.people()
        self.relations()
        self.publications()
        obs = self.observe()
        mss = self.manuscripts(obs)
        self.recently_active = sorted({a for w in self.papers.values() if w["year"] >= YEAR - 10 for a in w["authors"]})
        self.write(db_path, obs, mss)
        world = {"persons": {p.pid: {"name": p.name, "career": p.career, "email": p.email}
                             for p in self.persons.values()},
                 "institutions": {i: {"domain": d["domain"]} for i, d in self.insts.items()},
                 "papers": {w: {"year": v["year"], "authors": v["authors"], "consortium": v["consortium"]}
                            for w, v in self.papers.items()}}
        gt = oracle.ground_truth(world, obs, mss)
        counts = Counter(n["type"] for n in self.noise)
        for m in mss:
            g = gt["manuscripts"][m["id"]]
            g.update({"kind": m["kind"], "authors": m["authors"], "given": m["given"], "topic_mix": m["topic_mix"],
                      "injection": m["injection"], "suggestions": m["suggestions"],
                      "relevance": self.relevance(m["topic_mix"], set(m["authors"]))})
        gt.update({
            "profile": "realistic", "seed": self.seed, "authors": self.n, "submitted_year": YEAR,
            "noise_rates": self.noise_rates, "noise_counts": dict(sorted(counts.items())), "noise": self.noise,
            "record_person": {r: v["person"] for r, v in obs["records"].items()},
            "stats": {"persons": len(self.persons), "records": len(obs["records"]), "institutions": len(self.insts),
                      "papers": len(self.papers), "consortium_papers": sum(w["consortium"] for w in self.papers.values()),
                      "authorships": sum(len(w["authors"]) for w in self.papers.values()),
                      "manuscripts": len(mss), "suggestions": sum(len(m["suggestions"]) for m in mss),
                      "noise_items": len(self.noise)},
        })
        gt_path.write_text(json.dumps(gt, sort_keys=True, separators=(",", ":")), encoding="utf-8", newline="\n")
        gt["stats"]["seconds"] = round(time.time() - t0, 1)
        return gt


def build(db_path: Path = DB_PATH, gt_path: Path = GT_PATH, seed: int = 42, authors: int = 5000,
          noise: dict | None = None) -> dict:
    return Generator(seed, authors, noise).build(db_path, gt_path)


def fingerprint(db_path: Path) -> str:
    """Hash of the database content (row data, not file bytes), for determinism checks."""
    import sqlite3
    h = hashlib.sha256()
    conn = sqlite3.connect(str(db_path))
    for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        for row in conn.execute(f"SELECT * FROM {t} ORDER BY 1, 2"):
            h.update(repr(row).encode())
    conn.close()
    return h.hexdigest()
