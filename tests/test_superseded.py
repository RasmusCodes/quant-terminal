from quant_terminal.db import DB
from quant_terminal.ingest import refresh_superseded
from quant_terminal.sync import refresh_thesis_status
from quant_terminal.util import in_superseded_folder, superseded_by_version


def test_explicit_newer_versions_replace_older_ones():
    docs = [("v5/memo/ACME_Memo_v5.md", "memo"), ("v6/memo/ACME_Memo_v6.md", "memo"), ("v7/brief/ACME_Brief_v7.pdf", "memo"),
            ("MODEL_REPORT_v6.md", "report"), ("MODEL_REPORT_v7.md", "report"), ("ACME_model_report_v6.docx", "report"),
            ("V5_REPORT.md", "report"), ("README.md", "readme"),
            ("pitch/ACME_pitch.docx", "memo"), ("pitch/drafts/ACME_pitch_draft1.pdf", "memo"), ("pitch/drafts/ACME_pitch_draft2.pdf", "memo"),
            ("paper/drafts/results.md", "paper"), ("render/v6/Thesis.pdf", "memo"), ("render/Thesis.pdf", "memo")]
    old = superseded_by_version(docs)
    assert old == {"v5/memo/ACME_Memo_v5.md", "v6/memo/ACME_Memo_v6.md", "MODEL_REPORT_v6.md",
                   "pitch/drafts/ACME_pitch_draft1.pdf", "pitch/drafts/ACME_pitch_draft2.pdf"}
    # nothing without an explicit version or a finished document next to the drafts is guessed at
    assert superseded_by_version([("v1/readme.md", "readme"), ("notes_v2.md", "doc"), ("drafts/paper.md", "paper"),
                                  ("README.md", "readme")]) == set()


def _thesis(db, fp, doc, stance, rating, target, date, method="text"):
    return db.insert("theses", {"fingerprint": fp, "symbol": "ACME", "project_id": 1, "document_id": doc, "stance": stance,
                                "rating": rating, "target_price": target, "thesis_date": date, "method": method, "status": "active"})


def test_one_current_call_per_project_and_changes_are_reported(tmp_path):
    db = DB(tmp_path / "t.db")
    sid = db.insert("sources", {"kind": "local", "key": "local:acme", "name": "acme"})
    doc = lambda path, sup=0: db.insert("documents", {"source_id": sid, "project_id": 1, "path": path, "status": "active", "superseded": sup})
    pitch = _thesis(db, "a", doc("pitch/ACME_pitch.docx"), "neutral", "HOLD", 26.05, "2026-11-30")
    report = _thesis(db, "b", doc("MODEL_REPORT_v7.md"), "short", "SELL", 18.40, "2026-12-05")
    readme = _thesis(db, "c", doc("README.md"), "short", "SELL", 18.40, "2026-12-04")
    audit = _thesis(db, "d", doc("AUDIT_NOTES.md"), "short", "SELL", 15.00, "2026-12-05")
    assert refresh_thesis_status(db) == []                 # the first run only records the current calls
    st = {r["id"]: r["status"] for r in db.all("SELECT id, status FROM theses")}
    assert st == {pitch: "superseded", report: "active", readme: "active", audit: "superseded"}
    # a newer document with a different call moves the current call, and the move is reported
    v8 = _thesis(db, "e", doc("MODEL_REPORT_v8.md"), "neutral", "HOLD", 23.70, "2026-12-20")
    moves = refresh_thesis_status(db)
    assert [(m["from"]["id"], m["to"]["id"]) for m in moves] == [(report, v8)]
    assert db.scalar("SELECT COUNT(*) FROM theses WHERE status='active'") == 1
    assert refresh_thesis_status(db) == []                 # nothing new: nothing reported again


