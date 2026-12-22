import json

from quant_terminal import assistant as A
from quant_terminal import health as H
from quant_terminal.db import DB


class _Settings:
    is_public = False
    owner = "someone"


def _failing(n):
    return {"failing": True, "failed_runs": n, "since": "2026-11-23T07:50:05Z", "first_failed_id": 7,
            "failed_step": "Export (privacy-scanned)", "last_success": "2026-11-23T01:22:44Z",
            "latest": {"url": "https://github.com/someone/quant-terminal/actions/runs/9"}}


def test_public_build_alert_opens_once_and_resolves_itself(tmp_path, monkeypatch):
    db = DB(tmp_path / "t.db")
    rid = db.insert("sync_runs", {"started_at": "2026-11-25T00:00:00+00:00", "mode": "private", "trigger": "test", "status": "running"})
    monkeypatch.setattr(H, "public_build", lambda owner, **k: _failing(1))
    assert A._public_build(db, rid, _Settings()) == 0                      # one failure can be a hiccup: no alert
    monkeypatch.setattr(H, "public_build", lambda owner, **k: _failing(3))
    assert A._public_build(db, rid, _Settings()) == 1
    assert A._public_build(db, rid, _Settings()) == 0                      # same streak: updated, not duplicated
    a = db.one("SELECT * FROM alerts WHERE dedupe_key='sys:public-build:7'")
    assert a["status"] == "new" and a["basis"] == "system" and "privacy scan" in a["detail"]
    monkeypatch.setattr(H, "public_build", lambda owner, **k: {"failing": False, "failed_runs": 0, "latest": {}, "last_success": "x"})
    A._public_build(db, rid, _Settings())
    assert db.one("SELECT status FROM alerts WHERE dedupe_key='sys:public-build:7'")["status"] == "resolved"


def _run(db, n):
    return db.insert("sync_runs", {"started_at": f"2026-12-1{n}T00:00:00+00:00", "mode": "private", "trigger": "test", "status": "ok"})


def test_unreadable_calls_alert_at_once_and_close_by_themselves(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "public_build", lambda owner, **k: None)
    db = DB(tmp_path / "t.db")
    runs = [_run(db, i) for i in range(3)]
    for r in runs[:2]:
        db.insert("sync_errors", {"run_id": r, "source_key": "web:example.org", "stage": "parse",
                                  "message": "1 published research page(s) still show a call ...", "created_at": "x"})
    A._system(db, runs[0], _Settings())                                          # the first run with the error
    a = db.one("SELECT * FROM alerts WHERE dedupe_key='sys:parse:web:example.org'")
    assert a["status"] == "new" and a["basis"] == "system" and a["title"] == "Calls on example.org can no longer be read"
    A._system(db, runs[1], _Settings())
    assert db.scalar("SELECT COUNT(*) FROM alerts") == 1                         # not also a 'Repeated sync errors' alert
    A._system(db, runs[2], _Settings())                                          # the calls read again
    assert db.scalar("SELECT status FROM alerts WHERE dedupe_key='sys:parse:web:example.org'") == "resolved"


def test_reopen_keeps_dismissals_and_brings_back_resolved(tmp_path):
    db = DB(tmp_path / "t.db")
    rid = _run(db, 0)
    args = ("impact", "actual_update", "notice", "GADG call may be affected")
    assert A._alert(db, rid, "k", *args, "change 1", reopen=True)
    db.execute("UPDATE alerts SET status='seen'")
    assert not A._alert(db, rid, "k", *args, "change 1", reopen=True)          # nothing new: stays seen
    assert A._alert(db, rid, "k", *args, "change 2", reopen=True)              # new content: new again
    db.execute("UPDATE alerts SET status='dismissed'")
    assert not A._alert(db, rid, "k", *args, "change 3", reopen=True)          # the user's dismissal stands
    assert db.scalar("SELECT status FROM alerts") == "dismissed" and db.scalar("SELECT COUNT(*) FROM alerts") == 1


