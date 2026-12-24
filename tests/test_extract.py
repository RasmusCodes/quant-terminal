from quant_terminal.extract import common as C
from quant_terminal.extract import experiments as X
from quant_terminal.extract import findings as F
from quant_terminal.extract import signals_sniffer as S
from quant_terminal.extract import theses as T
from quant_terminal.textproc import chunk_text, parse_markdown


def test_text_metrics():
    m = C.text_metrics("Capped quality book: alpha +4.3% a year (t 2.4), Sharpe 0.50 net of costs")
    assert m["alpha"] == 4.3 and m["t_stat"] == 2.4 and m["sharpe"] == 0.5
    assert C.text_metrics("H18 p 0.063, narrowly rejected")["p_value"] == 0.063
    assert "t_stat" not in C.text_metrics("at 3 pm the market opened")


def test_metric_names():
    assert C.metric_name("Sharpe ratio") == "sharpe"
    assert C.metric_name("t-stat") == "t_stat"
    assert C.metric_name("max_dd") == "max_drawdown"
    assert C.metric_name("ticker") is None
    # bare one-letter names: a sample length or a time index in files, a statistic only as a lower-case table header
    assert C.metric_name("T") == "n_obs" and C.metric_name("t") is None and C.metric_name("t", table=True) == "t_stat"
    assert C.metric_name("p") is None and C.metric_name("p", table=True) == "p_value"


def test_implausible_metrics_rejected():
    exps, _ = X.from_results_file("results/summary.json", "json", '{"name": "x", "t": 3916, "T": 240, "sharpe": 0.4, "t_stat": 2.2}')
    assert exps[0].metrics == {"sharpe": 0.4, "t_stat": 2.2, "n_obs": 240.0}
    exps2, _ = X.from_results_file("results/summary.json", "json", '{"name": "x", "t_stat": 188, "sharpe": 0.4, "alpha": 0.05}')
    assert "t_stat" not in exps2[0].metrics


def test_source_tag_statements_are_observed():
    ct, rule, _ = F.classify_statement("NVIDIA also bought 7.79m new COHR shares at $256.80 for $2.0bn [D-COHR-2026-02].")
    assert ct == "observed_fact" and rule.startswith("source-tag")
    assert F.classify_statement("Our base case estimate is $120 [F: 10-K Note 30].")[0] == "model_estimate"


def test_claim_types():
    assert F.classify_statement("The replay produced 0 false fills on 172k orders, verified against real Bitstamp data.")[0] == "verified_result"
    assert F.classify_statement("The 10-K reported revenue of $1.2bn in 2025.")[0] == "observed_fact"
    assert F.classify_statement("Our DCF implies a fair value of $71 per share.")[0] == "model_estimate"
    assert F.classify_statement("Management is underappreciated by the market.")[0] == "research_claim"


def test_findings_from_doc():
    text = "# Report\n\n## Executive summary\n\n- Earnings days carry 28% of the variance (95% CI 15-39%).\n- Neither half produced an edge after costs.\n\n## Method\n\nWe used daily data.\n"
    chunks = chunk_text(text)
    out = F.extract(chunks, "report")
    texts = [f.text for f in out]
    assert any("28% of the variance" in t for t in texts)
    assert all(f.line for f in out)


def test_thesis_extraction():
    text = ("# NFLX equity research\n\n**Call:** BUY, 12-month price target $71 (+17.6% vs $60.75 at the 16-Nov-2026 close). "
            "Bear $43 / base $73 / bull $97, each the DCF value of its case.\n\n## Thesis\n\n- Only ~34% of broadband homes outside the US pay for Netflix.\n\n"
            "## Risks\n\n- Competition for viewing time could slow growth.\n")
    th = T.extract(text, chunk_text(text), "NFLX equity research", "NFLX", None)
    assert th.stance == "long" and th.target == 71 and th.spot == 60.75
    assert th.scenarios == {"bear": 43, "base": 73, "bull": 97}
    assert th.risks and th.arguments
    short = ("FTAI memo. Short at $167.03, moderate conviction.\n\n**The call.** We are short FTAI. On our cash-flow DCF the base case "
             "is worth **$120 a share (-28%)**. Weighting the bear, base and bull cases 30/50/20 gives **$138 (-17%)**.")
    th2 = T.extract(short, chunk_text(short), "FTAI memo", "FTAI", None)
    assert th2.stance == "short" and th2.target == 138 and th2.spot == 167.03 and th2.scenarios.get("base") == 120
    assert T.find_stance("Built to be re-run monthly. Nothing here is a buy/sell call.") is None
    assert T.find_stance("**Recommendation: WATCHLIST. No position at $74.96.**")[1] == "neutral"
    assert T.find_stance("We hold a short call option on SPX as a hedge.") is None
    assert T.eligible("README.md", "readme") and not T.eligible("docs/README.md", "readme")
    assert not T.eligible("notes/work/engines/lseg_2026_09_15_CELH_OQ_Morgan_Stanley.txt", "doc")
    assert T.eligible("reports/memo/FTAI_Investment_Memo_2026-10-04.md", "memo")


