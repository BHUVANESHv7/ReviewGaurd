"""Expertise search: who has published on what this manuscript is about?

Two retrievers over author profiles (their recent papers), fused with
Reciprocal Rank Fusion (RRF):
  * TF-IDF cosine (1-2 grams): good at exact technical phrases.
  * BM25: good at term-frequency saturation and length normalisation.
Benchmarks on reviewer matching show classical TF-IDF is competitive with
dense embeddings, and fusion is more robust than either alone.

The index also keeps per-paper vectors so each hit can cite the papers that
make the author relevant (explainability for the editor).
"""
from __future__ import annotations

import hashlib
import math
import os
import pickle
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, TfidfVectorizer

TOKEN = re.compile(r"[a-z][a-z0-9\-]+")
RRF_K = 60
PROFILE_YEARS = 10


def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN.findall(text.lower()) if t not in ENGLISH_STOP_WORDS and len(t) > 2]


@dataclass
class Hit:
    author_id: str
    name: str
    score: float
    rank: int
    matched_works: list[dict]


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = [Counter(d) for d in docs]
        self.lens = np.array([len(d) for d in docs], dtype=float)
        self.avg = float(self.lens.mean()) if len(docs) else 0.0
        df: Counter = Counter()
        for d in self.docs:
            df.update(d.keys())
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: list[str]) -> np.ndarray:
        out = np.zeros(len(self.docs))
        q = [t for t in set(query) if t in self.idf]
        for i, d in enumerate(self.docs):
            s = 0.0
            for t in q:
                f = d.get(t, 0)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self.lens[i] / self.avg))
            out[i] = s
        return out


class ExpertiseIndex:
    def __init__(self, conn: sqlite3.Connection, reference_year: int = 2026):
        rows = conn.execute("""
            SELECT a.id AS author_id, a.name, w.id AS work_id, w.title, w.abstract, w.year
            FROM authors a JOIN authorships s ON s.author_id = a.id JOIN works w ON w.id = s.work_id
            WHERE w.year >= ?
        """, (reference_year - PROFILE_YEARS,)).fetchall()
        works: dict[str, dict] = {}
        by_author: dict[str, list[str]] = defaultdict(list)
        self.names: dict[str, str] = {}
        for r in rows:
            works[r["work_id"]] = {"work_id": r["work_id"], "title": r["title"], "year": r["year"],
                                   "text": f"{r['title']}. {r['title']}. {r['abstract'] or ''}"}
            by_author[r["author_id"]].append(r["work_id"])
            self.names[r["author_id"]] = r["name"]
        self.author_ids = sorted(by_author)
        self.author_works = {a: by_author[a] for a in self.author_ids}
        self.work_ids = sorted(works)
        self.works = works
        profiles = [" ".join(works[w]["text"] for w in self.author_works[a]) for a in self.author_ids]

        self.vec = TfidfVectorizer(ngram_range=(1, 2), stop_words="english", sublinear_tf=True, min_df=1)
        self.author_matrix = self.vec.fit_transform(profiles) if profiles else None
        self.work_matrix = self.vec.transform([works[w]["text"] for w in self.work_ids]) if profiles else None
        self.work_row = {w: i for i, w in enumerate(self.work_ids)}
        self.bm25 = BM25([tokenize(p) for p in profiles])

    # -- individual retrievers -------------------------------------------------
    def _tfidf_scores(self, query: str) -> np.ndarray:
        q = self.vec.transform([query])
        return (self.author_matrix @ q.T).toarray().ravel()

    def _bm25_scores(self, query: str) -> np.ndarray:
        return self.bm25.scores(tokenize(query))

    @staticmethod
    def _ranks(scores: np.ndarray) -> dict[int, int]:
        order = np.argsort(-scores, kind="stable")
        return {int(i): r + 1 for r, i in enumerate(order) if scores[i] > 0}

    def search(self, query: str, top_k: int = 25, exclude: set[str] | None = None,
               method: str = "hybrid") -> list[Hit]:
        if not self.author_ids or not query.strip():
            return []
        exclude = exclude or set()
        tf, bm = self._tfidf_scores(query), self._bm25_scores(query)
        if method == "tfidf":
            fused = tf
        elif method == "bm25":
            fused = bm
        elif method == "hybrid":
            fused = np.zeros(len(self.author_ids))
            for ranks in (self._ranks(tf), self._ranks(bm)):
                for i, r in ranks.items():
                    fused[i] += 1.0 / (RRF_K + r)
        else:
            raise ValueError(f"unknown method {method}")
        order = [int(i) for i in np.argsort(-fused, kind="stable") if fused[i] > 0
                 and self.author_ids[int(i)] not in exclude][:top_k]
        if not order:
            return []
        # Normalised expertise in [0,1]: TF-IDF cosine relative to the best hit (stable across methods).
        best = max(float(tf[i]) for i in order) or 1.0
        q = self.vec.transform([query])
        hits = []
        for rank, i in enumerate(order, start=1):
            aid = self.author_ids[i]
            hits.append(Hit(aid, self.names[aid], round(float(tf[i]) / best, 4), rank, self._matched_works(aid, q)))
        return hits

    def _matched_works(self, aid: str, q, n: int = 3) -> list[dict]:
        rows = [self.work_row[w] for w in self.author_works[aid]]
        sims = (self.work_matrix[rows] @ q.T).toarray().ravel()
        top = np.argsort(-sims)[:n]
        out = []
        for j in top:
            w = self.works[self.author_works[aid][int(j)]]
            out.append({"work_id": w["work_id"], "title": w["title"], "year": w["year"],
                        "score": round(float(sims[int(j)]), 4)})
        return out