def test_repeated_errors_close_by_themselves_and_return(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "public_build", lambda owner, **k: None)
    db = DB(tmp_path / "t.db")
    runs = [_run(db, i) for i in range(3)]
    for r in runs[:2]:
        db.insert("sync_errors", {"run_id": r, "source_key": "website", "stage": "website", "message": "sitemap 404", "created_at": "x"})
    A._system(db, runs[1], _Settings())
    status = lambda: db.scalar("SELECT status FROM alerts WHERE dedupe_key='sys:err:website'")
    assert status() == "new"
    A._system(db, runs[2], _Settings())                                         # no error in the latest run
    assert status() == "resolved"
    r4 = _run(db, 3)
    db.insert("sync_errors", {"run_id": r4, "source_key": "website", "stage": "website", "message": "sitemap 404", "created_at": "x"})
    A._system(db, r4, _Settings())                                              # 2 of the last 3 runs again
    assert status() == "new"


def test_backlog_consolidation(tmp_path):
    db = DB(tmp_path / "t.db")
    rid = _run(db, 0)
    sid = db.insert("sources", {"kind": "local", "key": "local:work/acme-thesis", "name": "acme-thesis", "project_id": 1,
                                "first_seen": "2026-11-20T00:00:00+00:00"})
    db.insert("sources", {"kind": "github", "key": "gh:me/acme-thesis", "name": "acme-thesis", "project_id": 1,
                          "first_seen": "2026-12-04T00:00:00+00:00"})
    db.insert("theses", {"fingerprint": "t1", "symbol": "GADG", "project_id": 2, "status": "active", "stance": "long"})
    db.insert("theses", {"fingerprint": "t2", "symbol": "GADG", "project_id": 2, "status": "superseded", "stance": "long"})
    eid = db.insert("entities", {"kind": "company", "key": "company:GADG", "name": "Gadget Inc", "symbol": "GADG"})
    for pid, slug, sal in [(5, "gadg-research", 1.0), (7, "earnings-lab", 0.24), (8, "gadg-vol", 1.0)]:
        db.insert("projects", {"id": pid, "slug": slug, "name": slug})
        db.insert("project_entities", {"project_id": pid, "entity_id": eid, "salience": sal, "documents": 4, "mentions": 20})
    old = [("conn:5:7:GADG:2026-11", "connection"), ("conn:7:5:GADG:2026-12", "connection"), ("conn:5:7:ZZZZ:2026-12", "connection"),
           ("impact:5:1:0123456789", "impact"), ("impact:5:2:abcdefabcd", "impact"), ("new:gh:me/acme-thesis", "new_project"),
           ("new:local:work/acme-thesis", "new_project"), ("conn:8:5:GADG:2026-12", "connection"),
           ("sys:signal:local:work/x:out/scores.csv", "integration")]
    for i, (key, kind) in enumerate(old):
        db.insert("alerts", {"dedupe_key": key, "kind": kind, "basis": "x", "severity": "info", "title": key, "detail": "",
                             "status": "new", "created_at": f"2026-12-0{i + 1}", "updated_at": f"2026-12-0{i + 1}", "run_id": rid})
    db.execute("UPDATE alerts SET status='dismissed' WHERE dedupe_key='conn:5:7:GADG:2026-11'")
    assert A.consolidate_backlog(db) == 5          # the dismissed duplicate keeps the user's status
    st = {r["dedupe_key"]: r["status"] for r in db.all("SELECT dedupe_key, status FROM alerts")}
    assert st == {"conn:5:7:GADG:2026-11": "dismissed", "conn:5:7:GADG": "new", "conn:5:7:ZZZZ": "resolved",
                  "impact:5:1:0123456789": "resolved", "impact:5:2:GADG": "new", "new:gh:me/acme-thesis": "resolved",
                  "new:local:work/acme-thesis": "new",
                  "conn:5:8:GADG": "resolved",                          # two projects plainly about GADG: a known link
                  "sys:signal:local:work/x:out/scores.csv": "resolved"}   # replaced by the single signals notice
    assert db.scalar("SELECT COUNT(*) FROM audit_log WHERE action='alerts.consolidate'") == 1
    assert sid