def test_thesis_capital_call_phrasings():
    # (made-up companies and numbers; only the phrasings matter)
    # a value followed by the call in brackets, with an explicit $0.00 bear case kept
    v7 = ("# ACME model (v7)\n\n**Workbook:** `ACME_model_v7.xlsx` (21 tabs), "
          "as of 2026-12-05. Price $25.30 (11/27 close).\n\n**Result:** probability-weighted value $18.40 per share (-27%, SELL) at "
          "30/50/20: Bear $0.00, Base $13.75, Bull $57.10. v6 was $26.05 (HOLD).\n")
    th = T.extract(v7, chunk_text(v7), "ACME model (v7)", "ACME", None)
    assert th.rating == "SELL" and th.stance == "short" and th.target == 18.40 and th.spot == 25.30
    assert th.scenarios == {"bear": 0.0, "base": 13.75, "bull": 57.10}
    # "vs $26.05 in v6" compares with the previous version of the call; it is not the share price
    readme = ("# acme-thesis\n\n**v7 (2026-12-05).** Revenue now follows the end market. Weighted value $18.40 (SELL; Bear $0.00 / "
              "Base $13.75 / Bull\n$57.10) vs $26.05 in v6.\n")
    th = T.extract(readme, chunk_text(readme), "acme-thesis", "ACME", None)
    assert th.stance == "short" and th.target == 18.40 and th.spot is None
    # a bare call in capitals opening a line
    widg = ("# Widget Brands (WIDG) - investment thesis\n\n**LONG. Price target $52.20 against $41.50, +25.8%.** "
            "Probability-weighted DCF, FY2030\nhorizon.\n")
    th = T.extract(widg, chunk_text(widg), "WIDG thesis", "WIDG", None)
    assert th.stance == "long" and th.target == 52.20 and th.spot == 41.50
    # the same call on a one-page PDF, letter-spaced, with the value on the next line
    pdf = ("[page 1]\nWidget Brands, Inc.\nNASDAQ: WIDG · Consumer staples · 28 November 2026\nL O N G\n$52.20 target · +25.8%\n"
           "SHARE PRICE\n$41.50\nMARKET CAP\n$3.1bn\nT H E S I S\n")
    th = T.extract(pdf, chunk_text(pdf), "WIDG Long", "WIDG", None)
    assert th.stance == "long" and th.target == 52.20 and th.spot == 41.50
    # table cells joined without a separator, as they come out of a Word file
    docx = ("Acme Corp (NASDAQ: ACME)\nStock pitch. Price $25.30 is the 11/27/26 close ($26.10 on 11/30).\n"
            "RecommendationHOLD\n12-month value (probability-weighted DCF)$26.05\nPrice, 11/27/26$25.30\n")
    th = T.extract(docx, chunk_text(docx), "ACME pitch", "ACME", None)
    assert th.rating == "HOLD" and th.stance == "neutral" and th.target == 26.05 and th.spot == 25.30
    # a title line naming the ticker
    brief = ("# Gadget Inc (GADG): BUY, price target $112.40 (+27%)\n\n**Investment committee | Brief | 1 December 2026**  \n"
             "Price $88.30 at the 1-Dec close. Full case: investment memorandum, version 4 (valued at the 27-Nov close, $88.10).\n")
    th = T.extract(brief, chunk_text(brief), "GADG brief", "GADG", None)
    assert th.stance == "long" and th.target == 112.40 and th.spot == 88.30
    assert T.extract(brief, chunk_text(brief), "GADG brief", "UBER", None) is None     # a line about another company
    assert T.find_stance("| Widget Brands (WIDG) | BUY | $190 target |\n") is None     # table rows are not title lines
    # capitals that are not a call
    assert T.find_stance("Acme Corp (NASDAQ: ACME): SELL-side coverage is thin; $25.30.") is None
    assert T.find_stance("LONG-TERM investors own most of the float. Price $25.30.") is None
    assert T.find_stance("Pairs book\nLONG: AAPL at $190\nSHORT: MSFT at $400\n") is None
    assert T.find_stance("Covered calls\nCall SELL 1x 4500 strike at $12.40 premium\n") is None
    assert T.find_stance("Consensus rating BUY from 12 of 15 analysts; Street target $55.") is None


def test_structured_thesis():
    call = {"rating": "short", "price": 167.03, "target": 120, "target_label": "Base-case value (DCF)", "weighted": 138,
            "scenarios": [{"label": "Bear", "value": 42, "prob": 30}, {"label": "Base", "value": 120, "prob": 50}, {"label": "Bull", "value": 328, "prob": 20}],
            "horizon": "12 months", "conviction": "Moderate"}
    th = T.from_structured(call, "FTAI", [], "FTAI memo")
    assert th.stance == "short" and th.target == 138 and th.spot == 167.03 and th.scenarios == {"bear": 42, "base": 120, "bull": 328}
    assert round(th.upside, 3) == round(138 / 167.03 - 1, 3) and th.extra["probabilities"]["bear"] == 30
    pair = T.from_structured({"rating": "pair", "rating_label": "Long notes + puts"}, "CRWV", [], "")
    assert pair.stance == "relative_value" and pair.rating == "LONG NOTES + PUTS"


def test_no_thesis_without_call():
    text = "Verdict: Partly supported. Earnings days carry 28% of the variance."
    assert T.extract(text, chunk_text(text), "study", "NFLX", None) is None


def test_markdown_tables_and_hypotheses():
    md = "## Results\n\n| Book | Sharpe | Alpha (%) | t |\n|---|---|---|---|\n| Quality | 0.80 | 4.1 | 3.4 |\n| Value | 0.10 | 0.5 | 0.6 |\n"
    exps = X.from_markdown_tables(md, "r.md")
    assert len(exps) == 2 and exps[0].metrics["sharpe"] == 0.8 and exps[0].metrics["t_stat"] == 3.4
    text = "H14 is supported: capped quality alpha +4.3% a year (t 2.4)."
    hx = X.from_text(chunk_text(text), "r.md")
    assert hx and hx[0].hypothesis == "H14" and hx[0].verdict == "supported"


def test_results_in_a_section_its_author_marks_invalid_are_invalid():
    md = ("# Note 3: widget timing\n\n## 4. Evidence\n\n### 4.2 The first test (invalid, reported for completeness)\n\n"
          "- **The result as first registered.** The timed book ran at a Sharpe of 2.10 against 2.60 for the static book "
          "(difference -0.50, p < 0.001).\n\n"
          "### 4.3 Triggers and invalidation conditions\n\n"
          "- The timed book earns 0.4% a month at a Sharpe of 0.55 (t 2.3) in the corrected test.\n")
    exps = {e.metrics.get("sharpe"): e for e in X.from_text(chunk_text(md), "note3.md")}
    assert exps[2.1].verdict == "invalid: 4.2 The first test (invalid, reported for completeness)"
    assert exps[0.55].verdict is None                          # 'invalidation' is another word; only the innermost heading counts
    tables = ("### Run A (INVALID: stale prices)\n\n| Book | Sharpe | t |\n|---|---|---|\n| Timed | 2.10 | 9.1 |\n\n"
              "### Run B\n\n| Book | Sharpe | t |\n|---|---|---|\n| Timed | 0.55 | 2.3 |\n")
    a, b = X.from_markdown_tables(tables, "tables.md")
    assert a.verdict == "invalid: Run A (INVALID: stale prices)" and b.verdict is None


