"""Research assistant: after every sync, look at what actually changed and point out connections, affected theses,
stale numbers, decaying strategies and gaps.

Each alert has a basis:
  actual_update            something verifiably changed (a file, a model output, a metric, a new repository)
  speculative_connection   a link inferred from shared companies/themes/terms; worth a look, not a fact
  gap                      something missing (a holding with no research, a thesis with no model, ...)
  system                   integration health
The assistant only writes alerts. It never edits a thesis, a model or a document.
"""
from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict

from .db import DB
from .util import dumps, loads, now_iso, sha1

DECAY_TERMS = re.compile(r"(decay\w*|flat since|stopped working|no longer (?:works|earns|pays)|lost [\d.]+%|post-publication|"
                         r"regime (?:change|shift)|edge (?:has )?(?:faded|disappeared|gone)|~?0 (?:net|alpha)|earns nothing|"
                         r"did not survive|fails out-of-sample|failed out-of-sample)", re.I)


ALERT_RULES = "2026-12-17.1"     # version of the rules below; the backlog is consolidated once when it changes
CONN_PER_RUN = 8                  # new speculative-connection alerts per sync, strongest first
CONN_MIN_SALIENCE = 0.2           # both projects must cover the company, not just name it in passing


def _alert(db: DB, run_id: int, key: str, kind: str, basis: str, severity: str, title: str, detail: str,
           evidence: list | None = None, subjects: dict | None = None, reopen: bool = False) -> bool:
    """Create or update the alert with this key. The user's status (seen/dismissed/resolved) is kept, except that with
    reopen=True a resolved alert, or a seen one whose content changed, becomes new again. Dismissed stays dismissed."""
    prev = db.one("SELECT id, status, detail FROM alerts WHERE dedupe_key=?", (key,))
    row = {"dedupe_key": key, "kind": kind, "basis": basis, "severity": severity, "title": title[:300], "detail": detail[:4000],
           "evidence": dumps(evidence or []), "subjects": dumps(subjects or {}), "updated_at": now_iso(), "run_id": run_id}
    if prev:
        again = reopen and (prev["status"] == "resolved" or (prev["status"] == "seen" and prev["detail"] != row["detail"]))
        if again:
            row["status"] = "new"
        db.update("alerts", prev["id"], row)
        return again
    row.update(created_at=now_iso(), status="new")
    db.insert("alerts", row)
    return True


def _focus_symbols(db: DB) -> set[str]:
    """Companies that matter for alerts: an active call, or a current holding."""
    syms = {r[0] for r in db.all("SELECT DISTINCT symbol FROM theses WHERE status='active' AND symbol IS NOT NULL")}
    return syms | {h["symbol"] for _, h in _holdings(db)}


def _holdings(db: DB) -> list[tuple]:
    out = []
    for p in db.all("SELECT * FROM portfolios"):
        hs = (loads(p["meta"], {}) or {}).get("holdings") or []
        if not hs:              # open positions from the transactions (signed quantities; closed positions drop out)
            hs = [{"symbol": r[0], "weight": None} for r in db.all(
                "SELECT symbol FROM transactions WHERE portfolio_id=? AND symbol IS NOT NULL AND kind IN ('buy','sell') "
                "GROUP BY symbol HAVING ABS(SUM(COALESCE(qty, 0))) > 1e-9", (p["id"],))]
        out += [(p, h) for h in hs if h.get("symbol")]
    return out


def _covers(db: DB, pid: int, sym: str) -> float:
    """How much of the project is about the company (project_entities salience, 0 when it is not mentioned)."""
    return db.scalar("""SELECT pe.salience FROM project_entities pe JOIN entities e ON e.id=pe.entity_id
                        WHERE pe.project_id=? AND e.key=?""", (pid, f"company:{sym}"), 0.0) or 0.0


def _about(slug: str, sym: str, salience: float) -> bool:
    """The project is plainly about the company: its name carries the ticker, or the company is its main subject."""
    return sym.lower() in re.split(r"[-_.]", (slug or "").lower()) or salience >= 0.5


def _worth_connecting(db: DB, a: int, b: int, sym: str, slugs: dict) -> bool:
    """A connection is worth pointing out when both projects really cover the company (not a passing mention in one)
    and they are not both plainly about it (then the link is already known, e.g. two folders of the same research)."""
    sa, sb = _covers(db, a, sym), _covers(db, b, sym)
    if min(sa, sb) < CONN_MIN_SALIENCE or a not in slugs or b not in slugs:
        return False
    return not (_about(slugs[a], sym, sa) and _about(slugs[b], sym, sb))


def _conn_close_reason(db: DB, a: int, b: int, sym: str, slugs: dict, focus) -> str:
    """Why a connection alert no longer meets the rules, in words for its detail."""
    from .sync import PASSING_MENTIONS                  # sync imports this module
    if sym not in focus:
        return f"Resolved: {sym} no longer has an active call or a holding."
    if a not in slugs or b not in slugs:
        return "Resolved: one of the two projects is no longer in the registry."
    eid = db.scalar("SELECT id FROM entities WHERE key=?", (f"company:{sym}",))
    for pid in (a, b):
        cover = _covers(db, pid, sym)
        if cover >= CONN_MIN_SALIENCE:
            continue
        n = db.scalar("SELECT mentions FROM project_entities WHERE project_id=? AND entity_id=?", (pid, eid), 0) or 0
        auto = db.scalar("""SELECT COALESCE(SUM(m.count), 0) FROM mentions m JOIN documents d ON d.id=m.document_id
                            WHERE d.project_id=? AND m.entity_id=? AND d.doc_type='automated_report' AND d.status='active'""",
                         (pid, eid), 0) or 0
        if auto > n:
            return (f"Resolved: {slugs[pid]}'s mentions of {sym} come from reports drafted by a language model, which are "
                    "not research.")
        if n < PASSING_MENTIONS:
            return f"Resolved: {slugs[pid]} names {sym} only {n} time{'' if n == 1 else 's'}: a passing mention, not coverage."
        return f"Resolved: {sym} is a minor subject of {slugs[pid]} (salience {cover:.2f}), too little to link the projects."
    return f"Resolved: both projects are plainly about {sym}, so the link is already known."


