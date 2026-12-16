"""Questions: companies named by the first word of their name, results their author set aside, repeated passages."""
import json

from rtshf import config
from rtshf.db import DB
from rtshf.qa import Answerer
from rtshf.search import Searcher


def _settings(tmp_path, monkeypatch):
    monkeypatch.setenv("RTS_WORKSPACE_ROOTS", str(tmp_path / "ws"))
    return config.load("private", tmp_path / "data")


def test_a_company_is_found_by_the_first_word_of_its_name(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    for sym, name in (("ACME", "Acme Widgets Inc"), ("WIDG", "Widgetry Holdings Corp"), ("ORBL", "Orbital Labs Inc"),
                      ("ORBF", "Orbital Freight Corp"), ("GLBX", "Global Gadgets Inc")):
        db.insert("securities", {"symbol": sym, "name": name})
    for i, sym in enumerate(("ACME", "ORBL", "GLBX")):
        db.insert("theses", {"fingerprint": f"t{i}", "symbol": sym, "project_id": 1, "status": "active", "stance": "long"})
    a = Answerer(db, s)
    assert a.detect("What is my thesis on Acme?")["companies"] == ["ACME"]
    assert a.detect("What about Widgetry?")["companies"] == []          # no call on it, not the subject of any project
    assert a.detect("Is Orbital cheap?")["companies"] == []             # two companies start with the word
    assert a.detect("Is Global still a buy?")["companies"] == []        # a word that starts many company names
    assert a.detect("what is acme doing")["companies"] == []            # a name is capitalised in a question


def test_results_their_author_set_aside_are_not_evidence(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    db.insert("projects", {"id": 1, "slug": "pairs-lab", "name": "Pairs lab", "relevance": "investment"})
    rows = [("Daily run (INVALID: look-ahead in the rebalance)", {"sharpe": 3.9, "t_stat": 27.5}, None),
            ("Industry tilt as published, before the industry-code bug", {"sharpe": 0.9, "t_stat": 4.0}, None),
            ("The industry-code bug: corrected codes give a smaller premium", {"sharpe": 0.2, "t_stat": 2.3}, None),
            ("Pairs book net of costs, 2012-2022 holdout", {"sharpe": 0.38, "p_value": 0.03}, None),
            ("Pairs book, holdout table", {"sharpe": 0.38, "p_value": 0.03}, None),            # the same result again
            ("Value spread, just short of the pre-registered t >= 2.5", {"sharpe": 0.5, "t_stat": 2.1}, None),
            ("Momentum overlay", {"sharpe": 0.6, "t_stat": 3.0}, "rejected")]
    for i, (name, m, verdict) in enumerate(rows):
        db.insert("experiments", {"fingerprint": f"e{i}", "project_id": 1, "name": name, "oos": 1, "costs": "stated",
                                  "verdict": verdict, "metrics": json.dumps(m), "status": "active"})
    a = Answerer(db, s)
    res = a.h_oos_alpha("Which strategies work out of sample?", {"companies": [], "themes": [], "projects": []})
    passing = res["answer"].split("**Passing**")[1].split("\n\n")[0]
    assert "corrected codes" in passing and passing.count("Pairs book") == 1
    assert "INVALID" not in res["answer"] and "before the industry-code bug" not in res["answer"]
    assert "just short" not in passing                                     # the author's own bar was not met
    assert any("2 results their author marked invalid" in n for n in res["notes"])
    pred = a.h_predictive("Which results are most predictive?", {"companies": [], "themes": [], "projects": []})
    assert "Momentum overlay" not in pred["answer"] and "INVALID" not in pred["answer"]
    assert any("3 results their author marked invalid or rejected" in n for n in pred["notes"])


def test_a_passage_repeated_in_an_assembled_report_is_shown_once(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    db.insert("projects", {"id": 1, "slug": "acme-deep-dive", "name": "Acme deep dive", "relevance": "investment"})
    text = "Acme's widget gross margin recovered to 31% in the third quarter, the first rise since the recall."
    docs = [("part_02_operations.md", text), ("deep_dive_full.md", text + "  "), ("notes.md", "Acme margin guidance is unchanged.")]
    for i, (path, body) in enumerate(docs, start=1):
        db.insert("documents", {"id": i, "source_id": 1, "project_id": 1, "path": path, "title": path, "doc_type": "research_note",
                                "status": "active", "superseded": 0})
        db.insert("chunks", {"id": i, "document_id": i, "seq": 0, "heading": "Operations", "text": body})
        db.execute("INSERT INTO chunk_fts(rowid, title, heading, text) VALUES(?,?,?,?)", (i, path, "Operations", body))
    hits = Searcher(db, s).search("Acme widget gross margin", limit=10)
    texts = [h["text"].strip() for h in hits]
    assert texts.count(text) == 1 and len(hits) == 2
