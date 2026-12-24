"""Questions: companies named by the first word of their name, results their author set aside, repeated passages, and
searches within a project the question names."""
import json

from quant_terminal import config
from quant_terminal.db import DB
from quant_terminal.qa import Answerer
from quant_terminal.search import Searcher


def _settings(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANT_TERMINAL_WORKSPACE_ROOTS", str(tmp_path / "ws"))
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
    assert "Momentum overlay" not in pred["answer"] and "INVALID" not in pred["answer"] and "just short" not in pred["answer"]
    assert any(n.startswith("2 significant results that their author marked invalid") for n in pred["notes"])
    assert any(n.startswith("2 significant results that their own text or verdict says did not work") for n in pred["notes"])


NONE = {"companies": [], "themes": [], "projects": []}


def test_predictive_results_that_did_not_work_are_not_ranked(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    rows = [  # (name, metrics, verdict, oos) - made-up results
        ("Direction rule (up/down)", {"t_stat": -7.3, "hit_rate": 50.4}, "the rule nets -2.4 cents per share per trade (t = -7.3): no edge", 1),
        ("For rule B the mean was -61 bps (t = -4.2): all six sessions lost", {"t_stat": -4.2}, None, 1),
        ("Walk-forward (out of sample) - top decile", {"t_stat": -3.7}, None, 1),
        ("High short interest predicts lower returns (t -3.1)", {"t_stat": -3.1}, None, 1),
        ("Margin signal rank IC", {"ic": 0.05, "t_stat": 3.2}, None, 1),
        ("backtest: 7", {"n_obs": 6, "t_stat": 5.1, "p_value": 3e-7}, None, 0),
        ("Placebo: dates shifted by a year", {"t_stat": 4.1}, None, 1),
        ("Carry rule alpha", {"alpha": -0.02, "t_stat": -2.5}, None, 1),
        ("EXP-0002", {"sharpe": 1.6, "t_stat": 9.8, "n_obs": 410}, "insufficient: no out-of-sample period", 0)]
    for i, (name, m, verdict, oos) in enumerate(rows, start=1):
        db.insert("projects", {"id": i, "slug": f"lab-{i}", "name": f"Lab {i}", "relevance": "investment"})
        db.insert("experiments", {"fingerprint": f"e{i}", "project_id": i, "name": name, "oos": oos, "verdict": verdict,
                                  "metrics": json.dumps(m), "status": "active"})
    pred = Answerer(db, s).h_predictive("Which results are most predictive?", NONE)
    kept = ("top decile", "predicts lower returns", "Margin signal")
    gone = ("Direction rule", "sessions lost", "backtest: 7", "Placebo", "Carry rule", "EXP-0002")
    assert all(k in pred["answer"] for k in kept) and not any(g in pred["answer"] for g in gone)
    notes = " ".join(pred["notes"])
    for n, label in ((3, "did not work"), (1, "trading rule's loss"), (1, "placebo"), (1, "fewer than 10 observations")):
        assert f"{n} significant results that" in notes and label in notes


def test_copies_of_a_result_count_once_and_share_their_authors_labels(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    db.insert("projects", {"id": 1, "slug": "pairs-lab", "name": "Pairs lab", "relevance": "investment"})
    rows = [  # (name, metrics, oos, costs) - made-up results
        ("Summary: plain pairs net +0.4%/yr at a Sharpe of 0.41 while screened pairs lose (gap p = 0.03); the winner is "
         "marginal, t = 1.6", {"sharpe": 0.41, "t_stat": 1.6, "p_value": 0.03}, 1, "mixed"),
        ("Plain pairs beat screened pairs out of sample (Sharpe 0.41; gap p = 0.03)", {"sharpe": 0.41, "p_value": 0.03}, 1, "mixed"),
        ("Run A as first registered (INVALID: stale prices) — Timed book", {"sharpe": 2.71, "t_stat": 13.6, "ann_return": 0.31}, 0, None),
        ("run_a_performance: Timed book", {"sharpe": 2.7109, "t_stat": 13.58, "ann_return": 0.3104, "n_obs": 2500}, 0, None),
        ("Carry book, holdout", {"sharpe": 0.62, "t_stat": 2.9}, 1, "stated")]
    for i, (name, m, oos, costs) in enumerate(rows):
        db.insert("experiments", {"fingerprint": f"e{i}", "project_id": 1, "name": name, "oos": oos, "costs": costs,
                                  "metrics": json.dumps(m), "status": "active"})
    a = Answerer(db, s)
    res = a.h_oos_alpha("Which strategies work out of sample?", NONE)
    passing = res["answer"].split("**Passing**")[1].split("**Borderline")[0]
    near = res["answer"].split("**Borderline / incomplete**")[1]
    assert "Carry book" in passing and "pairs" not in passing        # the p-value is the gap's; the result's own t is 1.6
    assert near.count("pairs") == 2 and "Summary" in near             # once (the name mentions pairs twice), the fuller copy
    pred = a.h_predictive("Which results are most predictive?", NONE)
    assert "Carry book" in pred["answer"] and "Timed book" not in pred["answer"] and "pairs" not in pred["answer"]
    assert any("their author marked invalid" in n for n in pred["notes"])   # the CSV copy of a table marked invalid


def test_a_result_whose_verdict_says_no_edge_did_not_hold_out_of_sample(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    db.insert("projects", {"id": 1, "slug": "rule-lab", "name": "Rule lab", "relevance": "investment"})
    db.insert("projects", {"id": 2, "slug": "control-lab", "name": "Control lab", "relevance": "investment"})
    db.insert("experiments", {"fingerprint": "a", "project_id": 1, "name": "Taker rule, holdout", "oos": 1, "costs": "stated",
                              "verdict": "nets -0.4 cents per trade: no edge", "metrics": json.dumps({"sharpe": 0.4, "t_stat": 2.6}),
                              "status": "active"})
    db.insert("experiments", {"fingerprint": "b", "project_id": 2, "name": "Placebo book, holdout", "oos": 1, "costs": "stated",
                              "metrics": json.dumps({"sharpe": 0.5, "t_stat": 2.8}), "status": "active"})
    res = Answerer(db, s).h_oos_alpha("Which strategies work out of sample?", NONE)
    assert "**Passing**" not in res["answer"] and "Tested out-of-sample and did not hold**: Rule lab" in res["answer"]
    assert any("1 placebo (control) rows" in n for n in res["notes"])


def test_forecast_skill_is_no_return_after_costs(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    db.insert("projects", {"id": 1, "slug": "sales-lab", "name": "Sales lab", "relevance": "investment"})
    rows = [("Revenue forecast, holdout — Ridge", {"ic": 0.28, "t_stat": 6.4}, "forecast_evaluation"),     # made-up results
            ("Widget signal rank IC, holdout", {"ic": 0.03, "t_stat": 2.4}, "historical_backtest")]
    for i, (name, m, kind) in enumerate(rows):
        db.insert("experiments", {"fingerprint": f"e{i}", "project_id": 1, "name": name, "oos": 1, "result_kind": kind,
                                  "metrics": json.dumps(m), "status": "active"})
    a = Answerer(db, s)
    res = a.h_oos_alpha("Which strategies work out of sample?", NONE)
    assert "Widget signal" in res["answer"] and "Revenue forecast" not in res["answer"]
    assert "Revenue forecast" in a.h_predictive("Which results are most predictive?", NONE)["answer"]


def test_an_out_of_sample_pass_is_one_its_write_up_supports(tmp_path, monkeypatch):
    from quant_terminal import sync
    proj = tmp_path / "ws" / "spread-lab"                                                  # a made-up project
    (proj / "reports").mkdir(parents=True)
    (proj / "README.md").write_text("# Spread lab\n\nRelative-value research on widget and gadget spreads.\n", encoding="utf-8")
    (proj / "quant-terminal.yaml").write_text("name: Spread lab\ncategory: quant_trading\n", encoding="utf-8")
    (proj / "reports" / "spreads.md").write_text(
        "# Widget spreads\n\n## Walk-forward results\n\n"
        "| Pair | Sharpe | t |\n|---|---:|---:|\n| widget spread | 0.61 | 3.40 |\n| gadget spread | 0.29 | 2.20 |\n\n"
        "Across 12 tests the Holm-adjusted bar is t = 2.87, and only the widget spread clears it. "
        "All figures are net of costs.\n", encoding="utf-8")
    (proj / "reports" / "timing.md").write_text(        # speaks of costs both ways: each result's own words settle its own
        "# Timing rules\n\n## Results\n\n"
        "Trading only when the widget forecast tops its walk-forward estimate earned +0.5% a month (Sharpe 1.1, t 4.6). "
        "The rule was fixed in advance; still, this is an in-sample result until a later period confirms it. "
        "The gadget version earned +0.2% a month out of sample (Sharpe 0.4, t 2.3).\n\n"
        "Net of costs, the carry book earns 1.2% a year out of sample (Sharpe 0.7, t 2.9).\n\n"
        "Before costs, the basket book earns 0.9% a year out of sample (Sharpe 0.5, t 2.7).\n\n"
        "Out of sample, the widget ranking has an IC of 0.05 (t 2.5).\n", encoding="utf-8")
    s = _settings(tmp_path, monkeypatch)
    assert sync.run(s, trigger="test", only={"local"})["status"] in ("ok", "partial")
    db = DB(s.db_path)
    res = Answerer(db, s).h_oos_alpha("Which strategies work out of sample?", NONE)
    passing = res["answer"].split("**Passing**")[1].split("**Borderline")[0]
    near = res["answer"].split("**Borderline / incomplete**")[1].splitlines()

    def line(words):
        return next(ln for ln in near if words in ln)
    assert "widget spread" in passing and "carry book" in passing and passing.count("\n- ") == 2
    assert "short of its write-up's bar (t 2.87)" in line("gadget spread")
    assert "costs mixed" in line("The gadget version")                        # no word of its own on costs
    assert "costs excluded" in line("Before costs")
    assert "IC only, no return stated" in line("widget ranking")
    assert "Trading only when" not in res["answer"]
    assert any(n.endswith(": 1 result that its own write-up calls in-sample or puts in a table's in-sample, training or "
                          "validation column.") for n in res["notes"])
    timing = db.one("SELECT oos, flags FROM experiments WHERE name LIKE 'Trading only when%'")
    assert timing["oos"] == 0 and {f["flag"]: f["status"] for f in json.loads(timing["flags"])}["in_sample_only"] == "detected"
    row = db.one("SELECT reproducibility, flags FROM experiments WHERE name LIKE '%gadget spread%'")
    assert json.loads(row["reproducibility"])["bar"] == 2.87 and "below_author_bar" in row["flags"]


def test_a_tables_test_column_is_out_of_sample_and_its_validation_column_is_not(tmp_path, monkeypatch):
    from quant_terminal import sync
    proj = tmp_path / "ws" / "rank-lab"                                                    # a made-up project
    (proj / "reports").mkdir(parents=True)
    (proj / "README.md").write_text("# Rank lab\n\nCross-sectional ranking research on widget makers.\n", encoding="utf-8")
    (proj / "quant-terminal.yaml").write_text("name: Rank lab\ncategory: quant_trading\n", encoding="utf-8")
    (proj / "reports" / "rankers.md").write_text(
        "# Widget rankers\n\n## Out-of-sample results\n\nAll figures are net of costs.\n\n"
        "| Ranker | Validation Sharpe | Test Sharpe | t test |\n|---|---:|---:|---:|\n"
        "| widget ranker | 1.35 | 0.58 | 2.65 |\n| gadget ranker | 0.92 | -0.11 | -0.48 |\n", encoding="utf-8")
    s = _settings(tmp_path, monkeypatch)
    assert sync.run(s, trigger="test", only={"local"})["status"] in ("ok", "partial")
    db = DB(s.db_path)
    rows = {r["name"].split(" — ")[-1]: r for r in db.all("SELECT name, oos, metrics, flags FROM experiments")}
    assert json.loads(rows["widget ranker (Test)"]["metrics"]) == {"sharpe": 0.58, "t_stat": 2.65}
    assert rows["widget ranker (Test)"]["oos"] == 1 and rows["widget ranker (Validation)"]["oos"] == 0
    assert "in_sample_only" in rows["widget ranker (Validation)"]["flags"]          # whatever its heading says
    res = Answerer(db, s).h_oos_alpha("Which strategies work out of sample?", NONE)
    passing = res["answer"].split("**Passing**")[1].split("**Tested")[0]
    assert "widget ranker (Test)" in passing and "Validation" not in res["answer"]
    assert "did not hold**: Rank lab" in res["answer"]                              # the gadget ranker's test Sharpe is negative
    assert any(n.endswith(": 2 results that their own write-up calls in-sample or put in a table's in-sample, training or "
                          "validation column.") for n in res["notes"])


def test_post_hoc_results_and_failed_corrections_are_marked_and_do_not_pass(tmp_path, monkeypatch):
    from quant_terminal import sync
    proj = tmp_path / "ws" / "flow-lab"                                                    # a made-up project
    (proj / "reports").mkdir(parents=True)
    (proj / "README.md").write_text("# Flow lab\n\nGadget order-flow research.\n", encoding="utf-8")
    (proj / "quant-terminal.yaml").write_text("name: Flow lab\ncategory: quant_trading\n", encoding="utf-8")
    (proj / "reports" / "note.md").write_text(
        "# Gadget order-flow note\n\nAll figures are net of costs.\n\n## Out-of-sample results\n\n"
        "| Book | Return/yr | t | Factor α/yr | α t | Other: α/yr | Other: α t |\n|---|---:|---:|---:|---:|---:|---:|\n"
        "| Widget buys, 1m | 3.1% | +0.80 | 4.4% | +3.20 | -0.2% | -0.15 |\n"
        "| Paired buys, 6m | 0.9% | +0.35 | 15.2% | +2.71 | -0.4% | -0.22 |\n"
        "| Post hoc: gadget window | 2.6% | +2.28 | 2.4% | +2.39 | -1.0% | -0.44 |\n\n"
        "## Book results\n\n"
        "- **Paired buys:** 15.2% alpha, t +2.71. That does not hold for gadgets, and its Bonferroni p-value is 0.84.\n\n"
        "## Without the two largest names (exploratory)\n\n"                  # the first row repeats a registered one
        "| Book | Alpha/yr | t |\n|---|---:|---:|\n| Widget buys, 1m | 4.4% | +3.20 |\n"
        "| Widget buys without the two | 1.2% | +0.90 |\n",
        encoding="utf-8")
    s = _settings(tmp_path, monkeypatch)
    assert sync.run(s, trigger="test", only={"local"})["status"] in ("ok", "partial")
    db = DB(s.db_path)
    res = Answerer(db, s).h_oos_alpha("Which strategies work out of sample?", NONE)
    passing = res["answer"].split("**Passing**")[1].split("**Borderline")[0]
    near = res["answer"].split("**Borderline / incomplete**")[1].splitlines()

    def line(words):
        return next(ln for ln in near if words in ln)
    assert "Widget buys, 1m (Factor)" in passing and passing.count("\n- ") == 1
    assert "flags: fails its write-up's Bonferroni correction (p 0.84)" in line("Paired buys, 6m (Factor)")
    assert "flags: post hoc by its write-up" in line("Post hoc: gadget window (Factor)")
    assert "flags: post hoc by its write-up" in line("Post hoc: gadget window [")           # the row's own return
    row = db.one("SELECT flags FROM experiments WHERE name LIKE '%Paired buys, 6m (Factor)'")
    failed = next(f for f in json.loads(row["flags"]) if f["flag"] == "fails_correction")
    assert failed["p"] == 0.84 and failed["detail"].startswith("Its write-up's Bonferroni correction gives p 0.84 (line ")
    # the exploratory part's copy of the passing result is a reference to it; its own result is post hoc
    def post_hoc(row):
        name = f"Without the two largest names (exploratory) — {row}"
        flags = json.loads(db.one("SELECT flags FROM experiments WHERE name=?", (name,))["flags"])
        return [f.get("where") for f in flags if f["flag"] == "post_hoc"]
    assert post_hoc("Widget buys, 1m") == [] and post_hoc("Widget buys without the two") == ["section"]


def test_a_result_whose_report_states_costs_is_not_flagged_for_its_bare_table(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    db.insert("projects", {"id": 1, "slug": "pairs-lab", "name": "Pairs lab", "relevance": "investment"})
    flag = json.dumps([{"flag": "costs_not_stated", "status": "possible"}])
    for i, (name, costs, flags) in enumerate((("Gadget pairs, holdout, net of costs", "stated", "[]"),
                                              ("Table 3 — Gadget pairs", None, flag))):          # the same made-up result
        db.insert("experiments", {"fingerprint": f"e{i}", "project_id": 1, "name": name, "oos": 1, "costs": costs, "flags": flags,
                                  "metrics": json.dumps({"sharpe": 0.47, "t_stat": 1.8}), "status": "active"})
    res = Answerer(db, s).h_oos_alpha("Which strategies work out of sample?", NONE)
    assert "costs stated" in res["answer"] and "costs_not_stated" not in res["answer"]


def _company(db, sym="ACME", name="Acme Widgets Inc"):
    eid = db.insert("entities", {"kind": "company", "key": f"company:{sym}", "name": name, "symbol": sym, "meta": "{}"})
    db.insert("securities", {"symbol": sym, "name": name, "entity_id": eid})
    return eid


def _doc(db, i, path, superseded=0, doc_type="memo", pid=1):
    db.insert("documents", {"id": i, "source_id": 1, "project_id": pid, "path": path, "title": path, "doc_type": doc_type,
                            "status": "active", "superseded": superseded, "date": f"2026-11-{10 + i:02d}"})


def _finding(db, i, doc, text, polarity, pid=1):
    db.insert("findings", {"fingerprint": f"f{i}", "project_id": pid, "document_id": doc, "text": text, "claim_type": "observed_fact",
                           "polarity": polarity, "entities": '["ACME"]', "importance": 0.8, "status": "active"})


def test_contradicting_evidence_comes_from_current_documents_and_open_alerts(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    _company(db)
    db.insert("projects", {"id": 1, "slug": "acme-notes", "name": "Acme notes", "relevance": "investment"})
    for i, path, sup in ((1, "acme_memo_v2.md", 0), (2, "acme_memo_v1.md", 0), (3, "archive/acme_memo_v0.md", 1), (4, "channel_check.md", 0)):
        _doc(db, i, path, sup)
    db.insert("theses", {"fingerprint": "t1", "symbol": "ACME", "project_id": 1, "document_id": 1, "stance": "long", "rating": "BUY",
                         "target_price": 50.0, "status": "active", "thesis_date": "2026-11-11"})
    db.insert("theses", {"fingerprint": "t2", "symbol": "ACME", "project_id": 1, "document_id": 2, "stance": "long", "rating": "BUY",
                         "target_price": 40.0, "status": "superseded", "thesis_date": "2026-10-01"})
    _finding(db, 1, 4, "Channel checks show widget orders fell 20% in November.", -0.6)
    _finding(db, 2, 2, "At $40 the stock prices in a recession and weak demand.", -0.6)
    _finding(db, 3, 3, "Margins fell sharply in the archived draft.", -0.6)
    for i, (title, status) in enumerate((("ACME call changed: BUY $50", "new"), ("ACME model vs the old $40 call", "resolved"),
                                         ("ACME call changed: BUY $50", "seen")), start=1):
        db.insert("alerts", {"dedupe_key": f"k{i}", "kind": "thesis_changed", "title": title, "subjects": '{"symbols": ["ACME"]}',
                             "status": status})
    res = Answerer(db, s).h_thesis_contra("What evidence contradicts my ACME thesis?", {**NONE, "companies": ["ACME"]})
    assert "widget orders fell" in res["answer"]
    assert "recession" not in res["answer"] and "archived draft" not in res["answer"]
    assert res["answer"].count("ACME call changed") == 1 and "old $40 call" not in res["answer"]
    assert any("1 document(s) whose call on ACME was replaced" in n for n in res["notes"])


def test_a_company_dossier_states_each_call_once_and_names_automated_reports(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    eid = _company(db)
    db.insert("projects", {"id": 1, "slug": "acme-notes", "name": "Acme notes", "relevance": "investment"})
    db.insert("projects", {"id": 2, "slug": "news-bot", "name": "News bot", "relevance": "investment"})
    for i in (1, 2, 3, 4):
        _doc(db, i, f"acme_{i}.md")
    _doc(db, 5, "reports/acme_digest.md", doc_type="automated_report", pid=2)
    for i, (doc, target, status) in enumerate(((1, 50.0, "active"), (2, 50.0, "active"), (3, 50.0, "active"), (4, 40.0, "superseded"))):
        db.insert("theses", {"fingerprint": f"t{i}", "symbol": "ACME", "project_id": 1, "document_id": doc, "stance": "long",
                             "rating": "BUY", "target_price": target, "status": status, "thesis_date": f"2026-11-{10 + i}"})
    db.insert("chunks", {"id": 1, "document_id": 5, "seq": 0, "text": "Acme Widgets is a strong buy."})
    db.insert("mentions", {"entity_id": eid, "chunk_id": 1, "document_id": 5, "count": 1})
    _finding(db, 1, 5, "Acme Widgets is a strong buy with a $90 target.", 0.8, pid=2)
    res = Answerer(db, s).h_company("What research have I done on ACME?", {**NONE, "companies": ["ACME"]})
    a = res["answer"]
    assert a.count("BUY target $50") == 1 and "stated in 3 documents" in a
    assert "Earlier call, replaced: BUY target $40" in a
    assert "1 report drafted by a language model mention" in a and "acme_digest" in a
    assert "$90 target" not in a                            # nothing from the automated report is used as a finding


def test_which_projects_use_a_kind_of_data(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    ids = {k: db.insert("entities", {"kind": "data_source", "key": f"data:{k}", "name": k}) for k in ("optionmetrics", "cboe")}
    for pid, slug, cat in ((1, "vol-lab", "derivatives"), (2, "skew-notes", "derivatives"), (3, "pairs-lab", "quant_trading")):
        db.insert("projects", {"id": pid, "slug": slug, "name": slug.replace("-", " ").title(), "category": cat, "relevance": "investment"})
    db.insert("project_entities", {"project_id": 1, "entity_id": ids["optionmetrics"], "mentions": 6, "documents": 2, "salience": 1.0})
    db.insert("project_entities", {"project_id": 1, "entity_id": ids["cboe"], "mentions": 2, "documents": 1, "salience": 0.3})
    db.insert("project_entities", {"project_id": 3, "entity_id": ids["cboe"], "mentions": 1, "documents": 1, "salience": 0.1})
    res = Answerer(db, s).answer("Which projects use options data?", use_llm=False)
    assert res["intent"] == "projects_on" and "**Vol Lab**" in res["answer"] and "8 mentions" in res["answer"]
    assert "Pairs Lab" not in res["answer"]                 # named once: a passing mention
    assert "not found by source name" in res["answer"] and "Skew Notes" in res["answer"]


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


def _passage(db, cid, doc, text):
    db.insert("chunks", {"id": cid, "document_id": doc, "seq": cid, "heading": "Results", "text": text})
    db.execute("INSERT INTO chunk_fts(rowid, title, heading, text) VALUES(?,?,?,?)", (cid, f"doc {doc}", "Results", text))


def _projects_to_search(db):
    """gadget-lab has one long note that names gadget margins once; news-bot has 240 short passages about little else."""
    for pid, slug, status in ((1, "gadget-lab", None), (2, "news-bot", None), (3, "ev", None), (4, "orbit-desk", None),
                              (5, "gadget-lab-v2", None), (6, "old-gadgets", "removed")):
        db.insert("projects", {"id": pid, "slug": slug, "name": slug.replace("-", " ").capitalize(), "relevance": "investment",
                               "status": status})
    _doc(db, 1, "gadget_lab/findings.md", doc_type="research_note", pid=1)
    _doc(db, 2, "reports/gadget_digest.md", doc_type="automated_report", pid=2)
    _doc(db, 3, "ev/notes.md", doc_type="research_note", pid=3)
    _doc(db, 4, "orbit_desk/notes.md", doc_type="research_note", pid=4)
    _passage(db, 1, 1, "The walk-forward test found that the gadget margin signal ranks next-quarter returns, though the "
                       "spread is small once trading costs are counted and the sample is short.")
    for i in range(240):
        _passage(db, 100 + i, 2, f"Gadget margin, gadget margin: digest item {i}.")
    for i in range(300):
        _passage(db, 1000 + i, 3, f"Unrelated filler passage {i} about weather and freight.")
    _passage(db, 2000, 4, "Quarterly widget pricing notes.")


def test_a_search_within_a_project_is_not_crowded_out_by_other_projects(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    _projects_to_search(db)
    sr = Searcher(db, s)
    assert {h["project"] for h in sr.search("gadget margin", limit=10)} == {"news-bot"}
    assert [h["chunk_id"] for h in sr.search("gadget margin", limit=10, project_ids={1})] == [1]


def test_a_question_that_names_a_project_is_answered_from_its_documents(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    db = DB(s.db_path)
    _projects_to_search(db)
    a = Answerer(db, s)
    res = a.answer("What did gadget-lab find about the gadget margin?", use_llm=False)
    assert res["intent"] == "search" and "Most relevant passages in Gadget lab for" in res["answer"]
    assert "walk-forward test" in res["answer"] and "digest item" not in res["answer"] and not res["notes"]
    res = a.answer("What did orbit-desk find about freight?", use_llm=False)        # nothing in that project matches
    assert res["notes"] == ["Nothing in Orbit desk matches the question, so these passages come from all projects."]
    assert "Most relevant passages for" in res["answer"] and "Unrelated filler" in res["answer"]
    assert a.detect("What did the gadget lab find?")["projects"] == [1]
    assert a.detect("What did gadget-lab-v2 find?")["projects"] == [5]            # not also gadget-lab
    assert a.detect("Compare gadget-lab-v2 with gadget-lab")["projects"] == [5, 1]
    assert a.detect("Which EV notes mention gadgets?")["projects"] == []          # two letters: an abbreviation
    assert a.detect("What did old-gadgets find?")["projects"] == []               # a removed project