def run(ctx) -> dict:
    db: DB = ctx.db
    rid = ctx.run_id
    counts = defaultdict(int)
    changes = db.all("SELECT * FROM changes WHERE run_id=?", (rid,))
    by_project = defaultdict(list)
    for c in changes:
        if c["project_id"]:
            by_project[c["project_id"]].append(c)
    first_run = db.scalar("SELECT COUNT(*) FROM sync_runs WHERE status IN ('ok','partial') AND id < ?", (rid,), 0) == 0
    proj = {r["id"]: r for r in db.all("SELECT * FROM projects")}
    if db.get_meta("alert_rules") != ALERT_RULES:
        ctx.stats["alerts_consolidated"] = consolidate_backlog(db)     # resolved duplicates, not new alerts
        db.set_meta("alert_rules", ALERT_RULES)
    focus = _focus_symbols(db)

    # 1. new repositories / folders -------------------------------------------------------------
    for c in changes:
        if c["kind"] != "new_source" or first_run:
            continue
        src = db.one("SELECT * FROM sources WHERE key=?", (c["source_key"],))
        if not src or not src["project_id"]:
            continue
        if _joined_known_project(db, src):
            continue                    # e.g. a private backup repository of a folder the terminal already knows
        p = proj.get(src["project_id"])
        related = _related(db, src["project_id"])
        detail = (f"{src['kind'].title()} source {src['name']} appeared and was indexed automatically "
                  f"(category: {p['category'] if p else '?'}, visibility: {src['visibility']}).")
        if related:
            detail += " Possibly related (shared companies/themes, speculative): " + "; ".join(
                f"{r['slug']} ({', '.join(r['shared'][:4])})" for r in related[:5])
        counts["new"] += _alert(db, rid, f"new:{c['source_key']}", "new_project", "actual_update", "notice",
                                f"New project discovered: {src['name']}", detail,
                                [{"kind": "source", "key": c["source_key"], "url": src["url"]}] + [{"kind": "project", "slug": r["slug"]} for r in related[:5]],
                                {"project_id": src["project_id"]})

    # 2. content updates -> connections and thesis impact ------------------------------------------
    for pid, chs in by_project.items():
        p = proj.get(pid)
        if not p or p["relevance"] not in ("investment",) or first_run:
            continue
        doc_changes = [c for c in chs if c["kind"] in ("new_doc", "changed_doc", "new_page", "changed_page", "changed_result",
                                                       "model_outputs_changed", "new_commits", "updated")]
        # a report drafted by a language model is not research: a change in one says nothing about a call, and neither
        # does the folder-level 'updated' note that came with it
        auto = _automated_paths(db, pid, [c["path"] for c in doc_changes if c["path"]])
        if auto:
            doc_changes = [c for c in doc_changes if c["path"] and c["path"] not in auto]
        if not doc_changes:
            continue
        paths = sorted({c["path"] for c in doc_changes if c["path"]})[:12]
        companies = _changed_companies(db, pid, paths)
        # thesis impact: the current call on these companies in this or other projects. One open alert per changed
        # project and call (several documents stating the same call count once); a later change updates it and, if it
        # was already seen or resolved, brings it back as new.
        calls: dict = {}
        for t in db.all(f"""SELECT t.*, p.slug, d.title AS doc_title, d.url, d.path FROM theses t
                            LEFT JOIN projects p ON p.id=t.project_id LEFT JOIN documents d ON d.id=t.document_id
                            WHERE t.status='active' AND t.symbol IN ({','.join('?' * len(companies)) or "''"})""", list(companies)):
            k = (t["project_id"], t["symbol"])
            best = calls.get(k)
            if best is None or (t["method"] == "structured", bool(t["target_price"]), t["id"]) > \
                    (best["method"] == "structured", bool(best["target_price"]), best["id"]):
                calls[k] = t
        terms = _terms_of_changes(db, pid, paths) if calls else set()
        for (tproj, sym), t in calls.items():
            affected = _affected_items(t, terms)
            same = tproj == pid
            title = (f"{p['name']} changed: {sym} call ({t['rating']}"
                     + (f", target ${t['target_price']:g}" if t["target_price"] else "") + f") may be affected")
            detail = (f"{len(doc_changes)} change(s) in {p['name']} touch {sym} "
                      f"({', '.join(paths[:5])}{'…' if len(paths) > 5 else ''}). "
                      + ("The call is in the same project." if same else f"The call is in {t['slug']}.")
                      + (" Assumptions/arguments sharing terms with the changed content (speculative mapping): "
                         + " | ".join(a[:160] for a in affected[:4]) if affected else " No assumption of the call shares terms with the change."))
            counts["impact"] += _alert(db, rid, f"impact:{pid}:{tproj}:{sym}", "impact", "actual_update",
                                       "warning" if affected else "notice", title, detail,
                                       [{"kind": "change", "project": p["slug"], "path": x} for x in paths[:8]] +
                                       [{"kind": "thesis", "id": t["id"], "url": t["url"], "path": t["path"]}],
                                       {"project_id": pid, "thesis_id": t["id"], "symbol": sym}, reopen=True)
        # speculative connections to other projects, only on companies that carry a call or a holding and that both
        # projects really cover, skipping pairs plainly about the same company; each pair of projects is pointed out
        # once per company, and at most CONN_PER_RUN new ones per sync
        for sym in [s for s in sorted(companies) if s in focus][:6]:
            own = _covers(db, pid, sym)
            if own < CONN_MIN_SALIENCE:
                continue
            others = [o for o in db.all("""SELECT p.id, p.slug, p.name, p.category, pe.salience FROM project_entities pe
                                           JOIN projects p ON p.id=pe.project_id JOIN entities e ON e.id=pe.entity_id
                                           WHERE e.key=? AND pe.project_id != ? AND pe.salience >= ? AND p.relevance='investment'
                                           ORDER BY pe.salience DESC LIMIT 16""", (f"company:{sym}", pid, CONN_MIN_SALIENCE))
                      if not (_about(p["slug"], sym, own) and _about(o["slug"], sym, o["salience"]))][:4]
            for o in others:
                if counts["connection"] >= CONN_PER_RUN:
                    break
                a, b = sorted((pid, o["id"]))
                counts["connection"] += _alert(
                    db, rid, f"conn:{a}:{b}:{sym}", "connection",
                    "speculative_connection", "info",
                    f"{p['name']} and {o['name']} both cover {sym}",
                    f"New or changed material in {p['name']} mentions {sym}; {o['name']} ({o['category']}) also covers it "
                    f"(salience {o['salience']:.2f}). Its data may inform this work, or the reverse. Inferred from shared "
                    f"company mentions, not from a stated link.",
                    [{"kind": "project", "slug": p["slug"]}, {"kind": "project", "slug": o["slug"]}],
                    {"project_id": pid, "other_project_id": o["id"], "symbol": sym})

    # 3. model outputs changed -> stale published numbers ------------------------------------------
    for c in changes:
        if c["kind"] != "model_outputs_changed":
            continue
        d = loads(c["detail"], {}) or {}
        before = {o["key"]: o["value"] for o in d.get("before") or []}
        after = {o["key"]: o["value"] for o in d.get("after") or []}
        moved = {k: (before.get(k), v) for k, v in after.items() if before.get(k) is not None and v is not None
                 and abs(v - before[k]) > 1e-9}
        if not moved:
            continue
        fm = db.one("SELECT * FROM financial_models WHERE project_id=? AND path=?", (c["project_id"], c["path"]))
        detail = "Changed outputs: " + "; ".join(f"{k}: {a:g} -> {b:g}" for k, (a, b) in list(moved.items())[:8])
        older = fm is not None and bool(db.scalar("SELECT superseded FROM documents WHERE id=?", (fm["document_id"],), 0))
        theses = [] if older else db.all(
            "SELECT t.*, d.title AS doc_title, d.url FROM theses t LEFT JOIN documents d ON d.id=t.document_id "
            "WHERE t.status='active' AND (t.project_id=? OR (t.symbol IS NOT NULL AND t.symbol=?))",
            (c["project_id"], fm["symbol"] if fm else None))
        if older:
            detail += ". This is an older version of the model (a newer file replaces it), so it is not compared with the current call"
        new_val = after.get("price_target") or after.get("value_per_share")
        for t in theses:
            if new_val and t["target_price"] and abs(new_val / t["target_price"] - 1) > 0.02:
                detail += (f". Thesis '{t['doc_title']}' states ${t['target_price']:g}; the model now gives ${new_val:g} "
                           f"({(new_val / t['target_price'] - 1) * 100:+.1f}%). The published memo may be outdated.")
        counts["model"] += _alert(db, rid, f"model:{c['project_id']}:{c['path']}:{sha1(dumps(after))[:10]}", "stale_thesis" if theses else "model_change",
                                  "actual_update", "warning" if theses else "notice",
                                  f"Model outputs changed: {_file_name(c['path'])}", detail,
                                  [{"kind": "model", "path": c["path"], "project_id": c["project_id"]}] +
                                  [{"kind": "thesis", "id": t["id"], "url": t["url"]} for t in theses],
                                  {"project_id": c["project_id"]})

    # 4. thesis versions ---------------------------------------------------------------------------
    for c in changes:
        if c["kind"] != "thesis_version" or first_run:
            continue
        d = loads(c["detail"], {}) or {}
        if not d.get("previous"):
            continue
        old = db.one("SELECT rating, target_price FROM theses WHERE id=?", (d["previous"][0],))
        counts["thesis"] += _alert(db, rid, f"thesisv:{c['path']}:{d.get('target')}:{d.get('stance')}", "thesis_changed", "actual_update",
                                   "notice", f"{d.get('symbol')} thesis document changed ({_file_name(c['path'])})",
                                   f"Previous: {old['rating'] if old else '?'} {('$%g' % old['target_price']) if old and old['target_price'] else ''}; "
                                   f"now: {d.get('stance')} {('$%g' % d['target']) if d.get('target') else ''}. Recorded as a new version; "
                                   "the old one is kept as superseded.",
                                   [{"kind": "document", "path": c["path"]}], {"symbol": d.get("symbol")})

    # 4b. the current call of a project moved (a newer document or version, or the newest one was removed) --------
    def _desc(x: dict) -> str:
        return (f"{x.get('rating') or x.get('stance')}" + (f" ${x['target']:g}" if x.get("target") else "")
                + f" ({x.get('path') or '?'}, {str(x.get('date') or '')[:10] or 'undated'})")
    for c in changes:
        if c["kind"] != "current_call" or first_run:
            continue
        d = loads(c["detail"], {}) or {}
        new, old = d.get("to") or {}, d.get("from")
        p = proj.get(c["project_id"])
        pname = p["name"] if p else "?"
        flipped = bool(old) and old.get("stance") != new.get("stance")
        counts["thesis"] += _alert(
            db, rid, f"call:{c['project_id']}:{d.get('symbol')}:{new.get('id')}", "thesis_changed", "actual_update",
            "warning" if flipped else "notice",
            f"{d.get('symbol')}: current call in {pname} is now {new.get('rating') or new.get('stance')}"
            + (f" ${new['target']:g}" if new.get("target") else ""),
            (f"Previous call: {_desc(old)}. " if old else "No earlier call on this company in this project. ")
            + f"Now: {_desc(new)}. Taken from the newest document as written; nothing was edited, and the earlier "
              "version stays in the history as superseded.",
            [{"kind": "thesis", "id": new.get("id"), "path": new.get("path")}]
            + ([{"kind": "thesis", "id": old.get("id"), "path": old.get("path")}] if old else []),
            {"project_id": c["project_id"], "symbol": d.get("symbol"), "thesis_id": new.get("id")})

    # 5. strategy decay: metrics that fell, and decay statements in research -----------------------
    for c in changes:
        if c["kind"] != "experiment_metrics_changed":
            continue
        d = loads(c["detail"], {}) or {}
        b, a = d.get("before") or {}, d.get("after") or {}
        drops, sig = [], []
        for m in ("sharpe", "alpha", "ic", "t_stat", "ann_return", "hit_rate"):
            if m in b and m in a and b[m] is not None and a[m] is not None and a[m] < b[m] - max(0.3 * abs(b[m]), 0.1):
                drops.append(f"{m} {b[m]:g} -> {a[m]:g}")
                sig.append((m, b[m], a[m]))
        if not drops:
            continue
        related = _related(db, c["project_id"])
        # keyed by project and the (rounded) numbers: the same result written to two files (a CSV and a report table) is one alert
        counts["decay"] += _alert(db, rid, f"decay:{c['project_id']}:{_drop_signature(sig)}", "strategy_decay", "actual_update",
                                  "warning", f"Weaker results: {d.get('name', c['path'])[:120]}",
                                  "Metrics fell between syncs: " + ", ".join(drops) + ". Projects that share companies/themes "
                                  "(possibly affected, speculative): " + (", ".join(r["slug"] for r in related[:6]) or "none found"),
                                  [{"kind": "experiment", "path": c["path"]}] + [{"kind": "project", "slug": r["slug"]} for r in related[:6]],
                                  {"project_id": c["project_id"]})
    run_start = db.scalar("SELECT started_at FROM sync_runs WHERE id=?", (rid,))
    for f in db.all("""SELECT f.id, f.text, f.project_id, f.document_id, f.first_seen, f.line, p.slug, p.name, d.path, d.url
                       FROM findings f JOIN projects p ON p.id=f.project_id JOIN documents d ON d.id=f.document_id
                       WHERE f.status='active' AND p.relevance='investment' AND p.category IN ('quant_trading','derivatives','alt_data')
                       AND f.polarity < 0""" ):
        if not DECAY_TERMS.search(f["text"]):
            continue
        is_new = (f["first_seen"] or "") >= (run_start or "")
        if not is_new and not first_run:
            continue
        if not first_run and _said_before(db, f):
            continue                    # the same statement was already in the project (another document): not new evidence
        related = _related(db, f["project_id"])
        basis = "baseline" if first_run else "actual_update"
        counts["decay_text"] += _alert(db, rid, f"decaytext:{f['id']}", "strategy_decay", basis, "info" if first_run else "notice",
                                       f"Decay/regime evidence in {f['name']}" + (" (existing research)" if first_run else " (new)"),
                                       f"\"{f['text'][:400]}\" — related projects that may share the exposure (speculative): "
                                       + (", ".join(r["slug"] for r in related[:5]) or "none found"),
                                       [{"kind": "finding", "id": f["id"], "path": f["path"], "url": f["url"], "line": f["line"]}],
                                       {"project_id": f["project_id"]})

    _close_orphaned_impacts(db)
    # 6. gaps --------------------------------------------------------------------------------------
    counts["gaps"] += _gaps(db, rid)
    # 7. integration health ------------------------------------------------------------------------
    counts["system"] += _system(db, rid, ctx.settings)
    db.commit()
    ctx.stats["alerts_new"] = sum(counts.values())
    return dict(counts)


