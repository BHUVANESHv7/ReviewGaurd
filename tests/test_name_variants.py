"""Step 3: identifying a manuscript author whose record shows another form of the name, only when confirmed.
Opt-in (policy identify_authors_by_name_form, off by default)."""
import json
import sqlite3

from app.config import get_settings
from app.schemas import FindAuthorsResult
from app.text import name_forms_compatible, name_key
from tests.test_mcp import go
from tests.test_workflow import run_to_gate

ON = {"identify_authors_by_name_form": True}


def test_name_forms_compatible():
    ok = [("Maya Okafor", "M. Okafor"), ("Maya Okafor", "Okafor Maya"), ("Maya Okafor", "M. A. Okafor"),
          ("José García-Lindqvist", "J. Garcia Lindqvist"), ("Zoë Müller", "Zoe Muller")]
    no = [("Maya Okafor", "Mina Okafor"), ("Maya Okafor", "Maya Okafore"), ("Maya Okafor", "Okafor"),
          ("Maya Okafor", "K. Okafor"), ("", "M. Okafor")]
    assert all(name_forms_compatible(a, b) for a, b in ok)
    assert not any(name_forms_compatible(a, b) for a, b in no)


def _first_author(ground_truth, ms="MS-001"):
    """(record id, true name, current institution domain) of a manuscript's first author in the small set."""
    aid = ground_truth[ms]["author_ids"][0]
    c = sqlite3.connect(str(get_settings().db_path))
    name = c.execute("SELECT name FROM authors WHERE id=?", (aid,)).fetchone()[0]
    dom = c.execute("SELECT i.email_domain FROM author_affiliations f JOIN institutions i ON i.id=f.institution_id "
                    "WHERE f.author_id=? AND f.end_year IS NULL", (aid,)).fetchone()[0]
    c.close()
    return aid, name, dom


def _show_initials(aid, name, extra_twin=None):
    first, last = name.split(" ", 1)
    shown = f"{first[0]}. {last}"
    c = sqlite3.connect(str(get_settings().db_path))
    c.execute("UPDATE authors SET name=?, name_key=? WHERE id=?", (shown, name_key(shown), aid))
    if extra_twin:  # a second, different record with a compatible name form
        c.execute("INSERT INTO authors VALUES (?,?,?,?,?,?)", (extra_twin, shown, name_key(shown), None, None, "gnn"))
    c.commit()
    c.close()
    return shown


def _give_author(ms, position, email):
    c = sqlite3.connect(str(get_settings().db_path))
    c.execute("UPDATE manuscript_authors SET orcid=NULL, email=? WHERE manuscript_id=? AND position=?",
              (email, ms, position))
    c.commit()
    c.close()


def test_find_name_variants_tool(env, ground_truth):
    aid, name, _ = _first_author(ground_truth)
    _show_initials(aid, name)

    async def fn(box, store):
        return await box.call("find_name_variants", {"name": name}, FindAuthorsResult)
    res = go(env, fn)
    assert res.matched_on == "name_variant" and aid in [m.author_id for m in res.matches]


def test_author_shown_with_initials_is_identified_when_confirmed(env, ground_truth):
    aid, name, dom = _first_author(ground_truth)
    _show_initials(aid, name)
    _give_author("MS-001", 0, f"not.on.record@{dom}")  # exact email fails; its domain is the author's institution
    store, _, rid, v = run_to_gate(env, "MS-001", ON)
    state = json.loads(store.one("SELECT state FROM runs WHERE id=?", (rid,))["state"])
    ids = {a["author_id"] for a in state["ms_context"]["authors"]}
    assert aid in ids
    assert any("identified as" in w and "confirmed by" in w for w in v["warnings"])
    assert not any("not found in the author database" in w and name in w for w in v["warnings"])


def test_ambiguous_name_form_stays_unidentified(env, ground_truth):
    aid, name, dom = _first_author(ground_truth)
    _show_initials(aid, name, extra_twin="A9999")
    _give_author("MS-001", 0, f"not.on.record@{dom}")
    _, _, _, v = run_to_gate(env, "MS-001", ON)
    w = [x for x in v["warnings"] if name in x]
    assert w and "not found in the author database" in w[0] and "2 records have a compatible name form" in w[0]
    assert all(r["verdict"] != "CLEAR" for r in v["reports"].values())  # unidentified author: nobody is cleared


def test_off_by_default_the_author_stays_unidentified(env, ground_truth):
    aid, name, dom = _first_author(ground_truth)
    _show_initials(aid, name)
    _give_author("MS-001", 0, f"not.on.record@{dom}")
    _, _, _, v = run_to_gate(env, "MS-001")
    assert v["policy"]["identify_authors_by_name_form"] is False
    assert any("not found in the author database" in w and name in w for w in v["warnings"])
    assert not any("identified as" in w for w in v["warnings"])