def test_table_headers_that_name_statistics():
    assert C.metric_name("Net t", table=True) == "t_stat" and C.metric_name("alpha_t", table=True) == "t_stat"
    assert C.metric_name("Price at t", table=True) is None and C.metric_name("Cost r/t", table=True) is None
    assert C.metric_name("alpha_p", table=True) == "p_value" and C.metric_name("Holm p", table=True) == "p_value"
    # a probability and a model check are no test of the result: a small 'Kupiec p' means the model failed
    assert C.metric_name("Break-even p", table=True) is None and C.metric_name("Kupiec p", table=True) is None
    assert C.metric_name("Alpha/yr", table=True) == "alpha" and C.metric_name("Trades/yr", table=True) is None
    assert C.metric_name("Net Sharpe", table=True) == "sharpe" and C.metric_name("Gross Sharpe", table=True) is None
    assert C.metric_name("Net ret/yr", table=True) == "ann_return" and C.metric_name("median_turnover", table=True) is None
    assert C.metric_name("R²", table=True) == "r2"
    assert "ic" not in C.text_metrics("the BOOK-IC1 book") and "r2" not in C.text_metrics("R2000 members")
    assert C.text_metrics("rank IC 0.04")["ic"] == 0.04


def test_one_column_result_tables():
    md = ("### Screen results\n\n| | Result |\n|---|---|\n"
          "| Rank IC, full model | 0.21 (t 6.3) |\n"
          "| Top minus bottom fifth, per year | 4.5 pp (t 3.1) |\n"
          "| Long leg alone | 3 data feeds |\n")
    a, b = X.from_markdown_tables(md, "screen.md")              # the last row states no statistic
    assert a.name == "Screen results — Rank IC, full model" and a.metrics == {"ic": 0.21, "t_stat": 6.3}
    assert b.metrics == {"estimate": 4.5, "t_stat": 3.1}          # a difference, whatever it measures


def test_table_cells_state_verdicts_and_first_runs_are_not_results():
    md = ("## Hypotheses\n\n| Hypothesis | First run | Corrected run | Verdict |\n|---|---|---|---|\n"
          "| H1 Widget carry earns a premium | +0.9% (t 2.6) | +0.4% (t 1.1) | Rejected |\n"
          "| H2 Gadget momentum | 0.12 (t 1.0) | **Supported:** 0.35 (t 2.9) | |\n")
    a, b = X.from_markdown_tables(md, "hyp.md")
    assert a.hypothesis == "H1" and a.verdict == "rejected" and a.metrics == {"estimate": 0.4, "t_stat": 1.1}
    assert b.verdict == "supported" and b.metrics["t_stat"] == 2.9


def test_statements_in_cells_that_are_no_statistics():
    assert X._cell_stats("+2.1% (t 2.5, p = 0.01)", "Value") == {"t_stat": 2.5, "p_value": 0.01}
    assert X._cell_stats("p = 1 - PSR(0)", "Value") == {}                       # a formula
    assert X._cell_stats("including t = 0", "Value") == {}                      # a point in time
    assert X._cell_stats("traded only when the p-value < 0.05", "Value") == {}  # a rule
    assert X._cell_stats("forecast at (t+1)", "Value") == {}


def test_table_rows_take_the_alpha_t_the_net_column_and_their_own_p():
    md = ("### Books\n\n| Book | Window | Mean per year | t (NW) | Alpha per year | t (alpha) | Trades/yr |\n"
          "|---|---|---|---|---|---|---|\n| ACME | full | 5.1 | 2.7 | 3.2 | 1.8 | 140 |\n| ACME | recent | 1.2 | 0.6 | 0.8 | 0.4 | 150 |\n")
    a, b = X.from_markdown_tables(md, "books.md")
    assert (a.name, b.name) == ("Books — ACME (full)", "Books — ACME (recent)")
    assert a.metrics == {"alpha": 3.2, "t_stat": 1.8}             # the alpha's t, not the mean's; trades a year are no sample
    md = ("| Strategy | Gross Sharpe | Net Sharpe | Net ret/yr | Net t | Sharpe vs baseline | p |\n|---|---|---|---|---|---|---|\n"
          "| Widget carry | 0.95 | 0.62 | 3.3 | 2.4 | -0.21 | 0.03 |\n")
    assert X.from_markdown_tables(md, "s.md")[0].metrics == {"sharpe": 0.62, "ann_return": 3.3, "t_stat": 2.4}
    md = "| spec | sharpe gross | sharpe net |\n|---|---|---|\n| GADG | 0.81 | -0.35 |\n"
    assert X.from_markdown_tables(md, "k.md")[0].metrics == {"sharpe": -0.35}
    md = "| model | n | MAPE_% | IC_beat | IC_beat_t |\n|---|---|---|---|---|\n| ridge | 410 | 4.4 | 0.07 | 2.9 |\n"
    assert X.from_markdown_tables(md, "e.md")[0].metrics == {"n_obs": 410.0, "mape": 4.4, "ic": 0.07, "t_stat": 2.9}
    md = "| book | aum_usd | net_sharpe |\n|---|---|---|\n| WIDG | 100000000.0 | 0.41 |\n| WIDG | 2000000000.0 | 0.18 |\n"
    assert [e.name for e in X.from_markdown_tables(md, "cap.md")] == ["Table — WIDG (aum_usd 100,000,000)",
                                                                       "Table — WIDG (aum_usd 2,000,000,000)"]


def test_a_column_that_names_a_statistic_and_a_variant():
    assert X._variant_col("IC core") == ("ic", "core") and X._variant_col("t +gadget") == ("t_stat", "+gadget")
    assert X._variant_col("Long-short Sharpe core") == ("sharpe", "core") and X._variant_col("Live Sharpe") == ("sharpe", "Live")
    assert X._variant_col("Net Sharpe, high fees (t)") == ("sharpe", "high fees")
    assert X._variant_col("Other: α t") == ("t_stat", "Other") and X._variant_col("MAE holdout (pp)") == ("mae", "holdout")
    assert X._variant_col("Net t (NW)") is None and X._variant_col("IC_widget") is None      # a data frame's column name
    # before costs, a comparison, a dispersion, the bound of an interval and a rate name no variant
    for header in ("Gross Sharpe, day 2", "DM t vs widget model", "PnL − baseline (paired) $", "PnL s.d. over runs",
                   "Sharpe lo", "Sharpe p95", "PnL per trade", "Alpha 2020 on t"):
        assert X._variant_col(header) is None, header


