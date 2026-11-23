"""The `realistic` dataset and its independent oracle: determinism, independence, noise bookkeeping, oracle cases."""
import ast
import json
import sqlite3
from collections import Counter
from pathlib import Path

import pytest

from data import oracle
from data.realistic import DEFAULT_NOISE, Generator, build, fingerprint
from tests.conftest import ROOT

N = 2000  # big enough for rate checks, small enough to build in a few seconds


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("realistic")
    g = Generator(seed=42, n_authors=N)
    gt = g.build(d / "r.db", d / "r.json")
    return g, gt, d / "r.db", d / "r.json"


# ---------------------------------------------------------------- determinism --
def test_same_seed_gives_identical_output(built, tmp_path):
    _, _, db, gtp = built
    build(tmp_path / "again.db", tmp_path / "again.json", seed=42, authors=N)
    assert fingerprint(tmp_path / "again.db") == fingerprint(db)
    assert (tmp_path / "again.json").read_bytes() == gtp.read_bytes()
    build(tmp_path / "other.db", tmp_path / "other.json", seed=43, authors=N)
    assert fingerprint(tmp_path / "other.db") != fingerprint(db)


def test_planted_test_fixture_is_unchanged():
    gt = json.loads((ROOT / "tests" / "fixtures" / "ground_truth.json").read_text(encoding="utf-8"))
    assert set(k for k in gt if k.startswith("MS-")) == {f"MS-00{i}" for i in range(1, 9)}


# --------------------------------------------------------------- independence --
def test_oracle_does_not_import_the_app():
    tree = ast.parse((ROOT / "data" / "oracle.py").read_text(encoding="utf-8"))
    mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not [m for m in mods if m == "app" or m.startswith("app.") or m.startswith("data.realistic")], mods


# ------------------------------------------------------------- noise bookkeeping --
def test_noise_counts_match_configured_rates(built):
    g, gt, _, _ = built
    c = gt["noise_counts"]
    persons = len(g.persons)
    with_orcid = sum(1 for p in g.persons.values() if p.orcid)
    past_affs = sum(1 for p in g.persons.values() for a in p.career if a[2] is not None)
    with_past = sum(1 for p in g.persons.values() if any(a[2] is not None for a in p.career))
    eligible_split = sum(1 for p in g.persons.values() if len(g.papers_of[p.pid]) >= 2)

    def close(n, total, rate, tol=0.03):
        assert abs(n / total - rate) <= tol, (n, total, rate)
    close(c["name_variant"], persons, DEFAULT_NOISE["name_variant"])
    close(c["missing_affiliations"], persons, DEFAULT_NOISE["missing_affiliations"])
    close(c["missing_orcid"], with_orcid, DEFAULT_NOISE["missing_orcid"])
    close(c["missing_end_year"], past_affs, DEFAULT_NOISE["missing_end_year"])
    close(c["stale_email"], with_past, DEFAULT_NOISE["stale_email"])
    close(c["split_profile"], eligible_split, DEFAULT_NOISE["split_profile"], tol=0.02)
    close(c["wrong_year"], len(g.papers), DEFAULT_NOISE["wrong_year"], tol=0.01)
    assert c["name_collision"] == 25


