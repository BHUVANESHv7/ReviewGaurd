"""OpenAlex importer (data/ingest_openalex.py), offline: a fake OpenAlex serves a small generated world."""
from __future__ import annotations

import asyncio
import json
import random
import sqlite3

import pytest

from data import ingest_openalex as oa

TOPICS = {
    "graph neural networks": "graph neural network message passing node embedding spectral convolution "
                             "traffic forecasting link prediction heterogeneous graphs attention",
    "federated learning": "federated learning client aggregation privacy differential secure heterogeneous "
                          "devices communication efficient optimisation non iid data",
    "protein folding": "protein structure folding prediction residue contact alignment molecular dynamics "
                       "sequence evolutionary coevolution structural biology",
}


def fake_world(seed: int = 1, per_topic: int = 40) -> dict[str, list[dict]]:
    """OpenAlex-shaped works per query. Each topic has its own group of 12 authors at 3 institutions."""
    rnd = random.Random(seed)
    world: dict[str, list[dict]] = {}
    n = 0
    for t, (topic, vocab) in enumerate(TOPICS.items()):
        words = vocab.split()
        people = [{"id": f"https://openalex.org/A{t}{i:03d}", "display_name": f"Person{t}{i} Surname{t}{i}",
                   "orcid": f"https://orcid.org/0000-000{t}-{i:04d}-0000" if i % 2 == 0 else None}
                  for i in range(12)]
        insts = [{"id": f"https://openalex.org/I{t}{k}", "display_name": f"University {t}-{k}",
                  "ror": f"https://ror.org/0{t}{k}", "country_code": "GB"} for k in range(3)]
        works = []
        for j in range(per_topic):
            n += 1
            team = rnd.sample(people, rnd.randint(2, 4))
            abstract = " ".join(rnd.choice(words) for _ in range(70))
            inv: dict[str, list[int]] = {}
            for pos, w in enumerate(abstract.split()):
                inv.setdefault(w, []).append(pos)
            works.append({
                "id": f"https://openalex.org/W{n:05d}", "title": f"{topic.title()} study {j}",
                "abstract_inverted_index": inv, "publication_year": 2018 + j % 8,
                "doi": f"https://doi.org/10.1/{n}",
                "keywords": [{"display_name": topic}, {"display_name": words[j % len(words)]}],
                "authorships": [{"author": p, "institutions": [insts[int(p["id"][-3:]) % 3]]} for p in team],
            })
        world[topic] = works
    return world


def fake_fetch(world: dict[str, list[dict]], calls: list | None = None):
    def fetch(path: str, params: dict) -> dict:
        assert path == "/works" and "select" in params
        if calls is not None:
            calls.append(params)
        if "search" in params:
            works = world[params["search"]]
        else:  # filter=author.id:A1|A2,from_publication_date:...
            ids = set(params["filter"].split(",")[0].removeprefix("author.id:").split("|"))
            works = [w for ws in world.values() for w in ws
                     if any(a["author"]["id"].rsplit("/", 1)[-1] in ids for a in w["authorships"])]
        page = params["per-page"]
        start = 0 if params["cursor"] == "*" else int(params["cursor"])
        chunk = works[start:start + page]
        nxt = start + page
        return {"results": chunk, "meta": {"next_cursor": str(nxt) if nxt < len(works) else None}}
    return fetch


def q(db, sql, args=()):
    c = sqlite3.connect(db)
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def test_refuses_a_database_that_holds_other_data(tmp_path, template_db):
    import shutil
    db = tmp_path / "synthetic.db"
    shutil.copy(template_db, db)  # the planted fixture stands in for the synthetic dataset
    before = q(db, "SELECT COUNT(*) FROM authors")
    with pytest.raises(oa.NotAnOpenAlexDatabase):
        oa.ingest(["graph neural networks"], 50, 2016, fake_fetch(fake_world()), db, log=lambda _: None)
    assert q(db, "SELECT COUNT(*) FROM authors") == before
    assert q(db, "SELECT name FROM sqlite_master WHERE name = 'dataset_info'") == []