def test_each_variant_of_a_row_is_a_result_of_its_own():
    md = ("### Do gadget features add anything?\n\n"
          "| Model | IC core | IC +gadget | t core | t +gadget | Long-short Sharpe core | Long-short Sharpe +gadget |\n"
          "|---|---:|---:|---:|---:|---:|---:|\n"
          "| widget ranker | 0.041 | 0.044 | +2.65 | +2.81 | -0.07 | 0.13 |\n"
          "| empty book | n/a | n/a | n/a | n/a | -0.31 | n/a |\n")
    got = {e.name: e.metrics for e in X.from_markdown_tables(md, "ml.md")}
    assert got == {"Do gadget features add anything? — widget ranker (core)": {"ic": 0.041, "t_stat": 2.65, "sharpe": -0.07},
                   "Do gadget features add anything? — widget ranker (+gadget)": {"ic": 0.044, "t_stat": 2.81, "sharpe": 0.13},
                   "Do gadget features add anything? — empty book (core)": {"sharpe": -0.31}}
    # a t right after a variant's alpha is that alpha's; the row keeps its own return and the t of its own column
    md = ("| Portfolio | Return/yr | t | Factor α/yr | α t | Other: α/yr | Other: α t |\n|---|---|---|---|---|---|---|\n"
          "| widget buys | 2.3% | +1.15 | 3.7% | +1.75 | -0.6% | -0.35 |\n")
    got = {e.name: e.metrics for e in X.from_markdown_tables(md, "buys.md")}
    assert got == {"Table — widget buys": {"ann_return": 2.3, "t_stat": 1.15},
                   "Table — widget buys (Factor)": {"alpha": 3.7, "t_stat": 1.75},
                   "Table — widget buys (Other)": {"alpha": -0.6, "t_stat": -0.35}}
    # a t in the brackets of a '(t)' column is its variant's; a changed figure ('published → corrected') is no value
    md = ("| Book | Net per year, low fees | Net Sharpe, low fees (t) | Net Sharpe, high fees |\n|---|---|---|---|\n"
          "| WIDG | +1.7% | 0.33 (2.45) | 0.14 |\n| GADG | −0.7% → −0.6% | −0.21 → −0.19 | −0.43 |\n")
    got = {e.name: e.metrics for e in X.from_markdown_tables(md, "fees.md")}
    assert got == {"Table — WIDG (low fees)": {"ann_return": 1.7, "sharpe": 0.33, "t_stat": 2.45},
                   "Table — WIDG (high fees)": {"sharpe": 0.14}, "Table — GADG (high fees)": {"sharpe": -0.43}}


def test_variant_columns_need_a_second_variant():
    def variants(md):
        return [e.extra.get("variant") for e in X.from_markdown_tables(md, "x.md") if e.extra.get("variant")]
    row = "|---|---|---|\n| WIDG | 0.41 | 0.29 |\n"
    assert variants("| Book | Gross Sharpe, day 1 | Gross Sharpe, day 2 |\n" + row) == []       # before costs
    assert variants("| Book | Sharpe vs widget | Sharpe vs gadget |\n" + row) == []           # comparisons
    assert variants("| Book | Ensemble Sharpe | Hit rate |\n" + row) == []                   # one variant is no grid
    assert variants("| Book | Live Sharpe | Paper Sharpe |\n" + row) == ["Live", "Paper"]
    # cells that state their own t under '(t)', or open with a verdict
    md = ("| Book | 3-factor alpha (t) | 4-factor alpha (t) |\n|---|---|---|\n| WIDG | +1.1% (2.6) | +0.8% (1.9) |\n"
          "| GADG | Rejected: -0.2% (-0.4) | -0.5% (-0.9) |\n")
    got = {e.name: (e.metrics, e.verdict) for e in X.from_markdown_tables(md, "f.md")}
    assert got == {"Table — WIDG (3-factor)": ({"alpha": 1.1, "t_stat": 2.6}, None),
                   "Table — WIDG (4-factor)": ({"alpha": 0.8, "t_stat": 1.9}, None),
                   "Table — GADG (3-factor)": ({"alpha": -0.2, "t_stat": -0.4}, "rejected"),
                   "Table — GADG (4-factor)": ({"alpha": -0.5, "t_stat": -0.9}, None)}


def test_a_training_or_validation_column_is_in_sample_and_a_test_column_out_of_sample():
    md = ("## Walk-forward results\n\n| Model | Train IC | Test IC | Validation Sharpe | Test Sharpe |\n|---|---|---|---|---|\n"
          "| gadget model | 0.061 | 0.023 | 0.95 | 0.27 |\n")
    got = {e.extra["variant"]: e.extra["sample"] for e in X.from_markdown_tables(md, "wf.md")}
    assert got == {"Train": "in", "Test": "out", "Validation": "in"}


def test_results_file_json():
    raw = '[{"name": "momentum", "metrics": {"sharpe": 0.8, "t_stat": 2.4}, "oos": true, "costs": "stated"}]'
    exps, strategies = X.from_results_file("results/terminal_experiments.json", "json", raw)
    assert exps[0].metrics == {"sharpe": 0.8, "t_stat": 2.4}
    assert exps[0].extra["explicit"]["oos"] is True


def test_doc_context():
    c = X.doc_context("Walk-forward backtest net of costs, 2011-2024 out-of-sample.")
    assert c["result_kind"] == "historical_backtest" and c["oos"] and c["costs"] == "stated" and "2011-2024" in c["periods"]
    assert X.doc_context("All results come from a synthetic toy world.")["result_kind"] == "synthetic_demo"