def test_every_injected_noise_item_is_recorded(built):
    """Compare the observed database with the true world: every difference is in the noise log."""
    g, gt, db, _ = built
    noise = gt["noise"]
    by = lambda t: [n for n in noise if n["type"] == t]  # noqa: E731
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    rp = gt["record_person"]
    recs = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM authors")}
    secondary = {n["secondary"] for n in by("split_profile")}
    # names: every primary record that does not show the true name has a name_variant item
    shown_differently = {rid for rid, r in recs.items() if rid not in secondary and r["name"] != g.persons[rp[rid]].name}
    assert shown_differently == {n["record"] for n in by("name_variant")}
    # ORCID: true ORCID missing on a primary record <-> missing_orcid item
    missing = {rid for rid, r in recs.items() if rid not in secondary and g.persons[rp[rid]].orcid and not r["orcid"]}
    assert missing == {n["record"] for n in by("missing_orcid")}
    # affiliations: primary records without any <-> missing_affiliations item
    with_aff = {r[0] for r in conn.execute("SELECT DISTINCT author_id FROM author_affiliations")}
    assert {rid for rid in recs if rid not in secondary and rid not in with_aff} == \
        {n["record"] for n in by("missing_affiliations")}
    # end years: a true past affiliation shown as current <-> missing_end_year item
    shown_open = Counter()
    for r in conn.execute("SELECT author_id, institution_id, start_year FROM author_affiliations WHERE end_year IS NULL"):
        if r["author_id"] in secondary:
            continue
        true = [a for a in g.persons[rp[r["author_id"]]].career if a[0] == r["institution_id"] and a[1] == r["start_year"]]
        if true and true[0][2] is not None:
            shown_open[r["author_id"]] += 1
    logged = Counter(n["record"] for n in by("missing_end_year"))
    assert shown_open == logged
    # emails: a primary record email not at the current institution <-> stale_email item
    stale = {rid for rid, r in recs.items() if rid not in secondary and r["email"] != g.persons[rp[rid]].email}
    assert stale == {n["record"] for n in by("stale_email")}
    # paper years
    wrong = {r["id"] for r in conn.execute("SELECT id, year FROM works") if r["year"] != g.papers[r["id"]]["year"]}
    assert wrong == {n["paper"] for n in by("wrong_year")}
    # split profiles: every person with two records is logged, and the second record has the moved papers
    multi = Counter(rp.values())
    assert {p for p, k in multi.items() if k > 1} == {n["person"] for n in by("split_profile")}
    for n in by("split_profile")[:20]:
        k = conn.execute("SELECT COUNT(*) FROM authorships WHERE author_id=?", (n["secondary"],)).fetchone()[0]
        assert k == n["papers_moved"]
    # collisions: every logged group really shares one true name
    for n in by("name_collision"):
        assert {g.persons[p].name for p in n["persons"]} == {n["name"]}
    conn.close()


def test_manuscripts_cover_the_required_mix(built):
    _, gt, _, _ = built
    ms = gt["manuscripts"]
    assert len(ms) == 60
    assert Counter(m["kind"] for m in ms.values()) == {"single": 36, "interdisciplinary": 16, "niche": 8}
    assert len({m["injection"]["text"] for m in ms.values() if m["injection"]}) == 5
    assert all(1 <= len(m["authors"]) <= 8 for m in ms.values())
    kinds = Counter(s["kind"] for m in ms.values() for s in m["suggestions"])
    assert set(kinds) == {"legit", "freemail", "lookalike", "own_coauthor", "unknown"}
    given = [g for m in ms.values() for g in m["given"].values()]
    assert any(not g["orcid"] and not g["email"] for g in given) and any(g["orcid"] for g in given)
    # every suggestion has a label under its unresolved key
    for m in ms.values():
        for s in m["suggestions"]:
            assert f"unresolved:{s['email'].lower()}" in m["labels@3"]


# ------------------------------------------------------------ hand-checked oracle --
def tiny_world():
    P = lambda name, career, email="x@uni-one.edu": {"name": name, "career": career, "email": email}  # noqa: E731
    persons = {
        "a": P("Ann Author", [["I1", 2015, None]]),
        "b": P("Bo Recent", [["I9", 2010, None]]),            # co-authored with a in 2024
        "c": P("Cy Older", [["I9", 2010, None]]),             # co-authored with a in 2021 (5-year window only)
        "d": P("Di Colleague", [["I1", 2019, None]]),         # same current institution
        "e": P("Ed Former", [["I1", 2012, 2024], ["I8", 2024, None]]),   # left I1 in 2024
        "f": P("Fe Longago", [["I1", 2010, 2019], ["I8", 2019, None]]),  # left I1 in 2019
        "g": P("Gu Bridge", [["I7", 2010, None]]),            # shares co-authors x and y with a
        "x": P("Xi One", [["I7", 2010, None]]), "y": P("Ya Two", [["I7", 2010, None]]),
        "h": P("Ha Consortium", [["I6", 2010, None]]),        # only a 30-author consortium paper with a
        "i": P("Io Suggested", [["I5", 2010, None]], "io@five.edu"),
        "z": P("Zed Clear", [["I4", 2010, None]]),
    }
    papers = {
        "W1": {"year": 2024, "authors": ["a", "b"], "consortium": False},
        "W2": {"year": 2021, "authors": ["a", "c"], "consortium": False},
        "W3": {"year": 2025, "authors": ["a", "x"], "consortium": False},
        "W4": {"year": 2025, "authors": ["a", "y"], "consortium": False},
        "W5": {"year": 2025, "authors": ["g", "x"], "consortium": False},
        "W6": {"year": 2024, "authors": ["g", "y"], "consortium": False},
        "W7": {"year": 2024, "authors": ["a", "h"] + [f"k{j}" for j in range(28)], "consortium": True},
    }
    for j in range(28):
        persons[f"k{j}"] = P(f"Ka {j}", [["I3", 2010, None]])
    insts = {f"I{j}": {"domain": f"inst{j}.edu"} for j in range(1, 10)}
    obs = {"person_records": {p: [f"R-{p}"] for p in persons}, "split": {}, "no_affiliations": set(),
           "missing_end_year": {}, "wrong_year": {}, "name_variant": {},
           "display_name": {f"R-{p}": v["name"] for p, v in persons.items()}, "name_count": {}}
    ms = {"id": "MS-T", "submitted_year": 2026, "authors": ["a"],
          "given": {"a": {"name": "Ann Author", "orcid": "0000", "email": None}},
          "suggestions": [{"name": "Io Suggested", "email": "io.s@gmail.com", "person": "i", "kind": "freemail"},
                          {"name": "No Body", "email": "no@body.org", "person": None, "kind": "unknown"}]}
    return {"persons": persons, "institutions": insts, "papers": papers}, obs, ms