def test_ingest_stores_works_authors_and_affiliation_spans(tmp_path):
    db = tmp_path / "openalex.db"
    calls: list = []
    works = oa.ingest(["graph neural networks", "federated learning"], 30, 2016,
                      fake_fetch(fake_world(), calls=calls), db, log=lambda _: None)
    assert len(works) == 60 and q(db, "SELECT COUNT(*) FROM works") == [(60,)]
    # paging: one page of 30 per query reaches --per-query, so no second call
    assert len(calls) == 2 and all(c["per-page"] == 30 for c in calls)
    assert q(db, "SELECT COUNT(DISTINCT id) FROM authors") == [(24,)]
    assert q(db, "SELECT orcid FROM authors WHERE id = 'A0000'") == [("0000-0000-0000-0000",)]
    # one span per (author, institution), the latest open
    spans = q(db, "SELECT author_id, institution_id, start_year, end_year FROM author_affiliations")
    assert len(spans) == len({(a, i) for a, i, _, _ in spans}) == 24
    assert all(e is None for _, _, _, e in spans)  # each fake author has one institution, so it is current
    assert q(db, "SELECT value FROM dataset_info WHERE key='source'") == [('"openalex"',)]


def test_collapse_touches_only_the_given_authors(tmp_path):
    db = tmp_path / "openalex.db"
    oa.open_target(db)
    c = sqlite3.connect(db)
    c.execute("INSERT INTO institutions VALUES ('I1', NULL, 'One', NULL, NULL)")
    c.execute("INSERT INTO institutions VALUES ('I2', NULL, 'Two', NULL, NULL)")
    for aid in ("A1", "A2"):
        c.execute("INSERT INTO authors VALUES (?, ?, ?, NULL, NULL, NULL)", (aid, aid, aid.lower()))
    c.executemany("INSERT INTO author_affiliations VALUES (?,?,?,?)",
                  [("A1", "I1", 2015, 2015), ("A1", "I1", 2017, 2017), ("A1", "I2", 2020, 2020),
                   ("A2", "I1", 2010, 2014)])
    oa.collapse_affiliations(c, ["A1"])
    c.commit()
    rows = c.execute("SELECT * FROM author_affiliations ORDER BY author_id, institution_id").fetchall()
    c.close()
    assert rows == [("A1", "I1", 2015, 2017), ("A1", "I2", 2020, None), ("A2", "I1", 2010, 2014)]


def test_manuscripts_are_held_out_and_never_reimported(tmp_path):
    db = tmp_path / "openalex.db"
    world = fake_world()
    works = oa.ingest(list(TOPICS), 40, 2016, fake_fetch(world), db, log=lambda _: None)
    made = oa.make_manuscripts(db, works, 3)
    assert made == ["MS-OA001", "MS-OA002", "MS-OA003"]
    held = json.loads(q(db, "SELECT value FROM dataset_info WHERE key='held_out_works'")[0][0])
    assert len(held) == 3
    for wid in held:
        assert q(db, "SELECT COUNT(*) FROM works WHERE id = ?", (wid,)) == [(0,)]
        assert q(db, "SELECT COUNT(*) FROM authorships WHERE work_id = ?", (wid,)) == [(0,)]
    # every manuscript author still has at least two papers, so they can be identified and checked
    for (mid,) in q(db, "SELECT id FROM manuscripts"):
        authors = q(db, "SELECT name, orcid FROM manuscript_authors WHERE manuscript_id = ?", (mid,))
        assert len(authors) >= 2
        for name, _ in authors:
            aid = q(db, "SELECT id FROM authors WHERE name = ?", (name,))[0][0]
            assert q(db, "SELECT COUNT(*) FROM authorships WHERE author_id = ?", (aid,))[0][0] >= 2
    # the manuscripts cover different topics (round-robin over the queries)
    assert len({k[0] for k in q(db, "SELECT keywords FROM manuscripts")}) == 3
    # a second import of the same queries does not bring the held-out papers back
    oa.ingest(list(TOPICS), 40, 2016, fake_fetch(world), db, log=lambda _: None)
    for wid in held:
        assert q(db, "SELECT COUNT(*) FROM works WHERE id = ?", (wid,)) == [(0,)]
    assert oa.make_manuscripts(db, works, 1) == ["MS-OA004"]