def test_signal_sniffer():
    raw = "ticker,period_end,pred_gm_chg_next,rev\nAAOI,2026-09-30,0.02,1\nCOHR,2026-09-30,-0.01,2\nLITE,2026-09-30,0.005,3\n"
    m = S.sniff_csv("out/screen.csv", raw)
    assert m and m["value_col"] == "pred_gm_chg_next" and m["date_col"] == "period_end"
    sigs = S.load_signals(raw, m)
    assert {s["instrument"] for s in sigs} == {"AAOI", "COHR", "LITE"}
    book = "ticker,action,weight,shares,ref_price\nAMD,SELL SHORT,0.15,27,560\nNVDA,BUY,0.2,92,217\n"
    mb = S.sniff_csv("data/book.csv", book)
    out = {s["instrument"]: s["direction"] for s in S.load_signals(book, mb)}
    assert out == {"AMD": -1, "NVDA": 1}


def test_list_items_keep_their_continuation_lines_and_lead_ins_are_not_statements():
    text = ("**Risks to the call (upside for the stock):**\n\n"
            "1. Widgets work:\n"
            "   - a second customer independent of the first;\n"
            "   - margins above 30% for two years.\n"
            "2. Hit rate is 54% in the first half and\n"
            "   -0.031 (t -2.75) in the second half.\n\n"
            "[[pair fig_a.png | Exhibit 2.\n")
    assert [s for _, s in C.statements(text)] == [            # made-up text
        "Widgets work: a second customer independent of the first; margins above 30% for two years.",
        "Hit rate is 54% in the first half and -0.031 (t -2.75) in the second half."]


def test_not_preregistered_is_not_out_of_sample():
    assert not X.OOS.search("Part B exploratory (NOT pre-registered): realized-vol level")
    assert not X.OOS.search("a non-preregistered variant of the book")
    assert X.OOS.search("The pre-registered holdout, 2019-2024")


def test_a_results_file_states_its_own_verdict():
    raw = ('{"name": "EXP-0001", "metrics": {"sharpe": 1.6, "t_stat": 9.8, "n_obs": 410}, '      # made-up numbers
           '"report": {"verdict": "insufficient", "verdict_reason": "no out-of-sample period"}}')
    exps, _ = X.from_results_file("dashboard/data/experiments/EXP-0001.json", "json", raw)
    assert exps and exps[0].verdict == "insufficient: no out-of-sample period"
    plain, _ = X.from_results_file("r.json", "json", '{"name": "m", "sharpe": 0.8, "t_stat": 2.4}')
    assert plain[0].verdict is None


def test_an_entry_price_is_not_a_price_target():
    from quant_terminal.extract import finmodels as M
    rows = [["DCF value per share", 24.6], ["Or: a lower entry price (weighted value less a margin of safety)", 21.39]]   # made-up
    out = {o["key"]: o["value"] for o in M.analyse({"sheets": [{"name": "Thesis", "rows": rows}]}, "ACME_thesis.xlsx")["outputs"]}
    assert "price_target" not in out
    rows.append(["12-month price target", 27.3])
    out = {o["key"]: o["value"] for o in M.analyse({"sheets": [{"name": "Thesis", "rows": rows}]}, "ACME_thesis.xlsx")["outputs"]}
    assert out["price_target"] == 27.3


def test_front_matter_lines_preserved():
    p = parse_markdown("---\ntitle: X\nticker: NFLX\n---\n\n# Body\nline\n")
    assert p.meta["ticker"] == "NFLX" and p.title == "X"
    assert p.text.splitlines()[5] == "# Body"


def test_model_outputs_take_the_base_case_column_and_skip_grid_corners():
    from quant_terminal.extract import finmodels as M
    rows = [["ACME valuation summary"], [None], ["Case", "Bear", "Base", "Bull"],      # made-up numbers
            ["DCF value per share", 9.10, 24.60, 38.20], ["Probability", 0.25, 0.5, 0.25],
            ["Price target", 27.30], ["Share price", 20.15], ["Upside", -0.548, 0.221, 0.896],
            ["WACC \\ g", 0.02, 0.025, 0.03], [0.09, 25.1, 26.0, 27.3]]
    info = M.analyse({"sheets": [{"name": "Summary", "rows": rows}]}, "ACME_Model.xlsx")
    out = {o["key"]: o["value"] for o in info["outputs"]}
    assert out["value_per_share"] == 24.60 and out["upside"] == 0.221       # the Base column, not the first (bear) number
    assert (out["bear_value"], out["base_value"], out["bull_value"], out["price_target"]) == (9.1, 24.6, 38.2, 27.3)
    assert "wacc" not in out                                                 # 0.02 is a growth-axis value of the grid
    plain = M.analyse({"sheets": [{"name": "DCF", "rows": [["Implied share price", 12.5, 13.0], ["WACC", 0.104]]}]}, "m.xlsx")
    assert {o["key"]: o["value"] for o in plain["outputs"]} == {"value_per_share": 12.5, "wacc": 0.104}


def test_case_values_come_from_the_value_column_not_probabilities_dials_or_revenue():
    from quant_terminal.extract import finmodels as M

    def read(*sheets):
        info = M.analyse({"sheets": [{"name": n, "rows": r} for n, r in sheets]}, "ACME_Model.xlsx")
        return {o["key"]: o["value"] for o in info["outputs"]}

    # cases as rows, the probability before the value (made-up numbers)
    out = read(("Cover", [["Scenario valuation"], ["Scenario", None, "Probability", "DCF value", "Implied return"],
                          ["Bear", None, 0.25, 9.1, -0.55], ["Base", None, 0.5, 24.6, 0.22], ["Bull", None, 0.25, 38.2, 0.9]]))
    assert (out["bear_value"], out["base_value"], out["bull_value"]) == (9.1, 24.6, 38.2)
    assert out["value_per_share"] == 24.6                     # the Base row under the 'DCF value' header, not the first row
    # cases as columns: probabilities and revenue by case come before the value per share, and a dial table has no values
    out = read(("Summary", [[None, None, "Bear", "Base", "Bull", "Weighted"], ["Probability", "%", 0.25, 0.5, 0.25, 1],
                            ["Revenue ($M)", None, 5100.0, 6200.0, 7400.0], ["DCF value per share", "$", 9.1, 24.6, 38.2, 24.1]]),
               ("Dials", [["Dial", "Unit", "Bear", "Base", "Bull"], ["Share of market", "%", 0.61, 0.66, 0.7]]))
    assert (out["bear_value"], out["base_value"], out["bull_value"], out["value_per_share"]) == (9.1, 24.6, 38.2, 24.6)
    assert not {"bear_value", "base_value"} & set(read(("Dials", [["Dial", "Unit", "Bear", "Base", "Bull"], ["Share", "%", 0.61, 0.66, 0.7]])))
    # a change log names each case many times: not the scenario table; a bear case at $0 is a value
    out = read(("Change_Log", [["Case", "Step", "Value", "Delta"], ["Bear", "v1", 3.0, 0], ["Bear", "v2", 4.0, 1.0],
                               ["Base", "v1", 20.0, 0], ["Base", "v2", 21.0, 1.0], ["Bull", "v1", 30.0, 0]]),
               ("Thesis", [[None, "Case", "Prob.", "Value/sh", "vs price"], [None, "Bear", 0.3, 0, -1.0],
                           [None, "Base", 0.5, 17.5, -0.4], [None, "Bull", 0.2, 61.0, 1.3]]))
    assert (out["bear_value"], out["base_value"], out["bull_value"]) == (0, 17.5, 61.0)