# ----------------------------------------------------------------------------------------- helpers
def _joined_known_project(db: DB, src) -> bool:
    """The new source belongs to a project the terminal already knew through an older source."""
    return bool(db.scalar("SELECT COUNT(*) FROM sources WHERE project_id=? AND id != ? AND COALESCE(first_seen, '') < ?",
                          (src["project_id"], src["id"], src["first_seen"] or now_iso()), 0))


def consolidate_backlog(db: DB) -> int:
    """Apply the current alert rules to alerts raised under older ones; nothing is deleted.
      - connection alerts: one per pair of projects and company (they used to repeat every month, once per direction),
        only on companies with an active call or a holding, and only where both projects really cover the company
        and are not both plainly about it (a company named fewer than three times in a project, or named only in
        reports drafted by a language model, is not covered); a connection closed for that says why;
      - impact alerts: one per changed project and call (they used to repeat for every new set of changed files and for
        every document stating the call); one raised only by changes in reports a language model drafted closes, saying why;
      - 'new project' alerts for a source that joined a project already known (e.g. a private backup repository);
      - one notice for all signal tables awaiting activation instead of one per table;
      - weaker-results alerts: one per project and drop (the same result written to a CSV and a report table counted
        twice); decay statements: one per project and statement (the first alert on it stays);
      - 'current call' alerts that name no earlier call although the call was already on record (its thesis row is
        more than a day older than the alert): the call went missing for a while (a page that could not be read) and
        came back unchanged. The record used to forget a call that went missing, so its return looked like a new call;
      - model alerts that compared the model with calls since replaced, or whose figures an earlier workbook reader
        misread (see _resolve_outdated_model_alerts); each says why it was closed;
      - thesis-change alerts titled '... changed ()': a web page's address ends in '/', which left the name empty.
    The alert kept for a group takes the new key, so later syncs update it in place; the others are marked resolved.
    Alerts the user already set (seen/dismissed/resolved) keep that status. Logged in audit_log."""
    focus = _focus_symbols(db)
    slugs = {r["id"]: r["slug"] for r in db.all("SELECT id, slug FROM projects")}
    rows = db.all("SELECT id, dedupe_key, status, updated_at FROM alerts WHERE dedupe_key LIKE 'conn:%' OR dedupe_key LIKE 'impact:%' "
                  "OR dedupe_key LIKE 'new:%' OR dedupe_key LIKE 'sys:signal:%'")
    groups: dict = defaultdict(list)
    close: list = []
    reasons: dict = {}                                  # alert id -> why it no longer meets the rules (added to its detail)
    for r in rows:
        parts = r["dedupe_key"].split(":")
        if parts[0] == "sys":
            close.append(r)                             # replaced by the single 'sys:signals' notice
        elif parts[0] == "conn" and len(parts) >= 4:
            a, b = sorted((int(parts[1]), int(parts[2])))
            sym = parts[3]
            groups[f"conn:{a}:{b}:{sym}"].append(r)
            if sym not in focus or not _worth_connecting(db, a, b, sym, slugs):
                close.append(r)
                reasons[r["id"]] = _conn_close_reason(db, a, b, sym, slugs, focus)
        elif parts[0] == "impact" and not (len(parts) == 4 and re.fullmatch(r"[0-9a-f]{10}", parts[3])):
            continue                                    # already in the new form (impact:pid:project:SYMBOL)
        elif parts[0] == "impact":                      # old form impact:pid:thesis_id:hash
            t = db.one("SELECT project_id, symbol FROM theses WHERE id=?", (int(parts[2]),)) if parts[2].isdigit() else None
            if t and t["symbol"]:
                groups[f"impact:{parts[1]}:{t['project_id']}:{t['symbol']}"].append(r)
            else:
                close.append(r)
        elif parts[0] == "new":
            src = db.one("SELECT * FROM sources WHERE key=?", (r["dedupe_key"][len("new:"):],))
            if src and src["project_id"] and _joined_known_project(db, src):
                close.append(r)
    for r in db.all("SELECT id, dedupe_key, status, updated_at FROM alerts WHERE dedupe_key LIKE 'gap:moved:%'"):
        parts = r["dedupe_key"].split(":")              # old form gap:moved:<thesis id>:<month>
        t = db.one("SELECT project_id, symbol FROM theses WHERE id=?", (int(parts[2]),)) if len(parts) == 4 and parts[2].isdigit() else None
        if t and t["symbol"]:
            groups[f"gap:moved:{t['project_id']}:{t['symbol']}:{parts[3]}"].append(r)
    for r in db.all("SELECT id, dedupe_key, status, updated_at, detail FROM alerts WHERE dedupe_key LIKE 'decay:%'"):
        parts = r["dedupe_key"].split(":")
        m = re.search(r"Metrics fell between syncs: (.*?)\. Projects", r["detail"] or "")
        drops = [(k, float(x), float(y)) for k, x, y in DROP_RX.findall(m.group(1))] if m else []
        if len(parts) >= 2 and parts[1].isdigit() and drops:
            groups[f"decay:{parts[1]}:{_drop_signature(drops)}"].append(r)
    said: dict = defaultdict(list)
    for r in db.all("""SELECT a.id, a.dedupe_key, a.status, f.project_id, f.text FROM alerts a
                       JOIN findings f ON f.id = CAST(substr(a.dedupe_key, 11) AS INTEGER) WHERE a.dedupe_key LIKE 'decaytext:%'"""):
        said[(r["project_id"], _norm_statement(r["text"]))].append(r)
    for items in said.values():
        close += sorted(items, key=lambda r: r["id"])[1:]
    renamed = 0
    for key, items in groups.items():
        items.sort(key=lambda r: (r["updated_at"] or "", r["id"]), reverse=True)
        keep = items[0]
        if keep["dedupe_key"] != key and not db.one("SELECT 1 FROM alerts WHERE dedupe_key=?", (key,)):
            db.execute("UPDATE alerts SET dedupe_key=? WHERE id=?", (key, keep["id"]))
            renamed += 1
        close += items[1:]
    ids = sorted({r["id"] for r in close if r["status"] in ("new", "seen")})
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        db.execute(f"UPDATE alerts SET status='resolved', updated_at=? WHERE id IN ({','.join('?' * len(part))})", [now_iso()] + part)
    for i in ids:
        if i in reasons:
            db.execute("UPDATE alerts SET detail = COALESCE(detail, '') || ' ' || ? WHERE id=?", (reasons[i], i))
    retitled = 0
    for r in db.all("SELECT id, title, evidence FROM alerts WHERE kind='thesis_changed' AND title LIKE '%()'"):
        path = next((e.get("path") for e in (loads(r["evidence"], []) or []) if e.get("path")), None)
        if path and _file_name(path):           # a web page's address ends in '/', which left the name empty
            db.execute("UPDATE alerts SET title=? WHERE id=?", (r["title"][:-2] + f"({_file_name(path)})", r["id"]))
            retitled += 1
    outdated = _resolve_outdated_model_alerts(db)
    automated = _close_impacts_on_automated_reports(db)
    restored = 0
    for r in db.all("SELECT id, created_at, subjects FROM alerts WHERE dedupe_key LIKE 'call:%' AND status IN ('new','seen') "
                    "AND detail LIKE 'No earlier call%'"):
        tid = (loads(r["subjects"], {}) or {}).get("thesis_id")
        first = db.scalar("SELECT first_seen FROM theses WHERE id=?", (tid,)) if tid else None
        if first and _older_by_a_day(first, r["created_at"]):
            db.execute("UPDATE alerts SET status='resolved', updated_at=?, detail=detail || ? WHERE id=?",
                       (now_iso(), f" Resolved: this call was already on record (first seen {str(first)[:10]}); it went "
                                   "missing for a while and came back unchanged, which is not a change.", r["id"]))
            restored += 1
    db.audit("assistant", "alerts.consolidate", "alerts",
             {"rules": ALERT_RULES, "resolved": len(ids) + restored + outdated + automated, "restored_calls": restored,
              "outdated_model_alerts": outdated, "impacts_on_automated_reports": automated, "retitled": retitled,
              "kept_and_rekeyed": renamed, "groups": len(groups)})
    return len(ids) + restored + outdated + automated


