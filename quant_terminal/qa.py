"""Question answering over the research database.

Questions are routed to a structured handler (company dossier, theme view, thesis arguments, contradicting evidence,
out-of-sample results, exposures, cross-project companies, predictive results) or to hybrid search. Answers are built
only from stored records and passages, each cited with its source. Missing evidence is reported as missing.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from . import llm
from .db import DB
from .entities import build_linker
from .search import Searcher
from .taxonomy import Taxonomy
from .util import loads, truncate

CLAIM_WEIGHT = {"verified_result": 1.0, "observed_fact": 0.9, "model_estimate": 0.8, "research_claim": 0.55}
CLAIM_LABEL = {"verified_result": "verified result", "observed_fact": "observed fact", "model_estimate": "model estimate",
               "research_claim": "research claim"}
THEME_EXPAND = {"ai_infrastructure": ["ai_infrastructure", "ai_capex", "data_center_power", "optical_networking", "semiconductors"],
                "semiconductor_capex": ["semiconductor_capex", "semiconductors"],
                "data_center_power": ["data_center_power"]}
NAME_THEMES = {r"\bai infra\w*|\bai infrastructure|\bai data cent": "ai_infrastructure", r"data[- ]cent\w* power|power demand": "data_center_power",
               r"semi\w* capex|wafer fab|semicap|chip equipment": "semiconductor_capex", r"\bai capex": "ai_capex",
               r"optical|transceiver": "optical_networking", r"\bsemiconductor|\bchips?\b": "semiconductors",
               r"streaming": "streaming_media", r"aviation|aero[- ]?engine": "aviation_aerospace", r"crypto|bitcoin": "crypto_digital_assets",
               r"volatil": "volatility_regimes", r"credit": "credit_markets", r"rates|yield curve": "rates_macro",
               r"prediction market": "prediction_markets", r"casino|gaming": "gaming_entertainment"}
INTENTS = [
    ("thesis_contra", re.compile(r"(contradict|against|undermin|challenge|disagree|counter|bear case|risks? to|weak(?:ness|en)|wrong about)", re.I)),
    ("thesis_args", re.compile(r"(strongest|best|key|main|core)\s+(argument|point|reason|case)|arguments? (?:for|in)|why (?:am i|are we|is it) (?:long|short)|bull case", re.I)),
    ("oos_alpha", re.compile(r"(out[- ]of[- ]sample|\boos\b|actually (?:work|demonstrat|show|produc)|real alpha|survive[sd]? (?:costs|out))", re.I)),
    ("exposure", re.compile(r"(exposure|exposed|how much .*(?:hold|own)|my (?:holdings|portfolio|book)s?\b.*\b(?:in|to)\b)", re.I)),
    ("cross_projects", re.compile(r"(companies|names|tickers|stocks).*(multiple|several|more than one|across|both).*(project|alt)", re.I)),
    ("predictive", re.compile(r"(predictive|forecast\w*|predict\w*).*(result|power|skill|useful)|most useful .*result", re.I)),
    ("projects_on", re.compile(r"\b(which|what) (?:of my )?projects?\b", re.I)),
    ("theme_view", re.compile(r"(indicate|say|suggest|think|view|tell|models?|signals?)\b", re.I)),
    ("company", re.compile(r"(research|work|done|know|analysis|covered|written|built|have i|did i)", re.I)),
]


# the author's own label on a result that must not be used: 'Run A (INVALID: ...)', 'the industry-code bug: ...' (but not
# 'the bug ... Corrected codes give ...', which is the corrected result), superseded or discarded runs
AUTHOR_INVALID = re.compile(r"\binvalid(?:ated)?\b|\b(?:superseded|discarded|retracted|do not use)\b|\bbug\b(?!.*\b(?:correct|fix)\w*)",
                            re.I | re.S)
# the author's own statement that a result missed the bar it was tested against
AUTHOR_FAILED = re.compile(r"\bshort of (?:the |its |a )?(?:pre-?registered|threshold|bar|cut-?off|hurdle|required)|"
                           r"\b(?:does|did) not (?:clear|pass|survive|meet)\b|\bfail(?:s|ed)? (?:the|its) (?:pre-?registered|threshold|test|bar)", re.I)
# the result's own words (its sentence or label, or the verdict its file states) say it did not work
NO_RESULT = re.compile(r"\bno[- ]edge\b|\bnot a finding\b|\bfor completeness only\b|\binsufficient\b|\bfragile\b|\b(?:lost|loses)\b|"
                       r"\bnot supported\b|\bno better than\b|\b(?:does|did) not (?:beat|work|predict)\b|\bfails? to (?:beat|predict)\b|"
                       r"\b(?:disappears?|vanish(?:es|ed)?)\b", re.I)
# verdict labels meaning 'no result': normalised hypothesis verdicts and validators' labels ('no-edge', 'insufficient')
FAILED_VERDICT = re.compile(r"^\s*(?:rejected|not supported|no[- ]edge|insufficient|fragile|failed|does not hold)\b", re.I)
INVALID_VERDICT = re.compile(r"^\s*invalid\b", re.I)
PLACEBO = re.compile(r"\bplacebo\b", re.I)          # a control row: significant means something is wrong, not a forecast
# words of a trading rule's profit and loss: there a negative t-statistic is a loss, not a predictive relationship (a
# negative coefficient on returns, 'predicts lower returns (t -3.1)', is a forecast and stays)
PNL_WORDS = re.compile(r"\b(?:nets?|earns?|earned|profits?|p&l|pnl|per trade|cents per|alpha)\b", re.I)
RETURN_KEYS = ("alpha", "ann_return", "cagr", "total_return", "pnl", "sharpe")
# a result's own words on costs, which settle them where its document speaks of both: 'net +1.2% a year', 'after costs',
# 't = 3.1 net' put the figure after costs; 'gross', 'before costs' do not ('2x gross exposure' is leverage)
NET_WORDS = re.compile(r"\bnet of\b|\bafter (?:\w+ )?(?:costs?|fees|commissions|spreads?)\b|"
                       r"\bnet (?:[+−–-]?[$\d]|returns?\b|sharpe\b|alpha\b|p&l\b|pnl\b|performance\b)|\d\s*(?:%|bps?)?\s*net\b|\(net\)",
                       re.I)
GROSS_WORDS = re.compile(r"\bgross\b(?! (?:exposure|leverage|notional|book|positions?)\b)|"
                         r"\bbefore (?:\w+ )?(?:costs?|fees|commissions)\b|\bpre-?costs?\b|\bwithout (?:\w+ )?costs\b|\bignoring costs\b",
                         re.I)
OOS_RETURN_KEYS = ("alpha", "sharpe", "ann_return", "cagr", "ir")     # what a strategy earns (an IC only ranks a forecast)
# statistics that identify a result: two rows stating the same one (and agreeing on the rest) are copies of one result
RESULT_STATS = {"alpha", "ann_return", "cagr", "total_return", "pnl", "sharpe", "t_stat", "p_value", "ic", "ir", "hit_rate", "r2",
                "brier"}
MIN_OBS = 10            # a t-statistic from fewer observations is no evidence that a forecast works
# 'options data', 'order book data': every data source of that kind in the taxonomy
DATA_KIND = re.compile(r"\b(options?|order[- ]book|crypto|macro|filings?|fundamentals?|prediction[- ]markets?|procurement|trade|"
                       r"aviation|energy|credit|rates|fx|factors?|sports|hiring)\s+data\b", re.I)
KIND_OF = {"option": "options", "order_book": "order_book", "filing": "filings", "fundamental": "fundamentals",
           "prediction_market": "prediction_markets", "factor": "factors"}
# first words of company names that name many things, never one company in a question
GENERIC_FIRST = {"advanced", "american", "applied", "bank", "capital", "china", "cloud", "credit", "data", "digital", "eastern",
                 "energy", "first", "general", "global", "international", "micro", "national", "new", "northern", "power",
                 "royal", "southern", "super", "taiwan", "texas", "the", "united", "western"}


def _ev(kind, text, **kw) -> dict:
    d = {"kind": kind, "text": text}
    d.update({k: v for k, v in kw.items() if v is not None})
    return d


def _auto_tag(psg: dict) -> str:
    """A passage from a report drafted by a language model says so next to its text."""
    return " _(automated report drafted by a language model, not your analysis)_" if psg.get("doc_type") == "automated_report" else ""


class Answerer:
    def __init__(self, db: DB, settings):
        self.db = db
        self.settings = settings
        self.tax = Taxonomy(settings.taxonomy)
        self.linker = build_linker(db, self.tax)
        self.searcher = Searcher(db, settings)
        self._short: dict | None = None

    # ------------------------------------------------------------------ entity detection
    def short_names(self) -> dict[str, str]:
        """'Acme' -> ACME for 'Acme Widgets Inc': the first word of the name of a company the research is about (an active
        call, or the main subject of a project). Used for questions only: in documents a first word is often an ordinary
        word, a unit or a surname, so the document linker needs the full name."""
        if self._short is None:
            subjects = {r[0] for r in self.db.all("SELECT DISTINCT symbol FROM theses WHERE status='active' AND symbol IS NOT NULL")}
            subjects |= {r[0] for r in self.db.all("""SELECT DISTINCT e.symbol FROM project_entities pe JOIN entities e ON e.id=pe.entity_id
                                                      WHERE e.kind='company' AND pe.salience >= 0.25 AND e.symbol IS NOT NULL""")}
            firsts: dict = defaultdict(set)
            for sym, name in self.db.all("SELECT symbol, name FROM securities WHERE name IS NOT NULL"):
                words = name.split()
                if len(words) >= 2 and re.fullmatch(r"[A-Za-z][A-Za-z'\-]{3,}", words[0]):
                    firsts[words[0].lower()].add(sym)
            self._short = {w: next(iter(syms)) for w, syms in firsts.items()
                           if len(syms) == 1 and w not in GENERIC_FIRST and next(iter(syms)) in subjects}
        return self._short

    def detect(self, q: str) -> dict:
        companies = [s for s, _ in self.linker.companies(q).most_common()]
        for tok in re.findall(r"\b[A-Z]{2,5}\b", q):                # bare tickers the linker treats as ambiguous
            if tok not in companies and self.db.one("SELECT 1 FROM securities WHERE symbol=?", (tok,)) and tok not in ("AI", "US"):
                companies.append(tok)
        if not companies:                                           # 'Acme' for Acme Widgets: a name, capitalised
            for word in re.findall(r"\b[A-Z][A-Za-z'\-]{3,}\b", q):
                sym = self.short_names().get(word.lower())
                if sym and sym not in companies:
                    companies.append(sym)
        themes = []
        for rx, key in NAME_THEMES.items():
            if re.search(rx, q, re.I) and key not in themes:
                themes.append(key)
        for k, (s, _) in sorted(self.tax.score_themes(q).items(), key=lambda kv: -kv[1][0]):
            if k not in themes and s >= 1.0:
                themes.append(k)
        # a project named in full, longest name first so that 'widget-lab-v2' is not also 'widget-lab'; not one named by
        # two letters ('ev'), which reads as an abbreviation
        projects, text = [], q.lower().replace("-", " ")
        for p in sorted(self.db.all("SELECT id, slug FROM projects WHERE COALESCE(status, '') != 'removed' AND length(slug) > 2"),
                        key=lambda r: -len(r["slug"])):
            rx = r"\b" + re.escape(p["slug"].replace("-", " ")) + r"\b"
            if re.search(rx, text):
                projects.append(p["id"])
                text = re.sub(rx, " ", text)
        data = list(self.tax.find_data_sources(q))
        km = DATA_KIND.search(q)
        if km:
            kind = re.sub(r"[- ]", "_", km.group(1).lower())
            kind = KIND_OF.get(kind, kind)
            data += [k for k, v in self.tax.data_sources.items() if v.get("kind") == kind and k not in data]
        return {"companies": companies, "themes": themes, "projects": projects, "data_sources": data}

    def route(self, q: str, ents: dict) -> str:
        for name, rx in INTENTS:
            if not rx.search(q):
                continue
            if name in ("thesis_contra", "thesis_args") and not ents["companies"]:
                continue
            if name == "theme_view" and not ents["themes"]:
                continue
            if name == "company" and not ents["companies"]:
                continue
            if name == "projects_on" and not (ents["themes"] or ents["companies"] or ents.get("data_sources")):
                continue
            if name == "exposure" and not (ents["themes"] or ents["companies"]):
                continue
            return name
        if ents["companies"]:
            return "company"
        if ents["themes"]:
            return "theme_view"
        return "search"

    # ------------------------------------------------------------------ main
    def answer(self, question: str, use_llm: bool | None = None) -> dict:
        ents = self.detect(question)
        intent = self.route(question, ents)
        handler = getattr(self, f"h_{intent}")
        res = handler(question, ents)
        res.setdefault("notes", [])
        res["intent"] = intent
        res["entities"] = ents
        res["question"] = question
        if not res["evidence"]:
            res["answer"] += "\n\nNo stored evidence answers this. Nothing has been inferred to fill the gap."
        if (use_llm if use_llm is not None else llm.enabled(self.settings)) and res["evidence"]:
            syn = llm.synthesize(self.settings, question, res["evidence"], res["answer"])
            if syn:
                res["synthesis"] = syn
        res["method"] = "structured query + hybrid retrieval (extractive)" + (" + Claude synthesis" if res.get("synthesis") else "")
        return res

    # ------------------------------------------------------------------ helpers
    def _findings(self, where: str, params: list, limit: int = 30, current_only: bool = True) -> list[dict]:
        """Findings from current documents: an archived or older version of a document (superseded) is left out unless
        current_only is False; reports drafted by a language model never count."""
        cur = " AND COALESCE(d.superseded, 0)=0" if current_only else ""
        rows = self.db.all(f"""SELECT f.*, p.slug, p.name AS pname, d.title, d.url, d.path, d.doc_type, d.date, d.visibility
                               FROM findings f JOIN documents d ON d.id=f.document_id LEFT JOIN projects p ON p.id=f.project_id
                               WHERE f.status='active' AND d.status='active' AND COALESCE(d.doc_type,'') != 'automated_report'{cur}
                               AND {where} ORDER BY f.importance DESC LIMIT ?""", params + [limit])
        return [_ev("finding", r["text"], claim_type=r["claim_type"], evidence_kind=r["evidence_kind"], project=r["slug"],
                    title=r["title"], url=r["url"], path=r["path"], line=r["line"], date=r["date"], polarity=r["polarity"],
                    importance=r["importance"], id=r["id"], visibility=r["visibility"], document_id=r["document_id"]) for r in rows]

    def _passages(self, q: str, limit: int = 8, research_only: bool = False, **kw) -> list[dict]:
        """Search passages. research_only leaves out reports drafted by a language model (a dossier names them in a line
        of their own); plain search keeps them, labelled."""
        out = []
        for h in self.searcher.search(q, limit=limit + (8 if research_only else 0), **kw):
            if research_only and h.get("doc_type") == "automated_report":
                continue
            out.append(_ev("passage", truncate(h["text"].replace("\n", " "), 600), project=h["project"], title=h["title"],
                           heading=h["heading"], url=h["url"], path=h["path"], line=h["line_start"], date=h["date"],
                           score=h["score"], visibility=h["visibility"], doc_type=h.get("doc_type")))
        return out[:limit]

    def _entity_ids(self, keys: list[str]) -> set[int]:
        return {r[0] for r in self.db.all(f"SELECT id FROM entities WHERE key IN ({','.join('?' * len(keys))})", keys)} if keys else set()

    def _theses(self, sym: str) -> list:
        """Active calls first; within them the most complete statement (structured, with target and price) first."""
        return self.db.all("""SELECT t.*, p.slug, p.name AS pname, d.title, d.url, d.path, d.doc_type FROM theses t
                              LEFT JOIN projects p ON p.id=t.project_id LEFT JOIN documents d ON d.id=t.document_id
                              WHERE t.symbol=? AND t.status IN ('active','superseded')
                              ORDER BY CASE t.status WHEN 'active' THEN 0 ELSE 1 END,
                                       CASE WHEN t.method='structured' THEN 0 ELSE 1 END,
                                       (t.target_price IS NULL) + (t.price_at_thesis IS NULL), t.thesis_date DESC""", (sym,))

    @staticmethod
    def _thesis_line(t) -> str:
        bits = [f"{t['rating']}"]
        if t["target_price"]:
            bits.append(f"target ${t['target_price']:g}")
        if t["price_at_thesis"]:
            bits.append(f"vs ${t['price_at_thesis']:g}")
        if t["upside"] is not None:
            bits.append(f"({t['upside'] * 100:+.1f}%)")
        sc = loads(t["scenarios"], {}) or {}
        if sc:
            bits.append("scenarios " + " / ".join(f"{k} ${v:g}" for k, v in sc.items()))
        return " ".join(bits) + f" — {t['title']} ({t['slug']}, {t['thesis_date'] or 'undated'}, {t['status']})"

    def _cite(self, evidence: list[dict], item: dict) -> str:
        evidence.append(item)
        return f"[{len(evidence)}]"

    @staticmethod
    def _outcome(r, m: dict) -> str | None:
        """Why a result is no evidence that something works, from its own words, the verdict its file or author states and
        its numbers: 'invalid', 'failed', 'placebo', 'few' (observations), 'loss'; None when it can be ranked."""
        name = r["name"] or ""
        words = f"{name} {r['statement'] or ''} {r['verdict'] or ''}"
        if AUTHOR_INVALID.search(name) or INVALID_VERDICT.search(r["verdict"] or ""):
            return "invalid"
        if FAILED_VERDICT.search(r["verdict"] or "") or NO_RESULT.search(words) or AUTHOR_FAILED.search(words):
            return "failed"
        if PLACEBO.search(name):
            return "placebo"
        n = m.get("n_obs")
        if isinstance(n, (int, float)) and n < MIN_OBS:
            return "few"
        ret = next((m[k] for k in RETURN_KEYS if isinstance(m.get(k), (int, float))), None)
        t = m.get("t_stat")
        if (ret is not None and ret < 0) or (ret is None and isinstance(t, (int, float)) and t < 0 and PNL_WORDS.search(words)):
            return "loss"
        return None

    def _result_outcome(self, copies, m: dict) -> str | None:
        """_outcome of a result from all its copies: an author's 'invalid' or 'did not work' in one copy holds for all."""
        found = {self._outcome(r, m) for r in copies} - {None}
        return next((w for w in ("invalid", "failed", "placebo", "few", "loss") if w in found), None)

    @staticmethod
    def _costs(copies, r) -> str | None:
        """Costs of a result: its own words where they settle it ('net +1.2% a year', 'after costs' against 'gross', 'before
        costs'), else what its documents state (one copy from a document that states costs is enough)."""
        words = " ".join(f"{c['name'] or ''} {c['statement'] or ''}" for c in copies)
        net, gross = bool(NET_WORDS.search(words)), bool(GROSS_WORDS.search(words))
        if net != gross:
            return "stated" if net else "excluded"
        return "stated" if any(c["costs"] == "stated" for c in copies) else r["costs"]

    @staticmethod
    def _author_bar(copies) -> float | None:
        """The t-statistic bar the write-up of a result sets itself ('the Holm-adjusted bar is t = 2.87'), the strictest if its
        copies sit under several."""
        bars = [(loads(c["reproducibility"], {}) or {}).get("bar") for c in copies]
        return max((b for b in bars if isinstance(b, (int, float))), default=None)

    @staticmethod
    def _significant(m: dict) -> tuple[bool, bool]:
        """(significant, borderline). A stated t-statistic decides: a p-value next to a small t is usually about something
        else (the gap between two strategies), not the result itself; without a t, p < 0.05 (0.10 borderline)."""
        t, p = m.get("t_stat"), m.get("p_value")
        if isinstance(t, (int, float)):
            return abs(t) >= 2, 1.5 <= abs(t) < 2
        return (p is not None and p < 0.05), (p is not None and 0.05 <= p < 0.10)

    @staticmethod
    def _results(rows) -> list[tuple]:
        """Experiment rows grouped into results: (row shown, statistics of all copies, copies). One result is often written
        to several files (a README summary and its report, a report table and the CSV it prints). Two rows of a project
        are copies when every number they share agrees (to 3 significant digits), one of them is a result statistic
        (not just a sample size), and they share three numbers, or two when one row states no number the other lacks,
        or they state the same single number. The copies' statistics are pooled (a p-value from one, the result's own
        t-statistic from another); the row shown is an out-of-sample copy, else the fullest."""
        def numbers(m):
            return {k: f"{v:.3g}" for k, v in m.items() if isinstance(v, (int, float)) and not isinstance(v, bool) and k != "n_obs"}
        groups: list = []                       # [pooled numbers, [(row, metrics)]]
        index: dict = defaultdict(set)          # (project, metric, value) -> groups holding it
        for r, m in sorted(((r, loads(r["metrics"], {}) or {}) for r in rows), key=lambda x: -len(x[1])):
            s = numbers(m)
            shared = Counter(g for k, v in s.items() for g in index[(r["project_id"], k, v)])
            home = None
            for g, n in shared.most_common():
                pooled = groups[g][0]
                if any(pooled.get(k, v) != v for k, v in s.items()):
                    continue                    # a shared metric with another value: a different result
                if not any(k in RESULT_STATS and pooled.get(k) == v for k, v in s.items()):
                    continue
                if n >= 3 or (n >= 2 and n == len(s)) or n == len(s) == len(pooled):
                    home = g
                    break
            if home is None:
                groups.append([dict(s), []])
                home = len(groups) - 1
            groups[home][1].append((r, m))
            for k, v in s.items():
                groups[home][0].setdefault(k, v)
                index[(r["project_id"], k, v)].add(home)
        out = []
        for _, copies in groups:
            pooled: dict = {}
            for _, m in copies:
                for k, v in m.items():
                    pooled.setdefault(k, v)
            shown = max(copies, key=lambda c: (c[0]["oos"] or 0, len(c[1])))[0]
            out.append((shown, pooled, [r for r, _ in copies]))
        return out

    def _outdated_docs(self, sym: str) -> set[int]:
        """Documents whose call on sym has been replaced by a later one: their arguments argue for an old call."""
        rows = self.db.all("""SELECT document_id, MAX(status='active') AS live FROM theses WHERE symbol=? AND document_id IS NOT NULL
                              AND status IN ('active','superseded') GROUP BY document_id""", (sym,))
        return {r[0] for r in rows if not r[1]}

    def _automated_line(self, eid: int | None) -> str | None:
        """Reports drafted by a language model that mention the entity: counted and named, never used as evidence."""
        if not eid:
            return None
        rows = self.db.all("""SELECT d.title, d.date FROM documents d WHERE d.status='active' AND d.doc_type='automated_report'
                              AND d.id IN (SELECT document_id FROM mentions WHERE entity_id=?) ORDER BY COALESCE(d.date,'') DESC""", (eid,))
        if not rows:
            return None
        last = rows[0]
        return (f"\n_Automated reports_: {len(rows)} report{'s' if len(rows) != 1 else ''} drafted by a language model mention it "
                f"(latest: {truncate(last['title'] or 'untitled', 90)}{', ' + last['date'] if last['date'] else ''}). The reports say so "
                "themselves; they are not your analysis and nothing in them is used as evidence here.")

    # ------------------------------------------------------------------ handlers
    def h_company(self, q, ents):
        sym = ents["companies"][0]
        sec = self.db.one("SELECT * FROM securities WHERE symbol=?", (sym,))
        name = sec["name"] if sec else sym
        eid = self.db.scalar("SELECT id FROM entities WHERE key=?", (f"company:{sym}",))
        ev, lines = [], []
        projects = self.db.all("""SELECT p.slug, p.name, p.category, pe.mentions, pe.documents, pe.salience FROM project_entities pe
                                  JOIN projects p ON p.id=pe.project_id WHERE pe.entity_id=?
                                  AND COALESCE(p.relevance,'') IN ('investment','pending','publication','game_theory')
                                  ORDER BY pe.salience DESC, pe.mentions DESC""", (eid,)) if eid else []
        main = [p for p in projects if p["salience"] >= 0.25]
        minor = [p for p in projects if p["salience"] < 0.25]
        if not projects:
            lines.append(f"No project in the registry mentions {name} ({sym}).")
        else:
            lines.append(f"**{name} ({sym})** appears in {len(projects)} project(s); it is a main subject in {len(main)}.")
            for p in main[:8]:
                lines.append(f"- {p['name']} ({self.tax.category_label(p['category'])}): {p['mentions']} mentions in {p['documents']} documents "
                             + self._cite(ev, _ev("project", f"{p['name']} covers {sym} ({p['mentions']} mentions)", project=p["slug"])))
            if minor:
                lines.append("- Mentioned in passing: " + ", ".join(p["slug"] for p in minor[:10]))
        theses = self._theses(sym)
        if theses:
            lines.append("\n**Theses**")
            calls: dict = {}                    # one line per call: the same call stated in several documents is one call
            for t in theses:
                if t["status"] == "active":
                    calls.setdefault((t["project_id"], t["stance"]), []).append(t)
            for group in calls.values():
                t = group[0]                    # the most complete statement (_theses orders them)
                docs = len({x["document_id"] for x in group})
                lines.append("- " + self._thesis_line(t) + (f"; stated in {docs} documents" if docs > 1 else "") + " "
                             + self._cite(ev, _ev("thesis", self._thesis_line(t), project=t["slug"], title=t["title"], url=t["url"],
                                                  path=t["path"], id=t["id"], claim_type="research_claim")))
            shown = {(t["rating"], t["target_price"]) for g in calls.values() for t in g}
            earlier = []
            for t in sorted((t for t in theses if t["status"] == "superseded"), key=lambda t: t["thesis_date"] or "", reverse=True):
                if (t["rating"], t["target_price"]) not in shown:
                    shown.add((t["rating"], t["target_price"]))
                    earlier.append(t)
            for t in earlier[:2]:
                lines.append("- Earlier call, replaced: " + self._thesis_line(t) + " "
                             + self._cite(ev, _ev("thesis", self._thesis_line(t), project=t["slug"], title=t["title"], url=t["url"],
                                                  path=t["path"], id=t["id"], claim_type="research_claim")))
        models = self.db.all("SELECT m.*, p.slug FROM financial_models m LEFT JOIN projects p ON p.id=m.project_id WHERE m.symbol=?", (sym,))
        if models:
            lines.append("\n**Models**")
            for m in models[:5]:
                outs = ", ".join(f"{o['label']}: {o['value']:g}" for o in (loads(m["outputs"], []) or [])[:4])
                lines.append(f"- {m['name']} ({m['model_type']}, {m['slug']}) {outs} " + self._cite(ev, _ev("model", f"{m['name']}: {outs}",
                             project=m["slug"], path=m["path"], claim_type="model_estimate")))
        outdated = self._outdated_docs(sym)
        fnd = [f for f in self._findings("f.entities LIKE ?", [f'%"{sym}"%'], 24) if f.get("document_id") not in outdated]
        if fnd:
            lines.append("\n**Key findings**")
            for f in fnd[:8]:
                lines.append(f"- {truncate(f['text'], 240)} _({CLAIM_LABEL[f['claim_type']]})_ " + self._cite(ev, f))
        auto = self._automated_line(eid)
        if auto:
            lines.append(auto)
        sigs = self.db.all("SELECT * FROM signals WHERE instrument=? AND active=1", (sym,))
        if sigs:
            lines.append("\n**Signals**: " + "; ".join(f"{s['strategy_id']} dir {s['direction']:+d}" + (f" exp {s['expected_return'] * 100:+.1f}%" if s["expected_return"] is not None else "")
                                                       + f" ({s['validation_status']})" for s in sigs[:6]))
        held = []
        for p in self.db.all("SELECT * FROM portfolios"):
            for h in (loads(p["meta"], {}) or {}).get("holdings", []) or []:
                if h["symbol"] == sym:
                    held.append(f"{p['name']} ({h.get('weight', 0):.1f}%)")
            if self.db.one("SELECT 1 FROM transactions WHERE portfolio_id=? AND symbol=?", (p["id"], sym)):
                held.append(p["name"])
        if held:
            lines.append("\n**Held in**: " + ", ".join(sorted(set(held))))
        if len(ev) < 6:
            for psg in self._passages(f"{name} {sym}", 6, research_only=True, entity_ids={eid} if eid else None):
                lines.append(f"- {truncate(psg['text'], 200)} " + self._cite(ev, psg))
        return {"answer": "\n".join(lines), "evidence": ev}

    def h_theme_view(self, q, ents):
        theme = ents["themes"][0]
        keys = THEME_EXPAND.get(theme, [theme])
        label = self.tax.theme_label(theme)
        ev, lines = [], [f"**{label}** across your work (themes searched: {', '.join(self.tax.theme_label(k) for k in keys)})."]
        tids = self._entity_ids([f"theme:{k}" for k in keys])
        projs = self.db.all(f"""SELECT p.slug, p.name, p.category, SUM(pe.mentions) m FROM project_entities pe JOIN projects p ON p.id=pe.project_id
                                WHERE pe.entity_id IN ({','.join('?' * len(tids)) or "''"}) AND p.relevance='investment'
                                GROUP BY p.id HAVING m >= 4 ORDER BY m DESC""", list(tids))
        if projs:
            lines.append(f"\n**Projects that research it** ({len(projs)}): " + ", ".join(f"{p['name']} ({p['m']})" for p in projs[:12]))
        syms = [r[0] for r in self.db.all("SELECT symbol, themes FROM securities") if any(k in (loads(r[1], {}) or {}) for k in keys)]
        theses, seen = [], set()
        for s in syms:                          # one line per call: a call restated in several documents of a project is one call
            for t in self._theses(s):
                if t["status"] == "active" and (s, t["project_id"], t["stance"]) not in seen:
                    seen.add((s, t["project_id"], t["stance"]))
                    theses.append(t)
        if theses:
            lines.append("\n**Your active calls on exposed companies**")
            for t in theses[:10]:
                lines.append(f"- {t['symbol']}: " + self._thesis_line(t) + " " + self._cite(ev, _ev("thesis", f"{t['symbol']} " + self._thesis_line(t),
                             project=t["slug"], title=t["title"], url=t["url"], path=t["path"], id=t["id"], claim_type="research_claim")))
        sigs = self.db.all(f"""SELECT instrument, strategy_id, direction, expected_return, validation_status FROM signals
                               WHERE active=1 AND instrument IN ({','.join('?' * len(syms)) or "''"})""", syms)
        if sigs:
            agg = defaultdict(list)
            for s in sigs:
                agg[s["instrument"]].append(s)
            lines.append("\n**Signals on exposed names**: " + "; ".join(
                f"{k} " + "/".join(f"{x['direction']:+d}" for x in v) + f" ({len(v)} signal{'s' if len(v) > 1 else ''})" for k, v in list(agg.items())[:12]))
        like = " OR ".join(["f.themes LIKE ?"] * len(keys))
        fnd = self._findings(f"({like}) AND f.claim_type IN ('model_estimate','verified_result','observed_fact')", [f'%"{k}"%' for k in keys], 14)
        if fnd:
            lines.append("\n**What the models and data say** (model estimates, observations, verified results)")
            for f in fnd[:10]:
                lines.append(f"- {truncate(f['text'], 230)} _({CLAIM_LABEL[f['claim_type']]}, {f['project']})_ " + self._cite(ev, f))
        claims = self._findings(f"({like}) AND f.claim_type='research_claim'", [f'%"{k}"%' for k in keys], 6)
        if claims:
            lines.append("\n**Arguments (research claims, not results)**")
            for f in claims[:5]:
                lines.append(f"- {truncate(f['text'], 200)} _({f['project']})_ " + self._cite(ev, f))
        if len(ev) < 5:
            for psg in self._passages(q, 6, research_only=True, entity_ids=tids):
                lines.append(f"- {truncate(psg['text'], 200)} " + self._cite(ev, psg))
        return {"answer": "\n".join(lines), "evidence": ev}

    def h_data_sources(self, q, ents):
        keys = ents["data_sources"]
        labels = [self.tax.data_sources.get(k, {}).get("label", k) for k in keys]
        ids = self._entity_ids([f"data:{k}" for k in keys])
        rows = self.db.all(f"""SELECT p.id, p.slug, p.name, p.category, SUM(pe.mentions) m FROM project_entities pe
                               JOIN projects p ON p.id=pe.project_id WHERE pe.entity_id IN ({','.join('?' * len(ids)) or "''"})
                               AND COALESCE(p.relevance,'') IN ('investment','pending','publication')
                               GROUP BY p.id HAVING m >= 2 ORDER BY m DESC""", list(ids))
        ev, lines = [], [f"Projects whose documents or code name **{', '.join(labels)}**, by number of mentions:"]
        for r in rows[:15]:
            psg = self._passages(" ".join(labels), 1, research_only=True, project_ids={r["id"]}, entity_ids=ids)
            cite = self._cite(ev, psg[0]) if psg else self._cite(ev, _ev("project", f"{r['name']} names {', '.join(labels)} "
                                                                          f"{r['m']} times", project=r["slug"], claim_type="observed_fact"))
            lines.append(f"- **{r['name']}** ({self.tax.category_label(r['category'])}): {r['m']} mentions {cite}")
            if psg:
                lines.append(f"  > {truncate(psg[0]['text'], 200)}")
        if not rows:
            lines.append("None found.")
        notes = ["Only the sources named in the taxonomy are counted (config/taxonomy.yaml, data_sources); a project that takes "
                 "the same kind of data from a feed not listed there is not found this way."]
        kinds = {self.tax.data_sources.get(k, {}).get("kind") for k in keys}
        if "options" in kinds:
            listed = {r["id"] for r in rows}
            deriv = [r for r in self.db.all("""SELECT id, name FROM projects WHERE category='derivatives' AND relevance='investment'
                                              ORDER BY name""") if r["id"] not in listed]
            if deriv:
                lines.append("\nDerivatives projects not found by source name (they may take option prices from another feed): "
                             + ", ".join(r["name"] for r in deriv[:12]))
        return {"answer": "\n".join(lines), "evidence": ev, "notes": notes}

    def h_projects_on(self, q, ents):
        ev, lines = [], []
        if ents.get("data_sources") and (DATA_KIND.search(q) or not (ents["themes"] or ents["companies"])):
            return self.h_data_sources(q, ents)
        if ents["themes"]:
            keys = THEME_EXPAND.get(ents["themes"][0], [ents["themes"][0]])
            tids = self._entity_ids([f"theme:{k}" for k in keys])
            rows = self.db.all(f"""SELECT p.id, p.slug, p.name, p.category, SUM(pe.mentions) m, SUM(pe.documents) d FROM project_entities pe
                                   JOIN projects p ON p.id=pe.project_id WHERE pe.entity_id IN ({','.join('?' * len(tids)) or "''"})
                                   AND COALESCE(p.relevance,'') IN ('investment','pending','publication')
                                   GROUP BY p.id HAVING m >= 5 ORDER BY m DESC""", list(tids))
            lines.append(f"Projects whose documents discuss **{self.tax.theme_label(ents['themes'][0])}**, by number of mentions:")
            for r in rows[:15]:
                psg = self._passages(q, 1, research_only=True, project_ids={r["id"]}, entity_ids=tids)
                cite = self._cite(ev, psg[0]) if psg else ""
                lines.append(f"- **{r['name']}** ({self.tax.category_label(r['category'])}): {r['m']} mentions in {r['d']} documents {cite}")
                if psg:
                    lines.append(f"  > {truncate(psg[0]['text'], 220)}")
            if not rows:
                lines.append("None found.")
        else:
            return self.h_company(q, ents)
        return {"answer": "\n".join(lines), "evidence": ev}

    def h_thesis_args(self, q, ents):
        sym = ents["companies"][0]
        theses = [t for t in self._theses(sym) if t["status"] == "active"] or self._theses(sym)
        ev, lines = [], []
        if not theses:
            return {"answer": f"No thesis on {sym} was found (no document states a call on it). Research mentioning {sym}:",
                    "evidence": self._passages(f"{sym} thesis", 8, research_only=True)}
        t = theses[0]
        lines.append(f"**{sym} thesis**: " + self._thesis_line(t) + " " + self._cite(ev, _ev("thesis", self._thesis_line(t), project=t["slug"],
                     title=t["title"], url=t["url"], path=t["path"], id=t["id"], claim_type="research_claim")))
        own = self._findings("f.document_id=? AND f.claim_type != 'research_claim'", [t["document_id"]], 20)
        args = loads(t["arguments"], []) or []
        # rank the memo's own statements by evidence type and numbers
        ranked = sorted(own, key=lambda f: -(CLAIM_WEIGHT[f["claim_type"]] * (f["importance"] or 0.5)))
        lines.append("\n**Best-supported points in the thesis document** (ranked: verified > observed > model estimate)")
        for f in ranked[:7]:
            lines.append(f"- {truncate(f['text'], 240)} _({CLAIM_LABEL[f['claim_type']]})_ " + self._cite(ev, f))
        if args and len(ranked) < 4:
            for a in args[:5]:
                lines.append(f"- {truncate(a, 220)} _(argument as written)_ " + self._cite(ev, _ev("argument", a, project=t["slug"], title=t["title"],
                             url=t["url"], path=t["path"], claim_type="research_claim")))
        sign = -1 if t["stance"] == "short" else 1
        outdated = self._outdated_docs(sym)     # documents arguing for a call that has been replaced
        corr = [f for f in self._findings("f.entities LIKE ? AND f.document_id != ? AND f.claim_type != 'research_claim'",
                                          [f'%"{sym}"%', t["document_id"]], 60)
                if (f.get("polarity") or 0) * sign > 0.2 and f.get("document_id") not in outdated]
        if corr:
            lines.append("\n**Corroborating evidence from other documents**")
            for f in corr[:6]:
                lines.append(f"- {truncate(f['text'], 220)} _({CLAIM_LABEL[f['claim_type']]}, {f['project']})_ " + self._cite(ev, f))
        res = {"answer": "\n".join(lines), "evidence": ev}
        res["notes"] = ["Ranking is mechanical: statement type x section importance; it does not judge the economics."]
        return res

    def h_thesis_contra(self, q, ents):
        sym = ents["companies"][0]
        theses = [t for t in self._theses(sym) if t["status"] == "active"] or self._theses(sym)
        ev, lines = [], []
        if not theses:
            return {"answer": f"No thesis on {sym} was found, so there is nothing to contradict.", "evidence": []}
        t = theses[0]
        sign = -1 if t["stance"] == "short" else 1
        lines.append(f"**Current {sym} thesis**: " + self._thesis_line(t) + " " + self._cite(ev, _ev("thesis", self._thesis_line(t), project=t["slug"],
                     title=t["title"], url=t["url"], path=t["path"], id=t["id"], claim_type="research_claim")))
        risks = loads(t["risks"], []) or []
        if risks:
            lines.append("\n**Risks the thesis itself lists**")
            for r in risks[:6]:
                lines.append(f"- {truncate(r, 220)} " + self._cite(ev, _ev("risk", r, project=t["slug"], title=t["title"], url=t["url"],
                             path=t["path"], claim_type="research_claim")))
        # findings from current documents only: an archived version, or a document whose call has been replaced, argues
        # against the old call rather than the current one
        outdated = self._outdated_docs(sym)
        contra = [f for f in self._findings("f.entities LIKE ?", [f'%"{sym}"%'], 120)
                  if (f.get("polarity") or 0) * sign < -0.2 and f.get("document_id") not in outdated]
        other = [f for f in contra if f.get("path") != t["path"]]
        same = [f for f in contra if f.get("path") == t["path"]]
        if other:
            lines.append("\n**Findings elsewhere that point the other way**")
            for f in sorted(other, key=lambda f: -CLAIM_WEIGHT[f["claim_type"]])[:8]:
                lines.append(f"- {truncate(f['text'], 230)} _({CLAIM_LABEL[f['claim_type']]}, {f['project']}, {f.get('date') or ''})_ " + self._cite(ev, f))
        if same:
            lines.append("\n**Counter-points inside the thesis document**")
            for f in same[:5]:
                lines.append(f"- {truncate(f['text'], 220)} _({CLAIM_LABEL[f['claim_type']]})_ " + self._cite(ev, f))
        titles = []                             # open alerts only: a resolved alert is about something already settled
        for a in self.db.all("SELECT title FROM alerts WHERE subjects LIKE ? AND status IN ('new','seen') ORDER BY id DESC",
                             (f'%"{sym}"%',)):
            if a["title"] not in titles:
                titles.append(a["title"])
        for title in titles[:4]:
            lines.append(f"\n_Open assistant alert:_ {title}")
        res = {"answer": "\n".join(lines), "evidence": ev}
        res["notes"] = ["'Points the other way' uses a finance sentiment lexicon on each statement relative to the stance; read the sources."]
        if outdated:
            res["notes"].append(f"Findings from {len(outdated)} document(s) whose call on {sym} was replaced by a later one were left out.")
        return res

    def h_oos_alpha(self, q, ents):
        rows = self.db.all("""SELECT e.*, p.slug, p.name AS pname, d.url, d.path, d.title FROM experiments e
                              LEFT JOIN projects p ON p.id=e.project_id LEFT JOIN documents d ON d.id=e.document_id
                              WHERE e.status='active' AND p.relevance='investment'""")
        passing, near, failing, untested, invalid, placebo, in_sample = [], [], [], 0, 0, 0, 0
        def is_return(r):
            # an IC from a forecast evaluation (of revenue, of margins) measures forecast skill, not a return after costs:
            # the predictive question lists those
            m = loads(r["metrics"], {}) or {}
            return (any(k in m for k in ("alpha", "sharpe", "ann_return", "cagr", "ir"))
                    or ("ic" in m and r["result_kind"] != "forecast_evaluation"))
        returns = [r for r in rows if is_return(r)]
        # one result written to several files (a README summary and its report, a table and its CSV) counts once
        for r, m, copies in self._results(returns):
            why = self._result_outcome(copies, m)
            if why == "invalid":
                invalid += 1                # the author marked this result as not to be used: it is no evidence either way
                continue
            if why == "placebo":
                placebo += 1                # a control row, not a strategy
                continue
            fl = [f for c in copies for f in (loads(c["flags"], []) or []) if f.get("status") in ("possible", "detected")]
            if any(f["flag"] == "in_sample_only" and f["status"] == "detected" for f in fl):
                in_sample += 1              # its write-up calls it in-sample, or its table column is a training or validation
                continue                    # sample, whatever its heading says ('walk-forward ...')
            flags = {f["flag"] for f in fl} - {"below_author_bar", "post_hoc", "fails_correction"}
            # what its write-up says against it, in any copy: post hoc or exploratory, or an adjusted p-value of 0.05 or
            # more (the largest, if its copies state several). (Its own bar is compared below with the t of all copies.)
            post_hoc = any(f["flag"] == "post_hoc" for f in fl)
            failed = max((f for f in fl if f["flag"] == "fails_correction"), key=lambda f: f.get("p") or 0, default=None)
            if post_hoc:
                flags.add("post hoc by its write-up")
            if failed:
                flags.add(f"fails its write-up's {failed.get('method') or 'multiple-testing'} correction "
                          f"(p {failed.get('p_text') or failed.get('p')})")
            if why == "few":
                flags.add(f"fewer than {MIN_OBS} observations")
            sig, weak = self._significant(m)
            costs = self._costs(copies, r)
            if costs == "stated":
                flags.discard("costs_not_stated")     # a generated table without words, its report states the costs
            item = (r, m, flags, costs)
            if not r["oos"]:
                untested += 1
                continue
            # the bar its write-up sets ('across 12 tests the Holm-adjusted bar is t = 2.87'): a result passes only above it
            bar, t = self._author_bar(copies), m.get("t_stat")
            short_of_bar = bar is not None and not (isinstance(t, (int, float)) and abs(t) >= bar)
            if short_of_bar:
                flags.add(f"short of its write-up's bar (t {bar:g})")
            # an information coefficient ranks a forecast; it is no return after costs (a significant IC can sit beside a
            # negative long-short Sharpe in the same table)
            earns = any(isinstance(m.get(k), (int, float)) for k in OOS_RETURN_KEYS)
            if not earns:
                flags.add("IC only, no return stated")
            positive = (m.get("alpha", 0) or 0) > 0 or (m.get("sharpe", 0) or 0) > 0 or (m.get("ic", 0) or 0) > 0 or (m.get("ann_return", 0) or 0) > 0
            if why in ("failed", "loss"):
                failing.append(item)        # its own words or verdict say it did not work ('no edge', 'just short of the bar')
            elif (sig and positive and why is None and earns and not short_of_bar and costs == "stated" and not post_hoc
                  and not failed and not ({"synthetic_data", "holdout_reuse"} & flags)):
                passing.append(item)
            elif (sig or weak) and positive:
                near.append(item)
            elif r["verdict"] == "rejected" or not positive:
                failing.append(item)
        ev, lines = [], []
        lines.append(f"Out of {len(rows)} extracted experiments, {len(passing)} show positive, statistically significant "
                     "out-of-sample returns after stated costs that clear any bar their write-up sets, with no red flag; "
                     f"{len(near)} are borderline (weak, short of their write-up's bar, post hoc, failing their write-up's "
                     f"multiple-testing correction, an IC without a return, or costs not stated as net); {len(failing)} "
                     f"out-of-sample tests were negative or rejected; {untested} return results have no out-of-sample language.")

        def fmt(r, m, flags, costs):
            ms = ", ".join(f"{k} {v:g}" for k, v in m.items() if k in ("alpha", "sharpe", "t_stat", "p_value", "ic", "ann_return"))
            return f"{r['pname']}: {truncate(r['name'], 140)} [{ms}] costs {costs or 'not stated'}" + (f"; flags: {', '.join(sorted(flags))}" if flags else "")
        if passing:
            lines.append("\n**Passing**")
            for r, m, fl, co in sorted(passing, key=lambda x: -abs(x[1].get("t_stat", 0) or 0))[:10]:
                lines.append("- " + fmt(r, m, fl, co) + " " + self._cite(ev, _ev("experiment", fmt(r, m, fl, co), project=r["slug"], title=r["title"],
                             url=r["url"], path=r["path"] or r["location"], line=r["line"], claim_type="model_estimate", id=r["id"])))
        if near:
            lines.append("\n**Borderline / incomplete**")
            for r, m, fl, co in sorted(near, key=lambda x: -abs(x[1].get("t_stat", 0) or 0))[:10]:
                lines.append("- " + fmt(r, m, fl, co) + " " + self._cite(ev, _ev("experiment", fmt(r, m, fl, co), project=r["slug"], title=r["title"],
                             url=r["url"], path=r["path"] or r["location"], line=r["line"], claim_type="model_estimate", id=r["id"])))
        if failing:
            lines.append("\n**Tested out-of-sample and did not hold**: " + ", ".join(sorted({x[0]['pname'] for x in failing})))
        res = {"answer": "\n".join(lines), "evidence": ev}
        res["notes"] = ["Experiments and their out-of-sample/cost labels are extracted automatically from reports and result files; "
                        "a 'passing' label means the text and numbers meet the rule (t >= 2, or p < 0.05 where no t-statistic is "
                        "stated, and at least the bar the write-up sets itself, such as a Bonferroni t; a return such as a Sharpe "
                        "ratio or alpha, not only an IC; costs stated, or the result's own words say net of costs, where its "
                        "document reports both; not called post hoc or exploratory by its write-up, and no adjusted p-value "
                        "of 0.05 or more from a multiple-testing correction its write-up applies, such as Holm's; no red "
                        "flag), not that the result is independently replicated. Results their write-up calls in-sample are "
                        "not counted as out-of-sample tests. One result written to several files counts once."]
        if invalid:
            res["notes"].append(f"{invalid} results their author marked invalid (or produced by a bug the author named) were left out.")
        if placebo:
            res["notes"].append(f"{placebo} placebo (control) rows were left out.")
        if in_sample:
            one = in_sample == 1
            res["notes"].append(f"Not counted as out-of-sample tests, whatever their heading says: {in_sample} "
                                f"result{'' if one else 's'} that {'its' if one else 'their'} own write-up calls in-sample or "
                                f"put{'s' if one else ''} in a table's in-sample, training or validation column.")
        res["notes"] += self._superseded_note()
        return res

    def _superseded_note(self) -> list[str]:
        n = self.db.scalar("""SELECT COUNT(*) FROM experiments e JOIN projects p ON p.id=e.project_id
                              WHERE e.status='superseded' AND p.relevance='investment'""", default=0)
        return [f"{n} results kept in archive or older-version folders (archive/, *_v1/, *_pre_fix/) were left out."] if n else []

    def h_exposure(self, q, ents):
        from .portfolio import analytics as A
        ev, lines = [], []
        asked = ents["themes"][0] if ents["themes"] else None
        keys = [asked] + [k for k in THEME_EXPAND.get(asked, []) if k != asked] if asked else []
        syms = set(ents["companies"])
        for p in self.db.all("SELECT * FROM portfolios"):
            H = A.holdings(self.db, dict(p))
            per_theme = {}
            for h in H["holdings"]:
                sec = self.db.one("SELECT themes FROM securities WHERE symbol=?", (h["symbol"],))
                th = loads(sec["themes"], {}) if sec else {}
                for k in (keys or []):
                    if k in th:
                        per_theme.setdefault(k, []).append((h, th[k]))
                if not keys and h["symbol"] in syms:
                    per_theme.setdefault(h["symbol"], []).append((h, "held"))
            lines.append(f"\n**{p['name']}**")
            if not per_theme:
                lines.append(f"- nothing in this book is tagged with {', '.join(self.tax.theme_label(k) for k in keys) or ', '.join(syms)}.")
                continue
            for k, rows in per_theme.items():
                gross = sum(abs(h.get("weight") or 0) for h, _ in rows)
                net = sum((h.get("weight") or 0) for h, _ in rows)
                tag = "directly" if k == asked else "through the broader theme"
                lines.append(f"- **{self.tax.theme_label(k) if k in self.tax.themes else k}** ({tag}): gross {gross * 100:.1f}%, net {net * 100:+.1f}%")
                for h, role in sorted(rows, key=lambda x: -abs(x[0].get("weight") or 0)):
                    txt = f"{p['name']} holds {h['symbol']} at {(h.get('weight') or 0) * 100:+.1f}% ({role})"
                    lines.append(f"  - {h['symbol']} {(h.get('weight') or 0) * 100:+.1f}% ({role}) "
                                 + self._cite(ev, _ev("position", txt, title=p["name"], claim_type="observed_fact")))
        if keys:
            tids = self._entity_ids([f"theme:{asked}"])
            res = self.db.all(f"""SELECT p.name, SUM(pe.mentions) m FROM project_entities pe JOIN projects p ON p.id=pe.project_id
                                  WHERE pe.entity_id IN ({','.join('?' * len(tids)) or "''"}) AND p.relevance='investment'
                                  GROUP BY p.id HAVING m >= 5 ORDER BY m DESC LIMIT 6""", list(tids))
            if res:
                lines.append("\nResearch that covers the theme: " + ", ".join(f"{r['name']} ({r['m']} mentions)" for r in res))
        lines.insert(0, "Exposure = portfolio weight of holdings whose security-master entry carries the theme; the role (supplier, "
                        "operator, subject, beneficiary, spender) is declared reference data in config/securities.yaml. Shorts count negative.")
        return {"answer": "\n".join(lines), "evidence": ev}

    def h_cross_projects(self, q, ents):
        cat = "alt_data" if re.search(r"alt", q, re.I) else None
        rows = self.db.all("""SELECT e.symbol, e.name, p.slug, p.category, pe.salience, pe.mentions FROM project_entities pe
                              JOIN entities e ON e.id=pe.entity_id JOIN projects p ON p.id=pe.project_id
                              WHERE e.kind='company' AND pe.salience >= 0.15 AND pe.mentions >= 3 AND p.relevance='investment'""" +
                           (" AND (p.category='alt_data' OR p.secondary LIKE '%alt_data%')" if cat else ""))
        by = defaultdict(list)
        for r in rows:
            by[(r["symbol"], r["name"])].append(r)
        multi = sorted([(k, v) for k, v in by.items() if len({x["slug"] for x in v}) >= 2], key=lambda kv: -len(kv[1]))
        ev, lines = [], [f"Companies that are a substantive subject (salience >= 0.15) in two or more "
                         f"{'alternative-data ' if cat else ''}projects: {len(multi)}."]
        for (sym, name), v in multi[:20]:
            lines.append(f"- **{sym}** ({name}): " + ", ".join(f"{x['slug']} ({x['mentions']})" for x in sorted(v, key=lambda x: -x["mentions"]))
                         + " " + self._cite(ev, _ev("company", f"{sym} appears in " + ", ".join(x["slug"] for x in v), claim_type="observed_fact")))
        return {"answer": "\n".join(lines), "evidence": ev}

    def h_predictive(self, q, ents):
        rows = self.db.all("""SELECT e.*, p.slug, p.name AS pname, d.url, d.path, d.title FROM experiments e LEFT JOIN projects p ON p.id=e.project_id
                              LEFT JOIN documents d ON d.id=e.document_id WHERE e.status='active' AND p.relevance='investment'""")
        scored, dropped, left = [], 0, defaultdict(int)
        for r, m, copies in self._results(rows):       # one result written to several files counts once
            t = abs(m.get("t_stat", 0) or 0)
            name = (r["name"] or "").lower()
            sig, _ = self._significant(m)
            strength = max(min(t, 12), 2.0 if sig else 0, min(abs(m.get("ic", 0) or 0), 0.3) * 30)
            if strength < 2.0:              # not significant: not a predictive result worth ranking
                continue
            if r["oos"] and (m.get("r2") is not None and m["r2"] < 0):
                continue                    # a negative out-of-sample R² is a failed forecast whatever the in-sample p-value says
            why = self._result_outcome(copies, m)   # significant, but its own words, verdict or numbers say it is no working forecast
            if why:
                left[why] += 1
                continue
            if t > 25:                      # beyond what a predictive test in these projects produces: a parse slip or a level regression
                dropped += 1
                continue
            weight = 0.5 if r["result_kind"] == "synthetic_demo" else 1.0
            weight *= 0.6 if re.search(r"exploratory|not pre-?registered", name) else 1.0
            weight *= 1.2 if (r["result_kind"] == "forecast_evaluation" or "ic" in m or "brier" in m or "hit_rate" in m) else 1.0
            scored.append((strength * weight, r, m))
        ev, lines = [], ["Predictive evidence means out-of-sample tests, so those come first; in-sample results are listed separately "
                         "because a strong in-sample statistic is not evidence that a forecast works."]

        def best_per_project(items):
            by = defaultdict(list)
            for s, r, m in items:
                by[r["pname"]].append((s, r, m))
            # strength is capped (t at 12, IC at 0.3), so ties are common: the uncapped statistic decides between them
            key = lambda x: (x[0], abs(x[2].get("ic", 0) or 0), abs(x[2].get("t_stat", 0) or 0))
            return sorted(((k, max(v, key=key), len(v)) for k, v in by.items()), key=lambda kv: -kv[1][0])

        for label, items, n_show in (("Out-of-sample", [x for x in scored if x[1]["oos"]], 8),
                                     ("In-sample or unclear (not evidence of prediction)", [x for x in scored if not x[1]["oos"]], 4)):
            ranked = best_per_project(items)
            if not ranked:
                continue
            lines.append(f"\n**{label}**")
            for pname, (s, r, m), n in ranked[:n_show]:
                ms = ", ".join(f"{k} {v:g}" for k, v in m.items() if k in ("t_stat", "p_value", "ic", "sharpe", "alpha", "hit_rate", "brier"))
                txt = f"{pname}: {truncate(r['name'], 150)} [{ms}]; {n} significant result{'s' if n != 1 else ''} in this group"
                lines.append("- " + txt + " " + self._cite(ev, _ev("experiment", txt, project=r["slug"], title=r["title"], url=r["url"],
                                                                    path=r["path"] or r["location"], line=r["line"], claim_type="model_estimate", id=r["id"])))
        notes = ["Strength = the result's t-stat (capped at 12), p < 0.05 where no t-statistic is stated, or IC; forecast "
                 "evaluations weighted up, exploratory and synthetic results down. It is a statistical ranking, not a measure of "
                 "economic value. A negative relationship (a signal that predicts lower values) counts; a trading rule's loss does "
                 "not. One result written to several files counts once."]
        reasons = {"invalid": "their author marked invalid",
                   "failed": "their own text or verdict says did not work (no edge, rejected, not supported, lost, insufficient, fragile)",
                   "loss": "are a trading rule's loss (negative return, Sharpe or alpha)",
                   "placebo": "are placebo (control) rows",
                   "few": f"rest on fewer than {MIN_OBS} observations"}
        for k, label in reasons.items():
            if left.get(k):
                notes.append(f"{left[k]} significant results that {label} were left out.")
        if dropped:
            notes.append(f"{dropped} results with |t| > 25 were left out as implausible for a predictive test.")
        notes += self._superseded_note()
        return {"answer": "\n".join(lines), "evidence": ev, "notes": notes}

    def h_search(self, q, ents):
        # a question that names a project ('What did widget-lab find?') is answered from that project's documents
        pids = set(ents.get("projects") or [])
        names = [r[0] for r in self.db.all(f"SELECT name FROM projects WHERE id IN ({','.join('?' * len(pids))}) ORDER BY name",
                                           sorted(pids))] if pids else []
        ps = self._passages(q, 10, project_ids=pids) if pids else []
        notes = []
        if pids and not ps:
            notes.append(f"Nothing in {', '.join(names)} matches the question, so these passages come from all projects.")
        scope = " in " + ", ".join(names) if ps else ""
        ev, lines = [], [f"Most relevant passages{scope} for: _{q}_"]
        for psg in ps or self._passages(q, 10):
            lines.append(f"- **{psg['project']}** / {psg['title']}" + (f" › {psg['heading'].split(' > ')[-1]}" if psg.get("heading") else "")
                         + f": {truncate(psg['text'], 220)}{_auto_tag(psg)} " + self._cite(ev, psg))
        return {"answer": "\n".join(lines), "evidence": ev, "notes": notes}


def answer(db: DB, settings, question: str, use_llm: bool | None = None) -> dict:
    return Answerer(db, settings).answer(question, use_llm)