# a real-data study that also reports synthetic controls (made-up names and numbers)
WIDGET_STUDY = ("# Widget demand forecasts\n\nThe main study uses vendor prices, 2001-2019.\n\n"
                "    pytest -q    # 12 tests, synthetic data only\n\n"
                "## 3. Results\n\n### 3.1 All models\n\n"
                "| Method | Sharpe | t |\n|---|---|---|\n| Ridge | 0.41 | 2.6 |\n| Trees | 0.12 | 0.7 |\n\n"
                "## 5. Synthetic checks\n\n```\n# rerun the main study first\n```\n\n### 5.1 Strong signal\n\n"
                "| Method | IC | t |\n|---|---|---|\n| Ridge | 0.08 | 9.1 |\n| Trees | 0.09 | 9.8 |\n\n"
                "## 6. Notes\n\nOn synthetic data with a planted signal, the tree model finds 80% of it (t 6.2, p 0.001).\n\n"
                "The best method earns a Sharpe of 0.41 net of costs (t 2.6, p 0.01).\n")


def test_a_document_is_synthetic_as_a_whole_only_when_it_says_so():
    assert X.doc_context(WIDGET_STUDY)["result_kind"] != "synthetic_demo"
    assert X.doc_context("The spread positions are synthetic, priced at quoted vols.")["result_kind"] != "synthetic_demo"
    for text in ("> **Synthetic data.** All games come from a generated league.\n\nThe Brier score is 0.21 (t 3.0).",
                 "Generated by a script. **All results are on the synthetic market.**",
                 "These numbers describe a synthetic order book, not a real exchange.",
                 "Every game is played in a toy-world league with fictional teams."):
        assert X.doc_context(text)["result_kind"] == "synthetic_demo", text


def test_synthetic_controls_beside_a_real_study_are_synthetic_and_the_study_is_not():
    kind = X.doc_context(WIDGET_STUDY)["result_kind"]
    tables = {e.name: X.result_kind(e, kind) for e in X.from_markdown_tables(WIDGET_STUDY, "reports/REPORT.md")}
    assert tables["3.1 All models — Ridge"] == kind
    assert tables["5.1 Strong signal — Ridge"] == "synthetic_demo"        # under '5. Synthetic checks'
    sentences = {e.extra["statement"][:12]: X.result_kind(e, kind) for e in X.from_text(chunk_text(WIDGET_STUDY), "reports/REPORT.md")}
    assert sentences["On synthetic"] == "synthetic_demo" and sentences["The best met"] == kind
    stated = X.Experiment(name="runs: E2", source_kind="results_file", extra={"explicit": {"result_kind": "historical_backtest"}})
    assert X.result_kind(stated, "synthetic_demo") == "historical_backtest"       # what a results file states wins


def test_a_row_or_a_path_that_says_synthetic_marks_that_result_only():
    text = ("## Scorecard\n\n| Hypothesis | Data | Result | Evidence |\n|---|---|---|---|\n"
            "| H1 | synthetic | supported | delay 8.1 vs 9.9 (t 4.2) |\n| H2 | historical | supported | score -3.1 vs -3.4 (t 2.4) |\n\n"
            "## E3. Widget fading (real quotes; the first test's markets as a positive control)\n\n"
            "| Test | t |\n|---|---|\n| H4 | 3.1 |\n")
    kinds = {e.name.split(" — ")[1]: X.result_kind(e, "historical_backtest") for e in X.from_markdown_tables(text, "docs/REPORT.md")}
    assert kinds == {"H1": "synthetic_demo", "H2": "historical_backtest", "H4": "historical_backtest"}
    for path, kind in (("runs/syn-walk/summary.csv", "synthetic_demo"), ("runs/widget_holdout/summary.csv", "historical_backtest"),
                       ("runs/async_jobs/summary.csv", "historical_backtest")):
        e = X.Experiment(name="summary: rule_a", source_kind="results_file", location=path)
        assert X.result_kind(e, "historical_backtest") == kind, path


def test_a_results_file_is_synthetic_by_its_own_name_or_its_projects_whole_documents(tmp_path):
    from quant_terminal.classify import _contextualise_result_experiments
    from quant_terminal.db import DB
    db = DB(tmp_path / "quant_terminal.db")
    for i, (name, loc) in enumerate((("synthetic_runs: Trees", "reports/tables/synthetic_runs.csv"),
                                     ("widget_book: momentum", "reports/tables/widget_book.csv"))):
        db.insert("experiments", {"fingerprint": f"r{i}", "project_id": 1, "name": name, "location": loc, "status": "active",
                                  "source_kind": "results_file", "metrics": '{"sharpe": 0.4, "t_stat": 2.1}', "flags": "[]"})

    def kinds():
        return {r["name"]: (r["result_kind"], "synthetic_data" in r["flags"]) for r in db.all("SELECT * FROM experiments")}

    _contextualise_result_experiments(db, 1, WIDGET_STUDY, [])
    assert kinds()["synthetic_runs: Trees"] == ("synthetic_demo", True)
    assert kinds()["widget_book: momentum"][0] not in (None, "synthetic_demo") and not kinds()["widget_book: momentum"][1]
    _contextualise_result_experiments(db, 1, "**All data are synthetic**, generated by a script.", [])
    assert kinds()["widget_book: momentum"] == ("synthetic_demo", True)