def test_one_result_in_two_files_is_one_alert_and_a_repeated_statement_is_not_news(tmp_path):
    db = DB(tmp_path / "t.db")
    rid = _run(db, 0)
    assert A._drop_signature([("t_stat", -0.0957129, -0.203962)]) == A._drop_signature([("t_stat", -0.0957, -0.204)])
    det = lambda x, y: (f"Metrics fell between syncs: t_stat {x} -> {y}. Projects that share companies/themes "
                        "(possibly affected, speculative): none found")
    rows = [("decay:4:results/perf.csv:1111111111", det(-0.0957129, -0.203962)),      # the same result in a CSV ...
            ("decay:4:reports/tables.md:2222222222", det(-0.0957, -0.204)),           # ... and in a report table
            ("decay:4:reports/tables.md:3333333333", det(-0.3002, -0.4309))]          # a different result
    for i, (k, d) in enumerate(rows):
        db.insert("alerts", {"dedupe_key": k, "kind": "strategy_decay", "basis": "actual_update", "severity": "warning", "title": k,
                             "detail": d, "status": "new", "created_at": f"2026-12-0{i + 1}", "updated_at": f"2026-12-0{i + 1}", "run_id": rid})
    texts = [("H15 rejected: alpha t 1.16", "2026-11-20"), ("H15 rejected: alpha t 1.16", "2026-12-10"),
             ("old: H15 rejected:  alpha t 1.16", "2026-12-11")]          # an old-vs-new table repeating it
    fs = [db.insert("findings", {"fingerprint": f"f{i}", "project_id": 4, "text": t, "claim_type": "verified_result",
                                 "status": "active", "first_seen": day}) for i, (t, day) in enumerate(texts)]
    for fid in fs:
        db.insert("alerts", {"dedupe_key": f"decaytext:{fid}", "kind": "strategy_decay", "basis": "actual_update", "severity": "notice",
                             "title": "t", "detail": "", "status": "new", "created_at": "x", "updated_at": "x", "run_id": rid})
    assert A.consolidate_backlog(db) == 3
    st = {r["dedupe_key"]: r["status"] for r in db.all("SELECT dedupe_key, status FROM alerts")}
    assert st[f"decay:4:{A._drop_signature([('t_stat', -0.0957, -0.204)])}"] == "new"
    assert st["decay:4:results/perf.csv:1111111111"] == "resolved"
    assert [st[f"decaytext:{i}"] for i in fs] == ["new", "resolved", "resolved"]     # the first alert on it stays
    assert list(st.values()).count("new") == 3
    first, later, table = (db.one("SELECT * FROM findings WHERE id=?", (i,)) for i in fs)
    assert A._said_before(db, later) and A._said_before(db, table) and not A._said_before(db, first)


def test_a_current_call_alert_for_a_call_already_on_record_is_resolved(tmp_path):
    db = DB(tmp_path / "t.db")
    rid = _run(db, 0)
    old = db.insert("theses", {"fingerprint": "o", "symbol": "ACME", "project_id": 2, "status": "active", "stance": "short",
                               "target_price": 18.4, "first_seen": "2026-10-05T09:00:00+00:00"})   # on record since October
    new = db.insert("theses", {"fingerprint": "n", "symbol": "WIDG", "project_id": 2, "status": "active", "stance": "long",
                               "target_price": 52.2, "first_seen": "2026-12-14T16:07:00+00:00"})   # a call first seen now
    for key, tid in ((f"call:2:ACME:{old}", old), (f"call:2:WIDG:{new}", new)):
        db.insert("alerts", {"dedupe_key": key, "kind": "thesis_changed", "basis": "actual_update", "severity": "notice",
                             "title": key, "detail": "No earlier call on this company in this project. Now: ...", "status": "new",
                             "subjects": '{"project_id": 2, "thesis_id": %d}' % tid, "created_at": "2026-12-14T16:07:30+00:00",
                             "updated_at": "2026-12-14T16:07:30+00:00", "run_id": rid})
    assert A.consolidate_backlog(db) == 1
    st = {r["dedupe_key"]: (r["status"], r["detail"]) for r in db.all("SELECT dedupe_key, status, detail FROM alerts")}
    assert st[f"call:2:ACME:{old}"][0] == "resolved" and "already on record" in st[f"call:2:ACME:{old}"][1]
    assert st[f"call:2:WIDG:{new}"][0] == "new"                            # a genuinely new call stays news