def test_a_call_that_comes_back_unchanged_after_a_gap_is_not_news(tmp_path):
    db = DB(tmp_path / "t.db")
    sid = db.insert("sources", {"kind": "website", "key": "web:example.org", "name": "example.org"})
    page = db.insert("documents", {"source_id": sid, "project_id": 1, "path": "/research/acme/", "status": "active", "superseded": 0})
    sell = _thesis(db, "a", page, "short", "SELL", 18.40, "2026-10-04", method="structured")
    refresh_thesis_status(db)                                              # first run: records SELL $18.40
    db.execute("UPDATE theses SET status='removed' WHERE id=?", (sell,))  # the page could not be read: no call stated
    assert refresh_thesis_status(db) == []
    db.execute("UPDATE theses SET status='active' WHERE id=?", (sell,))   # read again: the same call
    assert refresh_thesis_status(db) == []                                 # not reported as a new call
    db.execute("UPDATE theses SET status='removed' WHERE id=?", (sell,))
    refresh_thesis_status(db)
    hold = _thesis(db, "b", page, "neutral", "HOLD", 21.00, "2026-12-01", method="structured")  # back with another call
    moves = refresh_thesis_status(db)
    assert [(m["from"]["id"], m["from"]["stance"], m["to"]["id"]) for m in moves] == [(sell, "short", hold)]


def test_an_older_version_stating_nearly_the_same_call_is_not_a_source_of_it(tmp_path):
    db = DB(tmp_path / "t.db")
    sid = db.insert("sources", {"kind": "local", "key": "local:gadg", "name": "gadg"})
    doc = lambda path: db.insert("documents", {"source_id": sid, "project_id": 1, "path": path, "status": "active", "superseded": 0})
    memo6 = _thesis(db, "a", doc("GADG_Memo_v6.pdf"), "long", "BUY", 112.30, "2026-11-30")
    brief7 = _thesis(db, "b", doc("GADG_Brief_v7.pdf"), "long", "BUY", 112.40, "2026-12-01")
    page = _thesis(db, "c", doc("/research/gadget-memo/"), "long", "BUY", 112.40, "2026-12-01", method="structured")
    notes = _thesis(db, "d", doc("notes/call.md"), "long", "BUY", 112.40, "2026-12-01")
    refresh_thesis_status(db)
    st = {r["id"]: r["status"] for r in db.all("SELECT id, status FROM theses")}
    assert st == {memo6: "superseded", brief7: "active", page: "active", notes: "active"}   # no version number: kept


def test_superseded_folder_rule():
    for old in ("archive/memo.md", "runs/_archive/a/model.pt", "data/models_v1/report.json", "x/old/y.md",
                "results/pairs_study_v1_pre_rename_fix/tables/t.csv", "out/pre-bugfix/r.json", "runs/before_fix/r.json"):
        assert in_superseded_folder(old), old
    for cur in ("results/pairs_study/tables/t.csv", "runs/hpo_ppo_spy_v2/a/model.pt", "src/prefix/notes.md",
                "notes/oldham.md", "v1/readme.md", "archive.md", "reports/old_vs_new.md"):
        assert not in_superseded_folder(cur), cur


def test_old_results_stop_counting_but_stay_in_history(tmp_path):
    db = DB(tmp_path / "t.db")
    sid = db.insert("sources", {"kind": "local", "key": "local:lab", "name": "lab"})
    old = db.insert("documents", {"source_id": sid, "path": "results/study_v1_pre_rename_fix/headline.json", "status": "active", "superseded": 0})
    new = db.insert("documents", {"source_id": sid, "path": "results/study/headline.json", "status": "active", "superseded": 0})
    db.insert("experiments", {"fingerprint": "a", "document_id": old, "name": "pairs Sharpe", "status": "active"})
    db.insert("experiments", {"fingerprint": "b", "document_id": new, "name": "pairs Sharpe", "status": "active"})
    out = refresh_superseded(db)
    assert out == {"documents_flipped": 1, "experiments_superseded": 1, "experiments_restored": 0}
    status = {r["fingerprint"]: r["status"] for r in db.all("SELECT fingerprint, status FROM experiments")}
    assert status == {"a": "superseded", "b": "active"}
    assert refresh_superseded(db) == {"documents_flipped": 0, "experiments_superseded": 0, "experiments_restored": 0}