SPREAD_NOTE = ("# Widget spreads\n\n"                                                       # made-up note
               "## Walk-forward results\n\n"
               "| Pair | Sharpe | t |\n|---|---:|---:|\n| widget spread | 0.61 | 3.40 |\n| gadget spread | 0.29 | 2.20 |\n\n"
               "Across 12 tests the Holm-adjusted bar is t = 2.87, and only the widget spread clears it. "
               "All figures are net of costs.\n\n"
               "### By venue\n\n"
               "| Venue | Sharpe | t |\n|---|---:|---:|\n| cheap venue | 0.31 | 2.40 |\n\n"
               "## Full sample\n\n"
               "| Pair | Sharpe | t |\n|---|---:|---:|\n| gadget spread | 0.35 | 2.60 |\n")


def _bars(sentence):
    return [b["value"] for b in X.stated_bars(chunk_text("## Notes\n\n" + sentence + "\n"))]


def test_the_bar_a_write_up_sets_itself():
    for s, v in (("Across 12 tests the Holm-adjusted bar is t = 2.87, and only the widget spread clears it.", 2.87),
                 ("The widget book clears the hurdle (t >= 2.5, Bonferroni) in the holdout.", 2.5),
                 ("The gadget book reached t = 2.1, against a bar of 2.6.", 2.6)):
        assert _bars(s) == [v], s
    for s in ("The gap between the two books is small (t = 1.74, Holm p = 0.62).",       # no bar
              "The 0.25 threshold was set before the run.",
              "A break at t = 120 is flagged once both thresholds are tuned.",
              "Positions open at an entry threshold of 1.8 standard deviations.",          # a trading rule
              "The fund's hurdle of 8% a year is met in four years of six."):
        assert _bars(s) == [], s


def test_a_bar_holds_in_its_section_and_the_sections_under_it():
    bars = X.stated_bars(chunk_text(SPREAD_NOTE))
    rows = {e.name: X.bar_for(e.extra["section"], bars) for e in X.from_markdown_tables(SPREAD_NOTE, "notes/spreads.md")}
    assert {k: (b or {}).get("value") for k, b in rows.items()} == {
        "Walk-forward results — widget spread": 2.87, "Walk-forward results — gadget spread": 2.87,
        "By venue — cheap venue": 2.87, "Full sample — gadget spread": None}


TIMING_NOTE = ("## Timing rule\n\n"                                                          # made-up note
               "Trading only when the widget forecast tops its walk-forward estimate earned +0.5% a month (Sharpe 1.1, t 4.6). "
               "The rule was fixed in advance; still, this is an in-sample result until a later period confirms it. "
               "The gadget version earned +0.2% a month out of sample (Sharpe 0.4, t 2.3).\n")


def test_a_result_its_write_up_calls_in_sample_is_in_sample():
    found = {e.extra["statement"][:20]: e for e in X.from_text(chunk_text(TIMING_NOTE), "notes/timing.md")}
    widget, gadget = found["Trading only when th"], found["The gadget version e"]
    assert X.OOS.search(widget.extra["statement"])
    assert X.said_in_sample(widget).startswith("The rule was fixed in advance; still, this is an in-sample result")
    assert X.OOS.search(gadget.extra["statement"]) and X.said_in_sample(gadget) is None    # the comment was not about it
    for s in ("Sharpe 0.9 (t 3.3) over the whole period, though this was in-sample.",
              "The carry rule has no out-of-sample test yet: Sharpe 0.7, t 2.6."):
        assert X.IN_SAMPLE_SAID.search(s), s
    for s in ("In-sample results set the window length; the holdout Sharpe is 0.7 (t 2.5).",
              "Pick a split date: data before it is in-sample, data after it is the holdout."):
        assert not X.IN_SAMPLE_SAID.search(s), s


GADGET_NOTE = (                                                                               # a made-up note
    "# Gadget order-flow note\n\n## 4. Results\n\n### 4.1 Registered books\n\n"
    "| Book | Return/yr | t | Factor α/yr | α t | Other: α/yr | Other: α t |\n|---|---:|---:|---:|---:|---:|---:|\n"
    "| Paired buys, 6m | 0.9% | +0.35 | 15.2% | +2.71 | -0.4% | -0.22 |\n"
    "| Post hoc: gadget window | 2.6% | +2.28 | 2.4% | +2.19 | 1.0% | +2.44 |\n\n"
    "### 4.2 Book results\n\n"
    "- **Paired buys:** 15.2% alpha, t +2.71. That does not hold for gadgets, and its Bonferroni p-value is 0.84.\n"
    "- **Gadget sells:** a short-minus-long gadget book earns 5.4% a year (t +1.81). With three names a side it is\n"
    "  not significant (Holm p 0.33).\n"
    "- **Gadget buys:** 9.1% alpha, t +2.60. But it leans on two names, and its edge came from one quarter (exploratory).\n\n"
    "It held as registered (one-sided p = 0.002), and a post-hoc look at the fills agrees.\n\n"
    "In the exploratory window the widget gain is +0.15 (p = 0.07) and 1.6% a year (t 1.8).\n\n"
    "The gadget calendar rule earns 1.8% a year (t 2.3). That split was chosen after seeing the data.\n\n"
    "### 4.3 Widget checks (exploratory)\n\n"
    "| Book | Sharpe | t |\n|---|---:|---:|\n| widget-only book | 0.44 | 2.10 |\n| every widget book | 0.52 | 2.60 |\n"
    "| gadget pairs | 0.31 | 2.05 |\n\n"
    "### 4.4 Robustness\n\n"
    "| Check | Sharpe | t |\n|---|---:|---:|\n| excluding names from the exploratory sample | 0.31 | 2.05 |\n"
    "| all widget books | 0.52 | 2.60 |\n\n"
    "### 4.5 Registered and exploratory widget tests\n\n"
    "| Book | Sharpe | t |\n|---|---:|---:|\n| gadget-only book | 0.29 | 2.20 |\n")


def _gadget_results():
    tables = X.from_markdown_tables(GADGET_NOTE, "reports/note.md")
    text = X.from_text(chunk_text(GADGET_NOTE), "reports/note.md")
    return {e.name.split(" — ")[-1]: e for e in tables}, {e.extra["statement"][:16]: e for e in text}