def test_price_move_alert_is_one_per_call(tmp_path):
    db = DB(tmp_path / "t.db")
    rid = _run(db, 0)
    ids = [db.insert("theses", {"fingerprint": fp, "symbol": "WIDG", "project_id": 3, "status": "active", "stance": "long",
                                "price_at_thesis": 41.5, "thesis_date": day, "target_price": 52.2})
           for fp, day in (("memo", "2026-11-29"), ("pdf", "2026-11-28"))]         # two documents stating one call
    for i, tid in enumerate(ids):                                                    # alerts raised under the old rule
        db.insert("alerts", {"dedupe_key": f"gap:moved:{tid}:2026-12", "kind": "stale_thesis", "basis": "actual_update",
                             "severity": "notice", "title": "WIDG moved", "detail": "d", "status": "new", "created_at": "x",
                             "updated_at": f"2026-12-1{i}", "run_id": rid})
    assert A.consolidate_backlog(db) == 1
    db.insert("prices", {"symbol": "WIDG", "date": "2026-12-10", "close": 48.2})
    A._gaps(db, rid)
    rows = {r["dedupe_key"]: r["status"] for r in db.all("SELECT dedupe_key, status FROM alerts WHERE kind='stale_thesis'")}
    assert rows == {"gap:moved:3:WIDG:2026-12": "new", f"gap:moved:{ids[0]}:2026-12": "resolved"}


def test_impact_alert_closes_when_the_project_has_no_call_left(tmp_path):
    db = DB(tmp_path / "t.db")
    rid = _run(db, 0)
    db.insert("theses", {"fingerprint": "t1", "symbol": "GADG", "project_id": 2, "status": "active", "stance": "long"})
    db.insert("theses", {"fingerprint": "t2", "symbol": "GADG", "project_id": 3, "status": "superseded", "stance": "long"})
    for key in ("impact:5:2:GADG", "impact:5:3:GADG", "impact:5:7:0123456789"):
        db.insert("alerts", {"dedupe_key": key, "kind": "impact", "basis": "actual_update", "severity": "notice", "title": key,
                             "detail": "d.", "status": "new", "created_at": "x", "updated_at": "x", "run_id": rid})
    assert A._close_orphaned_impacts(db) == 1
    a = db.one("SELECT status, detail FROM alerts WHERE dedupe_key='impact:5:3:GADG'")
    assert a["status"] == "resolved" and "no longer states a current call" in a["detail"]
    assert db.scalar("SELECT COUNT(*) FROM alerts WHERE status='new'") == 2         # the live call, and an old-form key untouched


def test_changes_in_drafted_reports_raise_no_impact_alert_and_old_ones_close(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "public_build", lambda owner, **k: None)
    db = DB(tmp_path / "t.db")
    _run(db, 0)
    rid = _run(db, 1)
    eid = db.insert("entities", {"kind": "company", "key": "company:WIDG", "name": "Widget Corp", "symbol": "WIDG"})
    for pid, slug in ((1, "widget-research"), (2, "trading-runtime"), (3, "supplier-notes")):
        db.insert("projects", {"id": pid, "slug": slug, "name": slug, "relevance": "investment"})
    db.insert("theses", {"fingerprint": "w1", "symbol": "WIDG", "project_id": 1, "status": "active", "stance": "long",
                         "rating": "BUY", "target_price": 52.2})
    drafted = ["reports/auto/r1.md", "reports/auto/r2.md"]
    for pid, path, doc_type in [(2, p, "automated_report") for p in drafted] + [(3, "notes/supplier-check.md", "report")]:
        doc = db.insert("documents", {"source_id": pid, "project_id": pid, "path": path, "doc_type": doc_type, "status": "active"})
        db.insert("mentions", {"entity_id": eid, "chunk_id": doc, "document_id": doc, "count": 6})
        db.insert("changes", {"run_id": rid, "source_key": f"local:x/{pid}", "project_id": pid, "kind": "new_doc", "path": path})
    db.insert("changes", {"run_id": rid, "source_key": "local:x/2", "project_id": 2, "kind": "updated", "path": ""})
    db.insert("alerts", {"dedupe_key": "impact:2:1:WIDG", "kind": "impact", "basis": "actual_update", "severity": "notice",
                         "title": "trading-runtime changed: WIDG call (BUY, target $52.2) may be affected",
                         "detail": "2 change(s) in trading-runtime touch WIDG.", "status": "new", "created_at": "x", "updated_at": "x",
                         "evidence": json.dumps([{"kind": "change", "project": "trading-runtime", "path": p} for p in drafted]
                                                + [{"kind": "thesis", "id": 1}]), "run_id": rid})
    A.run(_Ctx(db, rid))                                    # new rules: the backlog is consolidated first
    a = {r["dedupe_key"]: r for r in db.all("SELECT dedupe_key, status, detail FROM alerts WHERE kind='impact'")}
    assert a["impact:2:1:WIDG"]["status"] == "resolved"     # closed, and not brought back by the new drafted reports
    assert a["impact:2:1:WIDG"]["detail"].endswith(
        "Resolved: every changed file behind it is a report drafted by a language model, which is not research; such "
        "changes no longer raise impact alerts.")
    assert a["impact:3:1:WIDG"]["status"] == "new"          # a change in research still raises one
    assert set(a) == {"impact:2:1:WIDG", "impact:3:1:WIDG"}


