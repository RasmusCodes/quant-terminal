from rtshf import assistant as A
from rtshf import health as H
from rtshf.db import DB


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
