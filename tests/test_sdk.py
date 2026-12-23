"""The optional SDK: files it writes are read exactly as stated."""
import sys
from pathlib import Path

from quant_terminal import config, sync
from quant_terminal.db import DB

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdk"))
import terminal_sdk  # noqa: E402


def test_sdk_roundtrip(tmp_path, monkeypatch):
    proj = tmp_path / "ws" / "momentum-book"
    proj.mkdir(parents=True)
    (proj / "README.md").write_text("# Momentum book\n\nA small research project.\n", encoding="utf-8")
    terminal_sdk.write_manifest(proj, name="Momentum book", category="quant_trading", summary="12-1 momentum with a vol target.",
                           companies=["NVDA"])
    terminal_sdk.publish_signals([{"ticker": "NVDA", "signal": 1, "expected_return": 0.04, "confidence": 0.6},
                             {"ticker": "AMD", "signal": -1, "expected_return": -0.02, "confidence": 0.5}],
                            path=proj / "terminal_signals.csv", horizon="20d", strategy="mom")
    terminal_sdk.log_experiment("12-1 momentum", {"sharpe": 0.8, "t_stat": 2.4}, path=proj / "results" / "terminal_experiments.json",
                           oos=True, costs="stated", result_kind="historical_backtest", period="2011-2024")
    monkeypatch.setenv("QUANT_TERMINAL_WORKSPACE_ROOTS", str(tmp_path / "ws"))
    s = config.load("private", tmp_path / "data")
    r = sync.run(s, trigger="test", only={"local"})
    assert r["status"] in ("ok", "partial"), r
    db = DB(s.db_path)
    p = db.one("SELECT * FROM projects WHERE slug='momentum-book'")
    assert p["category"] == "quant_trading" and p["summary"].startswith("12-1 momentum")
    e = db.one("SELECT * FROM experiments WHERE source_kind='sdk'")
    assert e and e["oos"] == 1 and e["costs"] == "stated" and e["result_kind"] == "historical_backtest"
    sigs = {r["instrument"]: r["direction"] for r in db.all("SELECT instrument, direction FROM signals WHERE active=1 AND source_kind='project_output'")}
    assert sigs == {"NVDA": 1, "AMD": -1}


def test_sdk_log_keeps_results_judged_by_counts():
    """An SDK entry judged by counts (no t, p or other statistic the terminal names) is still a result: its verdict states
    it and no statistic is made up for it, and a long log is read in full. Other results files still need a statistic."""
    import json
    from quant_terminal.extract import experiments as X
    log = [{"name": "W1: widget counts", "metrics": {"n_supported": 7, "n_cases": 9}, "oos": True,
            "result_kind": "statistical_study", "verdict": "Widget model beats the plain model for 7/9 cases."}]
    log += [{"name": f"W{i + 2}", "metrics": {"t_stat": 0.1 * i}, "oos": False, "result_kind": "statistical_study"}
            for i in range(80)]
    exps, _ = X.from_results_file("results/terminal_experiments.json", "json", json.dumps(log))
    assert len(exps) == 81
    counted = exps[0]
    assert counted.name.endswith("W1: widget counts") and counted.metrics == {}
    assert counted.verdict.startswith("Widget model beats") and counted.extra["explicit"]["oos"] is True
    other, _ = X.from_results_file("results/summary.json", "json", json.dumps(log))
    assert len(other) == 59 and all(e.metrics for e in other)    # first 60 entries, less the one with no statistic