def test_connections_need_real_coverage_and_a_link_not_already_known(tmp_path):
    db = DB(tmp_path / "t.db")
    eid = db.insert("entities", {"kind": "company", "key": "company:ACME", "name": "Acme Corp", "symbol": "ACME"})
    slugs = {1: "acme-thesis", 2: "supply-chain-intel", 3: "event-study", 4: "pairs-lab"}
    for pid, sal in [(1, 0.40), (2, 1.0), (3, 0.3), (4, 0.06)]:
        db.insert("projects", {"id": pid, "slug": slugs[pid], "name": slugs[pid]})
        db.insert("project_entities", {"project_id": pid, "entity_id": eid, "salience": sal, "documents": 3, "mentions": 9})
    assert not A._worth_connecting(db, 1, 2, "ACME", slugs)      # both plainly about ACME (ticker in the name, main subject)
    assert A._worth_connecting(db, 2, 3, "ACME", slugs)          # main subject here, a real side topic there
    assert not A._worth_connecting(db, 2, 4, "ACME", slugs)      # a passing mention in pairs-lab
    assert not A._worth_connecting(db, 2, 9, "ACME", slugs)      # unknown project


def test_a_connection_closed_by_the_coverage_rules_says_why(tmp_path):
    db = DB(tmp_path / "t.db")
    rid = _run(db, 0)
    eid = db.insert("entities", {"kind": "company", "key": "company:ACME", "name": "Acme Corp", "symbol": "ACME"})
    db.insert("theses", {"fingerprint": "t1", "symbol": "ACME", "project_id": 1, "status": "active", "stance": "long"})
    for pid, slug in ((1, "widget-research"), (2, "home-automation"), (3, "news-digest")):
        db.insert("projects", {"id": pid, "slug": slug, "name": slug})
    db.insert("project_entities", {"project_id": 1, "entity_id": eid, "salience": 0.6, "documents": 5, "mentions": 30})
    db.insert("project_entities", {"project_id": 2, "entity_id": eid, "salience": 0.1, "documents": 1, "mentions": 2})
    db.insert("documents", {"id": 9, "source_id": 1, "project_id": 3, "path": "reports/digest.md", "doc_type": "automated_report",
                            "status": "active"})
    db.insert("mentions", {"entity_id": eid, "chunk_id": 1, "document_id": 9, "count": 12})
    for key in ("conn:1:2:ACME", "conn:1:3:ACME"):
        db.insert("alerts", {"dedupe_key": key, "kind": "connection", "basis": "speculative_connection", "severity": "info",
                             "title": key, "detail": "Both projects cover ACME.", "status": "new", "created_at": "x",
                             "updated_at": "x", "run_id": rid})
    A.consolidate_backlog(db)
    a = {r["dedupe_key"]: r for r in db.all("SELECT dedupe_key, status, detail FROM alerts")}
    assert a["conn:1:2:ACME"]["status"] == "resolved"
    assert "home-automation names ACME only 2 times: a passing mention, not coverage" in a["conn:1:2:ACME"]["detail"]
    assert a["conn:1:3:ACME"]["status"] == "resolved"
    assert "news-digest's mentions of ACME come from reports drafted by a language model" in a["conn:1:3:ACME"]["detail"]