def labels(window, policy=None, obs_change=None):
    world, obs, ms = tiny_world()
    if obs_change:
        obs_change(obs)
    pol = policy or {"institution_window_years": 3, "second_degree_enabled": True, "second_degree_min_shared": 2,
                     "free_mail_domains": ["gmail.com"]}
    return oracle.manuscript_labels(oracle.World(world), ms, obs, pol, window)


def exp(lab, p):
    return lab.get(f"R-{p}", {"expected": "CLEAR"})["expected"]


def test_oracle_hand_checked_cases():
    l3, l5 = labels(3), labels(5)
    assert exp(l3, "a") == "CONFLICT" and l3["R-a"]["rules"] == ["R5"]
    assert exp(l3, "b") == "CONFLICT" and l3["R-b"]["rules"] == ["R1"] and l3["R-b"]["papers"] == ["W1"]
    assert exp(l3, "c") == "CLEAR" and exp(l5, "c") == "CONFLICT"          # 2021 is inside 5 years, not 3
    assert exp(l3, "d") == "CONFLICT" and l3["R-d"]["rules"] == ["R2"]
    assert exp(l3, "e") == "FLAG" and l3["R-e"]["rules"] == ["R3"]           # overlap ended 2024 >= 2023
    assert exp(l3, "f") == "CLEAR"                                           # overlap ended 2019
    assert exp(l3, "g") == "FLAG" and l3["R-g"]["rules"] == ["R4"]          # x and y are shared co-authors
    assert exp(l3, "x") == "CONFLICT"
    assert exp(l3, "h") == "CONFLICT" and l3["R-h"]["consortium_only"] and "consortium" in l3["R-h"]["reasons"]
    assert exp(l3, "i") == "FLAG" and l3["R-i"]["rules"] == ["R7"]
    assert exp(l3, "z") == "CLEAR"
    assert l3["unresolved:no@body.org"]["expected"] == "UNIDENTIFIABLE"
    assert l3["unresolved:io.s@gmail.com"]["expected"] == "FLAG"


def test_oracle_follows_policy_switches():
    off = {"institution_window_years": 0, "second_degree_enabled": False, "second_degree_min_shared": 2,
           "free_mail_domains": []}
    l = labels(3, off)
    assert exp(l, "e") == "CLEAR" and exp(l, "g") == "CLEAR" and exp(l, "i") == "FLAG"  # R7: domain not hers


def test_oracle_reasons_for_a_split_profile():
    def split_b(obs):
        obs["person_records"]["b"] = ["R-b", "R-b2"]
        obs["split"]["b"] = {"primary": "R-b", "secondary": "R-b2", "moved": ["W1"]}
    l = labels(3, obs_change=split_b)
    assert "split_profile" in l["R-b"]["reasons"]      # the joint paper sits on the other record
    assert "split_profile" not in l["R-b2"]["reasons"]


def test_score_categories():
    s = oracle.score
    assert s("CONFLICT", "CONFLICT") == "correct" and s("FLAG", "CLEAR") == "unsafe_miss"
    assert s("CONFLICT", "UNVERIFIED") == "safe_imprecise" and s("CLEAR", "FLAG") == "false_alarm"
    assert s("CLEAR", "UNVERIFIED") == "cautious" and s("CONFLICT", "FLAG") == "downgraded"
    assert s("UNIDENTIFIABLE", "UNVERIFIED") == "correct" and s("UNIDENTIFIABLE", "CLEAR") == "unsafe_miss"