MOVED_RX = re.compile(r"(\w+): (-?[\d.]+(?:e[-+]?\d+)?) -> (-?[\d.]+(?:e[-+]?\d+)?)")
STATED_RX = re.compile(r"states \$(\d[\d.]*?)(?:;|\s)")


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-4 * max(1.0, abs(a), abs(b))


def _resolve_outdated_model_alerts(db: DB) -> int:
    """Close open model alerts that no longer describe anything true, saying why in the alert:
      - a stale-call alert that compared the model with targets none of which is a current call any more (every call it
        cited was replaced since; a call re-recorded with the same target still counts as current);
      - figures the workbook reader no longer gives for the same file, unchanged since the alert and not followed by a
        later alert on it (an earlier reader took the first number in a row, e.g. the Bear case or a probability)."""
    n = 0
    for a in db.all("SELECT * FROM alerts WHERE dedupe_key LIKE 'model:%' AND status IN ('new','seen') ORDER BY id"):
        parts = a["dedupe_key"].split(":")
        if len(parts) < 4 or not parts[1].isdigit():
            continue
        pid, path = int(parts[1]), ":".join(parts[2:-1])
        reasons = []
        tids = [e["id"] for e in (loads(a["evidence"], []) or []) if e.get("kind") == "thesis" and e.get("id")]
        marks = ",".join("?" * len(tids))
        stated = [float(x) for x in STATED_RX.findall(a["detail"] or "")]
        if a["kind"] == "stale_thesis" and tids and stated and not db.scalar(
                f"SELECT COUNT(*) FROM theses WHERE status='active' AND id IN ({marks})", tids, 0):
            sym = db.scalar(f"SELECT symbol FROM theses WHERE id IN ({marks}) AND symbol IS NOT NULL", tids)
            now = db.all("SELECT DISTINCT rating, target_price FROM theses WHERE status='active' AND symbol=?", (sym,)) if sym else []
            if not any(r["target_price"] and _close(r["target_price"], s) for r in now for s in stated):
                cur = " / ".join(r["rating"] + (f" ${r['target_price']:g}" if r["target_price"] else "") for r in now if r["rating"])
                reasons.append("the calls it compared the model with ("
                               + ", ".join(f"${s:g}" for s in dict.fromkeys(stated)) + ") have since been replaced"
                               + (f"; the current {sym} call is {cur}" if cur else ""))
        fm = db.one("SELECT outputs, modified FROM financial_models WHERE project_id=? AND path=?", (pid, path))
        later = db.scalar("SELECT COUNT(*) FROM alerts WHERE dedupe_key LIKE ? AND id > ?", (f"model:{pid}:{path}:%", a["id"]), 0)
        if fm and not later and fm["modified"] and str(fm["modified"])[:19] <= str(a["created_at"])[:19]:
            now_out = {o["key"]: o["value"] for o in loads(fm["outputs"], []) or []}
            said = {k: float(b) for k, _, b in MOVED_RX.findall((a["detail"] or "").split(". Thesis")[0])}
            off = [k for k, v in said.items() if now_out.get(k) is None or not _close(now_out[k], v)]
            if off:
                reasons.append("an earlier version of the workbook reader took "
                               + ("some of its figures" if len(off) < len(said) else "its figures")
                               + " from other cells; the file, unchanged since, reads "
                               + ", ".join((f"{k} {now_out[k]:g}" if now_out.get(k) is not None else f"no {k}")
                                           + f" where the alert said {said[k]:g}" for k in off))
        if reasons:
            detail = (a["detail"] or "").rstrip()
            detail += ("" if detail.endswith(".") else ".") + " Resolved: " + " ".join(r[0].upper() + r[1:] + "." for r in reasons)
            db.execute("UPDATE alerts SET status='resolved', updated_at=?, detail=? WHERE id=?", (now_iso(), detail, a["id"]))
            n += 1
    return n