def test_a_transient_github_failure_is_retried(monkeypatch):
    from types import SimpleNamespace

    from quant_terminal.connectors import github as GH
    calls = []

    def fake_run(args, timeout=180, cwd=None):
        calls.append(args)
        if len(calls) == 1:
            return SimpleNamespace(returncode=1, stdout="", stderr="HTTP 504: Gateway Timeout (https://api.github.com/graphql)")
        return SimpleNamespace(returncode=0, stdout='[{"name": "widget-lab", "url": "https://example.org/widget-lab", '
                                                    '"nameWithOwner": "someone/widget-lab", "visibility": "PUBLIC"}]', stderr="")
    monkeypatch.setattr(GH, "_run", fake_run)
    repos = GH._list_gh("someone", waits=(0, 0))
    assert len(calls) == 2 and [r.name for r in repos] == ["widget-lab"]
    calls.clear()
    monkeypatch.setattr(GH, "_run", lambda args, timeout=180, cwd=None: calls.append(args) or SimpleNamespace(
        returncode=1, stdout="", stderr="gh: Not Found (HTTP 404)"))
    try:
        GH._list_gh("someone", waits=(0, 0))
    except RuntimeError:
        pass
    assert len(calls) == 1                                  # a permanent error is not retried


def test_signal_tables_share_one_notice(tmp_path):
    db = DB(tmp_path / "t.db")
    rid = _run(db, 0)
    db.insert("projects", {"id": 1, "slug": "forensics-screen", "name": "forensics-screen"})
    for k in ("a.csv", "b.csv"):
        db.insert("signal_sources", {"key": f"local:x:{k}", "project_id": 1, "path": k, "status": "proposed", "confidence": 0.6})
    assert A._signal_proposals(db, rid) == 1
    assert A._signal_proposals(db, rid) == 0                          # same tables: updated in place
    db.execute("UPDATE alerts SET status='dismissed' WHERE dedupe_key='sys:signals'")
    assert A._signal_proposals(db, rid) == 0                          # the dismissal stands ...
    db.insert("signal_sources", {"key": "local:x:c.csv", "project_id": 1, "path": "c.csv", "status": "proposed", "confidence": None})
    assert A._signal_proposals(db, rid) == 1                          # ... until a table appears that it did not list
    a = db.one("SELECT * FROM alerts WHERE dedupe_key='sys:signals'")
    assert a["status"] == "new" and a["title"].startswith("3 signal tables") and "c.csv (?)" in a["detail"]
    db.execute("UPDATE signal_sources SET status='active'")
    A._signal_proposals(db, rid)                                      # nothing awaits activation: closes by itself
    assert db.scalar("SELECT status FROM alerts WHERE dedupe_key='sys:signals'") == "resolved"
    db.execute("UPDATE signal_sources SET status='proposed' WHERE path='a.csv'")
    assert A._signal_proposals(db, rid) == 1                          # proposed again: news again
    assert db.scalar("SELECT COUNT(*) FROM alerts") == 1


def test_closed_positions_are_not_holdings(tmp_path):
    db = DB(tmp_path / "t.db")
    pid = db.insert("portfolios", {"key": "book", "name": "book", "kind": "game"})
    rows = [("NVDA", "buy", 10), ("NVDA", "sell", -10), ("AMD", "sell", -5), ("UBER", "buy", 3), (None, "deposit", None)]
    for i, (sym, kind, q) in enumerate(rows):
        db.insert("transactions", {"fingerprint": str(i), "portfolio_id": pid, "date": "2026-12-01", "kind": kind, "symbol": sym, "qty": q})
    assert sorted(h["symbol"] for _, h in A._holdings(db)) == ["AMD", "UBER"]    # NVDA was sold; the AMD short is open


