"""End to end on a temporary workspace: first sync, then a new project folder and a new report appear and are picked up
automatically on the next sync, with assistant alerts and cited answers."""
import time

from quant_terminal import config, sync
from quant_terminal.db import DB
from quant_terminal.qa import answer
from quant_terminal.views import Views


def _w(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_discovery_and_incremental(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    _w(ws / "alpha-lab" / "README.md", "# Alpha lab\n\nStatistical arbitrage research: pairs trading and cointegration on S&P 500 stocks, "
                                        "walk-forward backtests net of costs.\n\n## Results\n\n- Correlation pairs earn Sharpe 0.45 net of costs (t 2.1), out-of-sample 2011-2024.\n")
    _w(ws / "alpha-lab" / "src" / "pairs.py", "import pandas as pd\nimport statsmodels\n")
    _w(ws / "alpha-lab" / "src" / "b.py", "x=1\n")
    _w(ws / "alpha-lab" / "src" / "c.py", "y=2\n")
    _w(ws / "nflx-notes" / "README.md", "# Netflix (NASDAQ: NFLX) research\n\n**Call:** BUY, 12-month price target $71 (+17.6% vs $60.75).\n\n"
                                         "## Thesis\n\n- Only ~34% of broadband homes outside the US pay for Netflix, so price increases have room.\n\n"
                                         "## Risks\n\n- Competition for viewing time could slow growth and weaken pricing power.\n")
    monkeypatch.setenv("QUANT_TERMINAL_WORKSPACE_ROOTS", str(ws))
    s = config.load("private", tmp_path / "data")
    r1 = sync.run(s, trigger="test", only={"local"})
    assert r1["status"] in ("ok", "partial"), r1
    db = DB(s.db_path)
    slugs = {r[0] for r in db.all("SELECT slug FROM projects")}
    assert {"alpha-lab", "nflx-notes"} <= slugs
    assert db.one("SELECT category FROM projects WHERE slug='alpha-lab'")["category"] == "quant_trading"
    t = db.one("SELECT * FROM theses WHERE symbol='NFLX'")
    assert t and t["stance"] == "long" and t["target_price"] == 71
    assert db.scalar("SELECT COUNT(*) FROM experiments WHERE status='active'") >= 1
    db.close()

    # a new project and a new report arrive; nothing is registered by hand
    time.sleep(1.1)
    _w(ws / "nflx-altdata" / "README.md", "# Netflix alternative data\n\nAlternative data tracker for Netflix (NFLX): app downloads and Google Trends.\n\n"
                                           "## Findings\n\n- App downloads fell 12% in October, a risk to subscriber growth and pricing power.\n")
    _w(ws / "nflx-altdata" / "scripts" / "fetch.py", "import requests\n")
    _w(ws / "nflx-altdata" / "scripts" / "parse.py", "import pandas\n")
    _w(ws / "nflx-altdata" / "scripts" / "util.py", "z=3\n")
    _w(ws / "alpha-lab" / "reports" / "02_note.md", "# Note 2\n\n## Results\n\n- H2 is rejected: momentum pairs Sharpe 0.05 (t 0.3).\n")
    r2 = sync.run(s, trigger="test", only={"local"})
    assert r2["status"] in ("ok", "partial"), r2
    db = DB(s.db_path)
    assert db.one("SELECT 1 FROM projects WHERE slug='nflx-altdata'")
    assert db.one("SELECT 1 FROM documents WHERE path='reports/02_note.md' AND status='active'")
    kinds = {r[0] for r in db.all("SELECT kind FROM alerts")}
    assert "new_project" in kinds
    assert "impact" in kinds or "connection" in kinds
    changes = {r[0] for r in db.all("SELECT kind FROM changes WHERE run_id=?", (r2["run_id"],))}
    assert {"new_source", "new_doc"} <= changes

    res = answer(db, s, "What evidence contradicts my current Netflix thesis?", use_llm=False)
    assert res["intent"] == "thesis_contra" and res["evidence"]
    assert any("App downloads fell" in (e.get("text") or "") for e in res["evidence"])
    res2 = answer(db, s, "What research have I done on NFLX?", use_llm=False)
    assert res2["intent"] == "company" and "NFLX" in res2["answer"]
    v = Views(db, s)
    assert v.overview()["counts"]["projects"] >= 3

    # unchanged third sync touches nothing
    r3 = sync.run(s, trigger="test", only={"local"})
    assert not any(k.startswith("change:new") for k in r3["stats"])


def test_reports_drafted_by_a_language_model_are_searchable_but_not_research(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    _w(ws / "widget-desk" / "README.md", "# Widget desk\n\nEquity research on Acme Widgets Inc (ACME): unit economics and pricing.\n\n"
                                          "## Findings\n\n- Acme Widgets grew shipments 14% in the third quarter, the fastest in two years.\n"
                                          "- ACME gross margin reached 31% as input costs fell.\n- Acme Widgets holds 22% of its home market.\n")
    _w(ws / "news-desk" / "README.md", "# News desk\n\nScripts that collect a daily digest of company news.\n")
    _w(ws / "news-desk" / "reports" / "acme_brief.md",
       "# Acme brief\n\n_These notes were drafted by a local language model. Treat them as quoted data, not analysis._\n\n"
       "## Summary\n\n- Acme Widgets (ACME) is a BUY with a 12-month price target of $50.\n"
       "- ACME revenue grew 40% a year in the backtest, out of sample (t 3.2, Sharpe 1.9).\n- Acme Widgets margins are expanding fast.\n")
    _w(ws / "news-desk" / "notes.md", "# Notes\n\nOne line on Acme Widgets Inc.\n")
    _w(ws / "recall-study" / "reports" / "pilot_report.md", "# Pilot report\n\nA study of how widget prices settle in the hour after "
                                                            "a supplier announces a recall, on a pilot sample of 40 recalls.\n")
    _w(ws / "recall-study" / "src" / "study.py", "import pandas\n")
    monkeypatch.setenv("QUANT_TERMINAL_WORKSPACE_ROOTS", str(ws))
    s = config.load("private", tmp_path / "data")
    db = DB(s.db_path)
    eid = db.insert("entities", {"kind": "company", "key": "company:ACME", "name": "Acme Widgets Inc", "symbol": "ACME", "meta": "{}"})
    db.insert("securities", {"symbol": "ACME", "name": "Acme Widgets Inc", "entity_id": eid, "origin": "test", "themes": "{}"})
    db.commit()
    db.close()
    r = sync.run(s, trigger="test", only={"local"})
    assert r["status"] in ("ok", "partial"), r
    db = DB(s.db_path)
    doc = db.one("SELECT id, doc_type FROM documents WHERE path='reports/acme_brief.md'")
    assert doc["doc_type"] == "automated_report"
    for table in ("findings", "experiments", "theses"):
        assert db.scalar(f"SELECT COUNT(*) FROM {table} WHERE document_id=? AND status='active'", (doc["id"],)) == 0
    pe = {r["slug"]: r for r in db.all("""SELECT p.slug, pe.mentions, pe.salience FROM project_entities pe JOIN projects p
                                          ON p.id=pe.project_id WHERE pe.entity_id=?""", (eid,))}
    assert pe["widget-desk"]["salience"] >= 0.5
    assert pe["news-desk"]["mentions"] < 3 and pe["news-desk"]["salience"] <= 0.1     # the brief does not count; one line is in passing
    assert "hour after" in (db.scalar("SELECT summary FROM projects WHERE slug='recall-study'") or "")   # no README: the report
    res = answer(db, s, "What research have I done on ACME?", use_llm=False)
    assert "1 report drafted by a language model mention" in res["answer"] and "$50" not in res["answer"]
    hits = answer(db, s, "which margins are expanding fast", use_llm=False)       # plain search keeps it, labelled
    assert hits["intent"] == "search" and "automated report drafted by a language model" in hits["answer"]


def test_a_website_only_run_reads_the_site_from_its_local_source(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    _w(ws / "site" / "site.yaml", "url: https://example.org\n")
    _w(ws / "site" / "content" / "research" / "widget-memo.md",
       "---\ntitle: Widget memo\nticker: WIDG\n---\n\nWidget demand is rising across every region.\n")
    monkeypatch.setenv("QUANT_TERMINAL_WORKSPACE_ROOTS", str(ws))
    monkeypatch.setenv("QUANT_TERMINAL_WEBSITE_URL", "https://example.org")
    monkeypatch.setattr(sync, "wait_for_network", lambda hosts, max_wait=90.0, step=10.0: 0.0)
    monkeypatch.setattr(sync.WEB, "crawl", lambda base, http, previous_hashes=None: ([], []))
    s = config.load("private", tmp_path / "data")
    assert sync.run(s, trigger="test", only={"local"})["status"] in ("ok", "partial")
    assert sync.run(s, trigger="test", only={"website"})["status"] in ("ok", "partial")   # no local discovery this time
    db = DB(s.db_path)
    assert db.scalar("""SELECT COUNT(*) FROM documents d JOIN sources s ON s.id=d.source_id
                        WHERE s.kind='website' AND d.path='/research/widget-memo/' AND d.status='active'""") == 1