def test_a_result_its_write_up_calls_post_hoc_or_exploratory():
    tables, text = _gadget_results()
    marked = {k: X.said_post_hoc(e) for k, e in {**tables, **text}.items() if X.said_post_hoc(e)}
    assert set(marked) == {"Post hoc: gadget window", "Post hoc: gadget window (Factor)", "Post hoc: gadget window (Other)",
                           "widget-only book", "every widget book", "gadget pairs", "In the explorato", "The gadget calen"}
    assert marked["Post hoc: gadget window (Factor)"] == ("4.1 Registered books — Post hoc: gadget window (Factor)", "row")
    assert marked["widget-only book"] == ("4.3 Widget checks (exploratory)", "section")
    assert marked["In the explorato"] == ("In the exploratory window the widget gain is +0.15", "sentence")
    assert marked["The gadget calen"] == ("That split was chosen after seeing the data.", "sentence")
    # a later check ('..., and a post-hoc look'), another sample ('excluding names from the exploratory sample'), a
    # heading that names both kinds and a comment's bracket on another clause ('... from one quarter (exploratory).')
    # mark nothing
    assert "It held as regis" in text and "excluding names from the exploratory sample" in tables
    assert "gadget-only book" in tables and "Gadget buys: 9.1" in text
    # a row of the exploratory part that repeats a row of the note outside it ('every widget book', 'all widget books')
    # is a reference; the same numbers under another label ('gadget pairs') are not
    X.link_restatements(list(tables.values()) + list(text.values()))
    assert tables["every widget book"].extra["reference"] and X.said_post_hoc(tables["every widget book"]) is None
    assert X.said_post_hoc(tables["gadget pairs"])[1] == "section" and X.said_post_hoc(tables["widget-only book"])
    assert "reference" not in tables["all widget books"].extra


CORRECTION_NOTE = (                                                                           # a made-up note
    "## Results\n\n"
    "The widget book earns 3.6% a year (t 2.5; Holm p 0.27) against 2.8% for gadgets.\n\n"
    "A gain counts when it is positive with Holm p < 0.05 and t = 2.0 or more.\n\n"
    "The widget strategy has Sharpe 0.62 against BH 0.58 (p = 0.31).\n\n"
    "The widget spread beats the gadget spread (t = 2.2); gadget-only returns are 3% a year (Holm p 0.30).\n\n"
    "The carry book earns 1.9% a year (t 2.3, Holm p 0.012).\n\n"
    "## Multiple testing\n\n"
    "| Test | t | raw p | Holm | BH |\n|---|---:|---:|---:|---:|\n"
    "| widget:9m | 3.30 | 0.001 | 0.024 | 0.015 |\n| gadget:3m | 2.20 | 0.028 | 0.240 | 0.110 |\n\n"
    "| Segment | Trades | PnL (c) | 95% CI | Holm p |\n|---|---:|---:|---|---:|\n"
    "| widgets | 210 | +0.8 | -0.3 to +1.9 | 0.41 |\n| gadgets | 190 | +2.1 | +0.9 to +3.3 | < 0.001 |\n\n"
    "| Method | Net Sharpe | t | Gap (t; Holm p) |\n|---|---:|---:|---|\n| widget blend | 0.64 | 2.4 | +0.18 (2.0; 0.15) |\n")


def test_an_adjusted_p_value_of_its_own_that_fails_its_correction():
    exps = X.from_markdown_tables(CORRECTION_NOTE, "c.md") + X.from_text(chunk_text(CORRECTION_NOTE), "c.md")
    failed = {(e.extra.get("statement") or e.name.split(" — ")[-1])[:16]: X.failed_correction(e) for e in exps}
    assert {k: (a["method"], a["p"]) for k, a in failed.items() if a} == {
        "The widget book ": ("Holm", 0.27), "gadget:3m": ("Holm", 0.24), "widgets": ("Holm", 0.41)}
    # a bound states a rule or a pass; a buy-and-hold figure, another clause's p and a combined column are not its own
    for k in ("A gain counts wh", "The widget strat", "The widget sprea", "The carry book e", "widget:9m", "gadgets",
              "widget blend"):
        assert k in failed and failed[k] is None, k
    # a comment after the result speaks of it ('With three names a side it is not significant (Holm p 0.33)')
    _, text = _gadget_results()
    assert X.failed_correction(text["Gadget sells: a "])["p_text"] == "0.33"
    assert X.failed_correction(text["It held as regis"]) is None


def test_a_table_with_a_holm_column_for_each_statistic():
    note = ("## Blends\n\n| Blend | Sharpe gap [95%] | p | Holm p | IC gap (t) | Holm p |\n|---|---|---:|---:|---|---:|\n"
            "| widget mix | +0.10 [-0.10, 0.30] | 0.30 | 0.90 | +0.0050 (2.40) | 0.12 |\n"
            "| gadget mix | +0.40 [0.10, 0.70] | 0.004 | 0.03 | +0.0010 (0.50) | 0.80 |\n")       # made-up figures
    rows = {e.name.split(" — ")[1]: e for e in X.from_markdown_tables(note, "b.md")}
    # each row's t is its IC gap's: the Holm p after that column is the row's, not the Sharpe gap's before it
    assert {k: (e.metrics["t_stat"], X.failed_correction(e)["p_text"]) for k, e in rows.items()} == {
        "widget mix": (2.4, "0.12"), "gadget mix": (0.5, "0.80")}


def test_a_sentence_passes_what_it_says_to_the_table_row_it_restates():
    tables, text = _gadget_results()
    X.link_restatements(list(tables.values()) + list(text.values()))
    said = tables["Paired buys, 6m (Factor)"].extra["restated"]
    assert [(r["correction"]["method"], r["correction"]["p_text"], r["post_hoc"]) for r in said] == [("Bonferroni", "0.84", None)]
    assert X.failed_correction(text["Paired buys: 15."])["quote"] == ("That does not hold for gadgets, and its Bonferroni "
                                                                       "p-value is 0.84.")
    for k in ("Paired buys, 6m", "Paired buys, 6m (Other)"):                  # other statistics: other results
        assert "restated" not in tables[k].extra, k