def _file_name(path: str | None) -> str:
    """The last part of a file path or page address ('/research/acme-memo/' -> 'acme-memo')."""
    p = (path or "").rstrip("/")
    return p.rsplit("/", 1)[-1] or (path or "")


def _older_by_a_day(a, b) -> bool:
    try:
        return dt.datetime.fromisoformat(str(a)[:19]) < dt.datetime.fromisoformat(str(b)[:19]) - dt.timedelta(days=1)
    except ValueError:
        return False


DROP_RX = re.compile(r"(\w+) (-?[\d.]+(?:e[-+]?\d+)?) -> (-?[\d.]+(?:e[-+]?\d+)?)")


def _drop_signature(drops: list[tuple]) -> str:
    """Metric drops (name, before, after) rounded to 3 significant digits, so one result read from files of different
    precision (-0.0957129 in a CSV, -0.0957 in a report table) gets one key."""
    return sha1(",".join(f"{m}:{x:.3g}:{y:.3g}" for m, x, y in sorted(drops)))[:10]


_LABEL = re.compile(r"^\s*(?:[-*•]\s*)?(?:(?:old|new|before|after|was|now|previous|prior|current|updated|v\d+)\s*[:\-–—]\s*)?", re.I)


def _norm_statement(text: str | None) -> str:
    """A statement without a leading old/new/before/after label, bullet, case or spacing differences."""
    return re.sub(r"\s+", " ", _LABEL.sub("", text or "")).strip().lower()


