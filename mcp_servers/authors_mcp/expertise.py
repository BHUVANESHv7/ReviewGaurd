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