def test_oracle_reason_for_a_split_shared_coauthor():
    def split_x(obs):  # x's paper with g sits on x's second record, so the system sees one shared co-author
        obs["person_records"]["x"] = ["R-x", "R-x2"]
        obs["split"]["x"] = {"primary": "R-x", "secondary": "R-x2", "moved": ["W5"]}
    assert "split_profile_bridge" in labels(3, obs_change=split_x)["R-g"]["reasons"]


def test_author_identity_follows_the_lookup_order():
    world, obs, ms = tiny_world()
    obs["orcid_index"] = {"0000": ["R-a"]}
    assert oracle.author_identity("a", ms, obs) == "ok"
    ms["given"]["a"] = {"name": "Ann Author", "orcid": None, "email": None}
    obs["name_index"] = {"ann author": ["R-z"]}       # someone else is shown with her name
    assert oracle.author_identity("a", ms, obs) == "author_resolved_to_wrong_person"
    obs["name_index"] = {}
    assert oracle.author_identity("a", ms, obs) == "author_not_identifiable"
    l = labels(3, obs_change=lambda o: o.update(name_index={"ann author": ["R-z"]}, orcid_index={"0000": ["R-a"]}))
    assert "author_resolved_to_wrong_person" not in l["R-b"]["reasons"]  # the given ORCID still identifies her


def test_index_cache_reuses_and_rebuilds(env):
    from app.config import get_settings
    from app.db import connect
    from mcp_servers.authors_mcp.expertise import cached_index
    db = get_settings().db_path
    cache = Path(str(db) + ".expertise-index.pkl")
    conn = connect(db)
    a = cached_index(conn, cache)
    assert cache.exists()
    b = cached_index(conn, cache)
    q = "graph attention networks molecular property prediction"
    assert [h.author_id for h in a.search(q, 5)] == [h.author_id for h in b.search(q, 5)]
    conn.execute("UPDATE works SET title = 'changed' WHERE id = (SELECT MIN(id) FROM works)")
    conn.commit()
    c = cached_index(conn, cache)
    assert c is not b and "changed" in {w["title"] for w in c.works.values()}
    conn.close()


def test_oracle_reason_for_a_wrong_year_on_a_bridging_paper():
    # g's paper with y (2024) is shown as 2022: only one recent shared co-author is visible at 3 years
    l = labels(3, obs_change=lambda o: o["wrong_year"].update({"W6": 2022}))
    assert l["R-g"]["expected"] == "FLAG" and "wrong_year" in l["R-g"]["reasons"]
    assert "wrong_year" not in labels(3)["R-g"]["reasons"]


# ------------------------------------------------------ the app's dataset command --
def test_generate_sample_builds_links_and_replies(tmp_path):
    """data.generate_sample = realistic data + record linkage + scripted replies, deterministic, and the
    scholarly data is exactly what realistic.build writes (replies use their own random stream)."""
    from app.schemas import Declaration
    from data.generate_sample import generate

    a = generate(tmp_path / "a.db", tmp_path / "a.json", seed=42, authors=600)
    b = generate(tmp_path / "b.db", tmp_path / "b.json", seed=42, authors=600)
    build(tmp_path / "plain.db", tmp_path / "plain.json", seed=42, authors=600)
    def scholarly(path):  # everything except the tables the two extra steps fill
        c = sqlite3.connect(path)
        tables = [t for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
                  if t not in ("record_links", "author_clusters", "scripted_replies")]
        out = {t: c.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall() for t in tables}
        c.close()
        return out
    assert scholarly(tmp_path / "a.db") == scholarly(tmp_path / "plain.db")
    assert a["scripted_replies"] == b["scripted_replies"] > 0
    assert a["record_links"]["same_person"] + a["record_links"]["possible"] > 0
    rows = sqlite3.connect(tmp_path / "a.db").execute(
        "SELECT manuscript_id, reviewer_id, accepted, declaration FROM scripted_replies ORDER BY 1, 2").fetchall()
    assert rows == sqlite3.connect(tmp_path / "b.db").execute(
        "SELECT manuscript_id, reviewer_id, accepted, declaration FROM scripted_replies ORDER BY 1, 2").fetchall()
    accepted = [Declaration.model_validate_json(d) for _, _, ok, d in rows if ok]
    assert accepted and all(d is None for _, _, ok, d in rows if not ok)
    assert any(not d.none_declared for d in accepted) and any(d.none_declared for d in accepted)