def _model_alert(db, rid, key, kind, detail, created, theses=(), status="new"):
    path = key.split(":")[2]
    return db.insert("alerts", {"dedupe_key": key, "kind": kind, "basis": "actual_update", "severity": "notice",
                                "title": f"Model outputs changed: {path}", "detail": detail, "status": status,
                                "evidence": json.dumps([{"kind": "model", "path": path}] + [{"kind": "thesis", "id": t} for t in theses]),
                                "created_at": created, "updated_at": created, "run_id": rid})


def test_model_alerts_on_replaced_calls_or_misread_figures_close_and_say_why(tmp_path):
    db = DB(tmp_path / "t.db")
    rid = _run(db, 0)

    def call(fp, sym, target, status):
        return db.insert("theses", {"fingerprint": fp, "symbol": sym, "project_id": 3, "status": status, "stance": "long",
                                    "rating": "BUY", "target_price": target})
    widg_old, gadg_old = call("w1", "WIDG", 52.2, "superseded"), call("g1", "GADG", 30.0, "superseded")
    call("w2", "WIDG", 58.0, "active")
    call("g2", "GADG", 30.0, "active")                     # the same call recorded again from a newer document
    models = {"models/WIDG_v2.xlsx": ([("value_per_share", 41.0)], "2026-12-01T10:00:00+00:00"),
              "models/WIDG_thesis.xlsx": ([("bear_value", 11.5), ("value_per_share", 33.4), ("upside", 0.21)],
                                          "2026-11-26T04:00:00+00:00"),
              "models/GADG_model.xlsx": ([("price_target", 29.5)], "2026-12-01T00:00:00+00:00"),
              "models/WIDG_wacc.xlsx": ([("wacc", 0.0935)], "2026-11-24T04:00:00+00:00"),
              "models/WIDG_cases.xlsx": ([("bear_value", 0.0)], "2026-12-05T00:00:00+00:00")}
    for path, (outs, modified) in models.items():
        db.insert("financial_models", {"project_id": 3, "path": path, "modified": modified,
                                       "outputs": json.dumps([{"key": k, "value": v} for k, v in outs])})

    def states(t):
        return f". Thesis 'memo' states ${t:g}; the model now gives $41 (-21.5%). The published memo may be outdated."
    dismissed = _model_alert(db, rid, "model:3:models/WIDG_v2.xlsx:gggggggggg", "stale_thesis",
                             "Changed outputs: value_per_share: 44 -> 45" + states(52.2), "2026-11-18T05:00:00+00:00", [widg_old],
                             status="dismissed")
    replaced = _model_alert(db, rid, "model:3:models/WIDG_v2.xlsx:aaaaaaaaaa", "stale_thesis",
                            "Changed outputs: value_per_share: 45 -> 41" + states(52.2), "2026-12-03T05:10:00+00:00", [widg_old])
    misread = _model_alert(db, rid, "model:3:models/WIDG_thesis.xlsx:bbbbbbbbbb", "model_change",
                           "Changed outputs: bear_value: 19.6 -> 11.5; value_per_share: 19.6 -> 11.5; upside: 0.24 -> -0.47",
                           "2026-11-26T05:10:00+00:00")
    same_call = _model_alert(db, rid, "model:3:models/GADG_model.xlsx:cccccccccc", "stale_thesis",
                             "Changed outputs: price_target: 31 -> 29.5" + states(30), "2026-12-02T00:00:00+00:00", [gadg_old])
    right = _model_alert(db, rid, "model:3:models/WIDG_wacc.xlsx:dddddddddd", "model_change",
                         "Changed outputs: wacc: 0.0912 -> 0.0935", "2026-11-24T05:10:00+00:00")
    earlier = _model_alert(db, rid, "model:3:models/WIDG_cases.xlsx:eeeeeeeeee", "model_change",
                           "Changed outputs: bear_value: 6.1 -> 4.4", "2026-11-25T05:10:00+00:00")      # a later alert follows
    edited = _model_alert(db, rid, "model:3:models/WIDG_cases.xlsx:ffffffffff", "model_change",
                          "Changed outputs: bear_value: 4.4 -> 2.2", "2026-11-25T17:10:00+00:00")       # the file changed since
    page = db.insert("alerts", {"dedupe_key": "thesisv:/research/widget-memo/:58:long", "kind": "thesis_changed",
                                "basis": "actual_update", "severity": "notice", "title": "WIDG thesis document changed ()",
                                "detail": "d", "status": "new", "created_at": "x", "updated_at": "x", "run_id": rid,
                                "evidence": json.dumps([{"kind": "document", "path": "/research/widget-memo/"}])})
    assert A.consolidate_backlog(db) == 2
    a = {r["id"]: r for r in db.all("SELECT * FROM alerts")}
    assert a[replaced]["status"] == "resolved" and a[replaced]["detail"].endswith(
        "outdated. Resolved: The calls it compared the model with ($52.2) have since been replaced; the current WIDG call is BUY $58.")
    assert a[misread]["status"] == "resolved" and a[misread]["detail"].endswith(
        "-0.47. Resolved: An earlier version of the workbook reader took some of its figures from other cells; the file, "
        "unchanged since, reads value_per_share 33.4 where the alert said 11.5, upside 0.21 where the alert said -0.47.")
    assert [a[i]["status"] for i in (same_call, right, earlier, edited, dismissed)] == ["new"] * 4 + ["dismissed"]
    assert a[page]["title"] == "WIDG thesis document changed (widget-memo)"
    audit = json.loads(db.scalar("SELECT detail FROM audit_log WHERE action='alerts.consolidate'"))
    assert audit["outdated_model_alerts"] == 2 and audit["retitled"] == 1