def test_copies_of_the_sdk_log_are_not_counted_again(tmp_path, monkeypatch):
    """Only results/terminal_experiments.json at the project root is the project's log. A copy elsewhere (a web terminal's
    download folder, a website's published app) is an ordinary results file, so each logged result appears once."""
    from quant_terminal.extract import experiments as X
    assert X.is_sdk_log("results/terminal_experiments.json") and X.is_sdk_log("Results\\Terminal_Experiments.json")
    assert not X.is_sdk_log("web/data/results/terminal_experiments.json")
    assert not X.is_sdk_log("apps/gizmo-lab/data/results/terminal_experiments.json")
    proj = tmp_path / "ws" / "gizmo-lab"
    proj.mkdir(parents=True)
    (proj / "README.md").write_text("# Gizmo lab\n\nA made-up study of gizmos.\n", encoding="utf-8")
    log = proj / "results" / "terminal_experiments.json"
    terminal_sdk.log_experiment("G1 gizmo vs baseline", {"t_stat": 1.1, "p_value": 0.27}, path=log, oos=True,
                                result_kind="statistical_study")
    terminal_sdk.log_experiment("G2 gizmo counts", {"n_supported": 3, "n_cases": 5}, path=log, oos=True,
                                result_kind="statistical_study", verdict="Gizmos win 3 of 5 cases.")
    copy = proj / "web" / "data" / "results" / "terminal_experiments.json"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(log.read_bytes())
    terminal_sdk.write_manifest(proj, name="Gizmo lab", category="research_tools", experiments="sdk_only")
    monkeypatch.setenv("QUANT_TERMINAL_WORKSPACE_ROOTS", str(tmp_path / "ws"))
    s = config.load("private", tmp_path / "data")
    r = sync.run(s, trigger="test", only={"local"})
    assert r["status"] in ("ok", "partial"), r
    db = DB(s.db_path)
    pid = db.scalar("SELECT id FROM projects WHERE slug='gizmo-lab'")
    active = db.all("SELECT e.name, e.source_kind, d.path FROM experiments e JOIN documents d ON d.id = e.document_id "
                    "WHERE e.project_id=? AND e.status='active'", (pid,))
    assert sorted(x["name"].rsplit(": ", 1)[-1] for x in active) == ["G1 gizmo vs baseline", "G2 gizmo counts"]
    assert {(x["source_kind"], x["path"]) for x in active} == {("sdk", "results/terminal_experiments.json")}


def test_sdk_only_manifest_replaces_inferred_experiments(tmp_path, monkeypatch):
    """quant-terminal.yaml experiments: sdk_only -> the SDK log is the experiment list; results inferred from prose are kept but not
    shown, stay hidden across unchanged syncs, and come back when the flag goes."""
    proj = tmp_path / "ws" / "mixed-study"
    (proj / "docs").mkdir(parents=True)
    (proj / "README.md").write_text("# Mixed study\n\nReal bank data and a synthetic network experiment.\n", encoding="utf-8")
    (proj / "docs" / "REPORT.md").write_text(
        "# Report\n\n## Results\n\nOn synthetic networks the signal had a Sharpe ratio of 1.4 (t = 3.2, p = 0.001).\n\n"
        "The network measure predicts deposit outflows with t = -0.19 (p = 0.85).\n", encoding="utf-8")
    terminal_sdk.log_experiment("A1 network measure vs deposit outflows", {"t_stat": -0.19, "p_value": 1.0},
                           path=proj / "results" / "terminal_experiments.json", oos=False, result_kind="statistical_study")
    monkeypatch.setenv("QUANT_TERMINAL_WORKSPACE_ROOTS", str(tmp_path / "ws"))
    s = config.load("private", tmp_path / "data")

    def sync_and_count():
        r = sync.run(s, trigger="test", only={"local"})
        assert r["status"] in ("ok", "partial"), r
        db = DB(s.db_path)
        pid = db.scalar("SELECT id FROM projects WHERE slug='mixed-study'")
        rows = db.all("SELECT source_kind, status FROM experiments WHERE project_id=?", (pid,))
        caps = __import__("json").loads(db.scalar("SELECT capabilities FROM projects WHERE id=?", (pid,)))
        return ({(x["source_kind"] == "sdk", x["status"]) for x in rows}, caps["experiments"],
                sum(1 for x in rows if x["source_kind"] != "sdk"))

    terminal_sdk.write_manifest(proj, name="Mixed study", category="research_tools")
    kinds, n_shown, n_inferred = sync_and_count()
    assert n_inferred >= 1 and kinds == {(True, "active"), (False, "active")}      # without the flag: both shown

    terminal_sdk.write_manifest(proj, name="Mixed study", category="research_tools", experiments="sdk_only")
    kinds, n_shown, _ = sync_and_count()
    assert kinds == {(True, "active"), (False, "replaced")} and n_shown == 1
    kinds, n_shown, _ = sync_and_count()                                            # nothing changed: still replaced
    assert kinds == {(True, "active"), (False, "replaced")} and n_shown == 1

    terminal_sdk.write_manifest(proj, name="Mixed study", category="research_tools")    # flag removed: inferred ones return
    kinds, n_shown, _ = sync_and_count()
    assert kinds == {(True, "active"), (False, "active")} and n_shown == 1 + n_inferred