def _said_before(db: DB, f) -> bool:
    """The same statement already appeared in the project before this finding (another document, an earlier copy,
    or an old-vs-new table repeating it)."""
    key = _norm_statement(f["text"])
    return any(_norm_statement(r[0]) == key for r in db.all(
        "SELECT text FROM findings WHERE project_id=? AND id != ? AND COALESCE(first_seen, '') < ?",
        (f["project_id"], f["id"], f["first_seen"] or "")))


def _automated_paths(db: DB, pid: int, paths: list[str]) -> set[str]:
    """Those of the paths that are reports drafted by a language model in this project."""
    out: set[str] = set()
    paths = sorted(set(paths))
    for i in range(0, len(paths), 400):
        part = paths[i:i + 400]
        out |= {r[0] for r in db.all(f"""SELECT DISTINCT path FROM documents WHERE project_id=? AND doc_type='automated_report'
                                         AND path IN ({','.join('?' * len(part))})""", [pid] + part)}
    return out


def _close_impacts_on_automated_reports(db: DB) -> int:
    """Close open impact alerts raised only by changes in reports a language model drafted (they used to count as
    research), saying why."""
    n = 0
    slugs = {r["slug"]: r["id"] for r in db.all("SELECT id, slug FROM projects")}
    for a in db.all("SELECT id, detail, evidence FROM alerts WHERE kind='impact' AND status IN ('new','seen')"):
        changes = [e for e in loads(a["evidence"], []) or [] if e.get("kind") == "change" and e.get("path")]
        pid = slugs.get(changes[0].get("project")) if changes else None
        if not pid or len({e.get("project") for e in changes}) != 1:
            continue
        paths = [e["path"] for e in changes]
        if _automated_paths(db, pid, paths) != set(paths):
            continue
        detail = (a["detail"] or "").rstrip()
        detail += ("" if detail.endswith(".") else ".") + (
            " Resolved: every changed file behind it is a report drafted by a language model, which is not research; such "
            "changes no longer raise impact alerts.")
        db.execute("UPDATE alerts SET status='resolved', updated_at=?, detail=? WHERE id=?", (now_iso(), detail, a["id"]))
        n += 1
    return n


def _close_orphaned_impacts(db: DB) -> int:
    """An impact alert is about a project's current call on a company. When that project no longer states a call on it
    (its document was removed, or only superseded versions are left), the alert closes by itself, saying so."""
    n = 0
    for a in db.all("SELECT id, dedupe_key FROM alerts WHERE kind='impact' AND status IN ('new','seen')"):
        parts = a["dedupe_key"].split(":")
        if len(parts) != 4 or not parts[2].isdigit() or re.fullmatch(r"[0-9a-f]{10}", parts[3]):
            continue
        if not db.scalar("SELECT COUNT(*) FROM theses WHERE project_id=? AND symbol=? AND status='active'",
                         (int(parts[2]), parts[3]), 0):
            db.execute("UPDATE alerts SET status='resolved', updated_at=?, detail=detail || ? WHERE id=?",
                       (now_iso(), " Resolved by itself: that project no longer states a current call on this company.", a["id"]))
            n += 1
    return n