class _Ctx:
    def __init__(self, db, rid):
        self.db, self.run_id, self.stats, self.settings = db, rid, {}, _Settings()


def test_an_older_version_of_a_model_is_not_compared_with_the_current_call(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "public_build", lambda owner, **k: None)
    db = DB(tmp_path / "t.db")
    _run(db, 0)
    rid = _run(db, 1)
    db.set_meta("alert_rules", A.ALERT_RULES)
    memo = db.insert("documents", {"source_id": 1, "project_id": 3, "path": "/research/widget-memo/", "title": "Widget memo",
                                   "status": "active"})
    old_call = db.insert("theses", {"fingerprint": "w0", "symbol": "WIDG", "project_id": 3, "document_id": memo,
                                    "status": "superseded", "stance": "long", "rating": "BUY", "target_price": 49.0})
    db.insert("theses", {"fingerprint": "w1", "symbol": "WIDG", "project_id": 3, "document_id": memo, "status": "active",
                         "stance": "long", "rating": "BUY", "target_price": 52.2})
    for path, superseded in (("models/WIDG_v1.xlsx", 1), ("models/WIDG_v2.xlsx", 0)):
        doc = db.insert("documents", {"source_id": 1, "project_id": 3, "path": path, "status": "active", "superseded": superseded})
        db.insert("financial_models", {"document_id": doc, "project_id": 3, "symbol": "WIDG", "path": path, "outputs": "[]"})
        db.insert("changes", {"run_id": rid, "source_key": "local:x", "project_id": 3, "kind": "model_outputs_changed", "path": path,
                              "detail": json.dumps({"before": [{"key": "value_per_share", "value": 45.0}],
                                                    "after": [{"key": "value_per_share", "value": 41.0}]})})
    db.insert("changes", {"run_id": rid, "source_key": "web:example.org", "project_id": 3, "kind": "thesis_version",
                          "path": "/research/widget-memo/",
                          "detail": json.dumps({"previous": [old_call], "symbol": "WIDG", "target": 52.2, "stance": "long"})})
    A.run(_Ctx(db, rid))
    old = db.one("SELECT * FROM alerts WHERE dedupe_key LIKE 'model:3:models/WIDG_v1.xlsx:%'")
    new = db.one("SELECT * FROM alerts WHERE dedupe_key LIKE 'model:3:models/WIDG_v2.xlsx:%'")
    assert old["kind"] == "model_change" and "older version of the model" in old["detail"] and "states $" not in old["detail"]
    assert old["title"] == "Model outputs changed: WIDG_v1.xlsx"
    assert new["kind"] == "stale_thesis" and "states $52.2" in new["detail"]
    assert db.scalar("SELECT title FROM alerts WHERE kind='thesis_changed'") == "WIDG thesis document changed (widget-memo)"