def test_parse_work_skips_authors_and_institutions_without_ids():
    w = oa.parse_work({"id": "https://openalex.org/W1", "title": " T ", "publication_year": None,
                       "authorships": [{"author": {}}, {"author": {"id": "https://openalex.org/A9",
                                                                   "display_name": "Ann Lee"},
                                                       "institutions": [{"id": None}, {"id": "https://openalex.org/I3",
                                                                                        "display_name": "U"}]}]},
                      "q", 2016)
    assert w["title"] == "T" and w["year"] == 2016 and w["abstract"] == ""
    assert [a["id"] for a in w["authors"]] == ["A9"] and [i["id"] for i in w["authors"][0]["institutions"]] == ["I3"]
    assert w["authors"][0]["position"] == 1
    assert oa.parse_work({"id": "https://openalex.org/W2", "title": ""}, "q", 2016) is None


def test_app_runs_end_to_end_on_an_openalex_database(env, monkeypatch):
    """The workflow runs on the imported data: authors resolve, candidates are vetted, a shortlist is made."""
    db = env / "openalex.db"
    res = oa.build(list(TOPICS), 40, 2016, 3, db, fake_fetch(fake_world()), link=True, users=False,
                   log=lambda _: None)
    assert res["manuscripts"] and res["totals"]["works"] == 117
    monkeypatch.setenv("RG_DB_PATH", str(db))
    from app.config import Settings
    from app.db import Store
    from app.jobs import JobManager
    store = Store(db)
    jm = JobManager(store, Settings(), providers=[])
    rid = jm.create_run(res["manuscripts"][0], {"topics": {"require_confirmation": False}})
    asyncio.run(jm.execute(rid))
    run = store.one("SELECT status, error, state FROM runs WHERE id = ?", (rid,))
    state = json.loads(run["state"])
    store.close()
    assert run["status"] == "awaiting_approval", run["error"]
    assert state["ms_context"]["unresolved_authors"] == []
    verdicts = {r["verdict"] for r in state["reports"].values()}
    # the manuscript's co-authors are in the pool (same topic group), so real conflicts are found
    assert "CONFLICT" in verdicts
    assert all(state["reports"][s["author_id"]]["verdict"] == "CLEAR" for s in state["shortlist"])


def test_manuscript_authors_get_their_full_history(tmp_path):
    """A topic search sees a few papers per author; the expansion fetches the rest, so conflicts can be found."""
    db = tmp_path / "openalex.db"
    world = fake_world()
    calls: list = []
    fetch = fake_fetch(world, calls=calls)
    works = oa.ingest(list(TOPICS), 8, 2016, fetch, db, log=lambda _: None)  # only 8 papers per topic
    assert q(db, "SELECT COUNT(*) FROM works") == [(24,)]
    made = oa.make_manuscripts(db, works, 2, min_abstract=0, fetch=fetch, log=lambda _: None)
    assert len(made) == 2
    assert any("filter" in c and c["filter"].startswith("author.id:") for c in calls)
    assert q(db, "SELECT COUNT(*) FROM works")[0][0] > 24 - 2  # history added, minus the 2 held-out papers
    held = json.loads(q(db, "SELECT value FROM dataset_info WHERE key='held_out_works'")[0][0])
    for wid in held:  # the expansion fetched them again, but they stay out
        assert q(db, "SELECT COUNT(*) FROM works WHERE id = ?", (wid,)) == [(0,)]