def _related(db: DB, pid: int) -> list[dict]:
    out = []
    for r in db.all("""SELECT CASE WHEN src_id=? THEN dst_id ELSE src_id END AS other, weight, evidence FROM relations
                       WHERE predicate='related_to' AND (src_id=? OR dst_id=?) ORDER BY weight DESC LIMIT 8""", (pid, pid, pid)):
        p = db.one("SELECT slug, name FROM projects WHERE id=?", (r["other"],))
        if p:
            out.append({"slug": p["slug"], "name": p["name"], "weight": r["weight"], "shared": (loads(r["evidence"], {}) or {}).get("shared", [])})
    return out


def _changed_companies(db: DB, pid: int, paths: list[str]) -> set[str]:
    syms = set()
    for path in paths:
        for r in db.all("""SELECT e.symbol, SUM(m.count) n FROM mentions m JOIN entities e ON e.id=m.entity_id JOIN documents d ON d.id=m.document_id
                           WHERE d.project_id=? AND d.path=? AND e.kind='company' GROUP BY e.id HAVING n >= 2""", (pid, path)):
            syms.add(r["symbol"])
    if not syms:   # result files carry no text: fall back to the project's main companies
        for r in db.all("""SELECT e.symbol FROM project_entities pe JOIN entities e ON e.id=pe.entity_id
                           WHERE pe.project_id=? AND e.kind='company' AND pe.salience >= 0.5""", (pid,)):
            syms.add(r["symbol"])
    return {s for s in syms if s}


def _terms_of_changes(db: DB, pid: int, paths: list[str]) -> set[str]:
    words = set()
    for path in paths[:8]:
        for r in db.all("SELECT c.heading FROM chunks c JOIN documents d ON d.id=c.document_id WHERE d.project_id=? AND d.path=? LIMIT 60",
                        (pid, path)):
            words |= {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]{3,}", r["heading"] or "")}
        words |= {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]{3,}", path)}
    return words - {"report", "notes", "data", "table", "summary", "results", "readme", "html", "csv", "json", "xlsx", "with", "from", "this"}


def _affected_items(thesis, terms: set[str]) -> list[str]:
    items = (loads(thesis["assumptions"], []) or []) + (loads(thesis["arguments"], []) or []) + (loads(thesis["risks"], []) or [])
    scored = []
    for it in items:
        toks = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]{3,}", it)}
        n = len(toks & terms)
        if n >= 2:
            scored.append((n, it))
    return [it for _, it in sorted(scored, key=lambda x: -x[0])]


def _gaps(db: DB, rid: int) -> int:
    n = 0
    # "covered" = a main subject somewhere (not a passing mention in someone else's research), or a thesis/model on it
    covered = {r[0] for r in db.all("""SELECT e.symbol FROM project_entities pe JOIN entities e ON e.id=pe.entity_id
                                       JOIN projects p ON p.id=pe.project_id WHERE e.kind='company' AND pe.salience >= 0.5
                                       AND pe.documents >= 2 AND p.relevance='investment'""")}
    thesis_syms = {r[0] for r in db.all("SELECT symbol FROM theses WHERE status='active'")}
    thesis_syms |= {r[0] for r in db.all("SELECT symbol FROM financial_models WHERE symbol IS NOT NULL")}
    for p, h in _holdings(db):
        sym = h["symbol"]
        if sym in covered or sym in thesis_syms:
            continue
        w = h.get("weight")
        n += _alert(db, rid, f"gap:holding:{p['key']}:{sym}", "gap", "gap", "notice" if (w or 0) >= 5 else "info",
                    f"No research found on {sym} ({p['name']})",
                    f"{sym} is held in {p['name']}" + (f" at {w:.1f}% weight" if w else "") + " but no project or thesis covers it.",
                    [{"kind": "portfolio", "key": p["key"]}], {"symbol": sym, "portfolio": p["key"]})
    for t in db.all("""SELECT t.symbol, MIN(t.id) id, p.name FROM theses t JOIN projects p ON p.id=t.project_id
                       WHERE t.status='active' AND t.target_price IS NOT NULL AND NOT EXISTS
                       (SELECT 1 FROM financial_models m WHERE m.symbol=t.symbol) GROUP BY t.symbol, p.name"""):
        n += _alert(db, rid, f"gap:nomodel:{t['symbol']}:{t['name']}", "gap", "gap", "info", f"{t['symbol']} call has a target but no model file",
                    f"{t['name']} states a price target for {t['symbol']}, but no spreadsheet model for {t['symbol']} was found in any "
                    "project (it may live outside the workspace).", [{"kind": "thesis", "id": t["id"]}], {"thesis_id": t["id"], "symbol": t["symbol"]})
    calls: dict = {}                    # one per call (project and company), not one per document stating it
    for t in db.all("SELECT t.*, d.title FROM theses t LEFT JOIN documents d ON d.id=t.document_id WHERE t.status='active' AND t.price_at_thesis IS NOT NULL"):
        k = (t["project_id"], t["symbol"])
        if k not in calls or (t["thesis_date"] or "", t["id"]) > (calls[k]["thesis_date"] or "", calls[k]["id"]):
            calls[k] = t
    for (pid, sym), t in calls.items():
        px = db.one("SELECT date, close FROM prices WHERE symbol=? ORDER BY date DESC LIMIT 1", (t["symbol"],))
        if px and px["date"] > (t["thesis_date"] or "") and abs(px["close"] / t["price_at_thesis"] - 1) > 0.15:
            move = px["close"] / t["price_at_thesis"] - 1
            n += _alert(db, rid, f"gap:moved:{pid}:{sym}:{px['date'][:7]}", "stale_thesis", "actual_update", "notice",
                        f"{t['symbol']} moved {move * 100:+.0f}% since the thesis",
                        f"'{t['title']}' used ${t['price_at_thesis']:g} on {t['thesis_date']}; last close ${px['close']:g} on {px['date']}. "
                        "The upside and the call may need a refresh.", [{"kind": "thesis", "id": t["id"]}], {"thesis_id": t["id"]})
    return n