# ---------------------------------------------------------------- component scores --
STRENGTH_PAPERS = 2        # an author's strength in a component: mean similarity of their 2 best-matching papers
REFERENCE_PERCENTILE = 99  # score 100 = the strength of the top 1% of authors in the database for that component


def _author_rows(index: "ExpertiseIndex") -> dict[str, np.ndarray]:
    rows = getattr(index, "_rows_cache", None)
    if rows is None:
        rows = {a: np.array([index.work_row[w] for w in index.author_works[a]], dtype=int) for a in index.author_ids}
        index._rows_cache = rows
    return rows


def component_scores(index: "ExpertiseIndex", components: list[str], author_ids: list[str],
                     n_evidence: int = 3) -> dict:
    """Score each author 0-100 on each manuscript component, from their own recent papers.

    For a component, every indexed paper gets its TF-IDF cosine similarity to the component phrase (the same
    vectoriser as the expertise search). An author's strength is the mean of their two best similarities (one
    matching paper counts half), so a sustained record beats a single paper. The score compares that strength
    with the top 1% of authors in the whole database: 100 means "as strong as the field's top 1%". Each score
    lists the papers it rests on. Deterministic; no model is trained and no LLM is involved."""
    rows = _author_rows(index)
    pos = {a: i for i, a in enumerate(index.author_ids)}
    out = {a: [] for a in author_ids}
    reference, support = {}, {}
    for comp in components:
        sims = (index.work_matrix @ index.vec.transform([comp]).T).toarray().ravel()             if index.work_matrix is not None else np.zeros(0)
        support[comp] = int((sims > 0).sum())
        strength = np.zeros(len(index.author_ids))
        for i, a in enumerate(index.author_ids):
            best = np.sort(sims[rows[a]])[::-1][:STRENGTH_PAPERS]
            strength[i] = float(best.sum()) / STRENGTH_PAPERS
        ref = float(np.percentile(strength, REFERENCE_PERCENTILE)) if len(strength) else 0.0
        if ref <= 0:  # a rare component: fewer than 1% of authors match at all, so the best one sets the scale
            ref = float(strength.max()) if len(strength) else 0.0
        reference[comp] = round(ref, 6)
        for a in author_ids:
            i = pos.get(a)
            if i is None or ref <= 0:
                out[a].append({"component": comp, "score": 0, "evidence": []})
                continue
            r = rows[a]
            order = np.argsort(-sims[r], kind="stable")[:n_evidence]
            ev = []
            for j in order:
                sim = float(sims[r[int(j)]])
                if sim <= 0:
                    break
                w = index.works[index.work_ids[r[int(j)]]]
                ev.append({"work_id": w["work_id"], "title": w["title"], "year": w["year"],
                           "similarity": round(sim, 4)})
            out[a].append({"component": comp, "score": int(round(100 * min(1.0, strength[i] / ref))),
                           "evidence": ev})
    return {"components": list(components), "reference": reference, "supporting_papers": support,
            "authors": [{"author_id": a, "scores": out[a]} for a in author_ids]}


def recent_similar_papers(index: "ExpertiseIndex", query: str, author_ids: list[str], since_year: int,
                          min_similarity: float) -> dict[str, list[dict]]:
    """Each author's papers from `since_year` on whose TF-IDF cosine similarity to `query` is at least
    `min_similarity` (the same similarity the search uses to cite matched papers), best first."""
    out: dict[str, list[dict]] = {a: [] for a in author_ids}
    if index.work_matrix is None or not query.strip():
        return out
    sims = (index.work_matrix @ index.vec.transform([query]).T).toarray().ravel()
    for a in author_ids:
        for w in index.author_works.get(a, []):
            work = index.works[w]
            s = float(sims[index.work_row[w]])
            if work["year"] >= since_year and s >= min_similarity:
                out[a].append({"work_id": w, "title": work["title"], "year": work["year"], "similarity": round(s, 4)})
        out[a].sort(key=lambda p: (-p["similarity"], p["work_id"]))
    return out


def content_signature(conn: sqlite3.Connection) -> str:
    """Hash of everything the index is built from (works, authorships, author names)."""
    h = hashlib.sha256()
    for sql in ("SELECT id, year, title, abstract FROM works ORDER BY id",
                "SELECT work_id, author_id FROM authorships ORDER BY work_id, author_id",
                "SELECT id, name FROM authors ORDER BY id"):
        for row in conn.execute(sql):
            h.update(repr(tuple(row)).encode())
    return h.hexdigest()


def cached_index(conn: sqlite3.Connection, cache: Path) -> ExpertiseIndex:
    """Load the index from `cache` if it was built from the same content; otherwise build and save it."""
    sig = content_signature(conn)
    if cache.exists():
        try:
            with cache.open("rb") as f:
                cached_sig, idx = pickle.load(f)
            if cached_sig == sig:
                return idx
        except Exception:  # noqa: BLE001 - a broken cache is rebuilt
            pass
    idx = ExpertiseIndex(conn)
    tmp = cache.with_suffix(f".{os.getpid()}.tmp")
    with tmp.open("wb") as f:
        pickle.dump((sig, idx), f, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, cache)  # atomic: parallel servers never read half a file
    return idx