def _system(db: DB, rid: int, settings) -> int:
    n = 0
    recent = [r[0] for r in db.all("SELECT id FROM sync_runs ORDER BY id DESC LIMIT 3")]
    if recent:
        for r in db.all(f"""SELECT source_key, COUNT(DISTINCT run_id) runs, MAX(message) msg FROM sync_errors
                            WHERE run_id IN ({','.join('?' * len(recent))}) AND stage != 'parse'
                            GROUP BY source_key HAVING runs >= 2""", recent):
            n += _alert(db, rid, f"sys:err:{r['source_key']}", "integration", "system", "warning",
                        f"Repeated sync errors: {r['source_key']}", f"Failed in {r['runs']} of the last {len(recent)} runs. Last error: {r['msg']}",
                        [], {"source": r["source_key"]}, reopen=True)
        # errors that stopped: the warning closes by itself (and comes back as new if they return)
        failing = {r[0] for r in db.all("SELECT DISTINCT source_key FROM sync_errors WHERE run_id=? AND stage != 'parse'", (rid,))}
        for a in db.all("SELECT id, dedupe_key FROM alerts WHERE dedupe_key LIKE 'sys:err:%' AND status IN ('new','seen')"):
            if a["dedupe_key"][len("sys:err:"):] not in failing:
                db.execute("UPDATE alerts SET status='resolved', updated_at=?, detail=detail || ? WHERE id=?",
                           (now_iso(), f" Resolved by itself: no error in sync #{rid}.", a["id"]))
    n += _unreadable_calls(db, rid)
    n += _signal_proposals(db, rid)
    if not settings.is_public:
        n += _public_build(db, rid, settings)
    return n


def _unreadable_calls(db: DB, rid: int) -> int:
    """Calls still on the site that the terminal can no longer read (sync.check_calls_readable logs them as 'parse'
    errors). Raised at once, not after repeated runs: every call on those pages drops out of the public terminal.
    Closes by itself when a sync has no such error."""
    n = 0
    unreadable = {r["source_key"]: r["message"] for r in
                  db.all("SELECT source_key, message FROM sync_errors WHERE run_id=? AND stage='parse'", (rid,))}
    for src, msg in unreadable.items():
        n += _alert(db, rid, f"sys:parse:{src}", "integration", "system", "warning",
                    f"Calls on {src.split(':', 1)[-1]} can no longer be read",
                    msg + " Until then the public terminal shows these pages without their calls; the private terminal "
                          "keeps them from the site's local source.", [], {"source": src}, reopen=True)
    for a in db.all("SELECT id, dedupe_key FROM alerts WHERE dedupe_key LIKE 'sys:parse:%' AND status IN ('new','seen')"):
        if a["dedupe_key"][len("sys:parse:"):] not in unreadable:
            db.execute("UPDATE alerts SET status='resolved', updated_at=?, detail=detail || ? WHERE id=?",
                       (now_iso(), f" Resolved by itself: no unreadable call in sync #{rid}.", a["id"]))
    return n


def _signal_proposals(db: DB, rid: int) -> int:
    """One notice for all signal tables awaiting activation, updated in place. A table it did not list before makes it
    new again (even if the earlier list was dismissed: that table is news); it closes by itself when none is left."""
    proposed = db.all("""SELECT s.key, s.path, s.confidence, p.slug FROM signal_sources s LEFT JOIN projects p ON p.id=s.project_id
                         WHERE s.status='proposed' ORDER BY p.slug, s.path""")
    prev = db.one("SELECT id, status, subjects FROM alerts WHERE dedupe_key='sys:signals'")
    if not proposed:
        if prev and prev["status"] in ("new", "seen"):        # closes, and forgets the list: a table proposed again is news
            db.execute("UPDATE alerts SET status='resolved', subjects='{}', updated_at=? WHERE id=?", (now_iso(), prev["id"]))
        return 0
    keys = [s["key"] for s in proposed]
    listed = set((loads(prev["subjects"], {}) or {}).get("signal_sources") or []) if prev else set()
    conf = lambda c: f"{c:.2f}" if isinstance(c, (int, float)) else "?"
    shown = "; ".join(f"{s['slug'] or '?'}: {s['path']} ({conf(s['confidence'])})" for s in proposed[:15])
    more = f"; and {len(proposed) - 15} more" if len(proposed) > 15 else ""
    created = _alert(db, rid, "sys:signals", "integration", "system", "info",
                     f"{len(proposed)} signal table{'s' if len(proposed) != 1 else ''} found, not activated",
                     "Ticker + score tables were detected and kept as proposals because the mapping is uncertain "
                     f"(detection confidence in brackets): {shown}{more}. Activate the real ones in Settings.",
                     [], {"signal_sources": keys})
    if prev and set(keys) - listed:
        db.execute("UPDATE alerts SET status='new' WHERE id=?", (prev["id"],))
        return 1
    return int(created)


def _public_build(db: DB, rid: int, settings) -> int:
    """Warn when the public terminal's build keeps failing (the site then silently stays at its last good build);
    close the warning by itself once a build passes again."""
    from .health import public_build
    try:
        b = public_build(settings.owner)
    except Exception:
        return 0
    if not b:
        return 0
    if not b["failing"]:
        db.execute("UPDATE alerts SET status='resolved', updated_at=? WHERE dedupe_key LIKE 'sys:public-build:%' AND status IN ('new','seen')",
                   (now_iso(),))
        return 0
    if b["failed_runs"] < 2:            # a single failure can be a GitHub hiccup; two in a row needs a look
        return 0
    at = f" at the step '{b['failed_step']}'" if b.get("failed_step") else ""
    last_ok = (b["last_success"] or "unknown")[:16].replace("T", " ")
    privacy = (" A failed export step means the privacy scan found text it will not publish; the run log lists each hit."
               if "export" in (b.get("failed_step") or "").lower() else "")
    return _alert(db, rid, f"sys:public-build:{b['first_failed_id']}", "integration", "system", "warning",
                  f"Public terminal build failing ({b['failed_runs']} runs in a row)",
                  f"The GitHub Actions build has failed{at} since {b['since'][:16].replace('T', ' ')} UTC. The public site stays at the "
                  f"last good build ({last_ok} UTC) until a run passes.{privacy}", [],
                  {"source": "github-actions", "url": b["latest"]["url"]})
