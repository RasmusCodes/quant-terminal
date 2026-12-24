"""Experiments and backtests: from result files, markdown result tables, hypothesis verdicts and result sentences.

Nothing is computed or filled in: a metric exists only if a file or a sentence states it. Context (result kind,
out-of-sample, costs, periods, datasets) comes from the containing document and is labelled as detected.
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field

import yaml

from . import common as C

# Synthetic data. A result is synthetic when its own row, heading path, sentence or file says so ('Synthetic checks >
# Strong signal', a 'Data: synthetic' cell, 'runs/syn-walk/summary.csv'): a real-data study often reports synthetic
# controls, tests or examples beside its main results. (A synthetic long or forward is an options position, not data.)
SYNTHETIC = re.compile(r"(synthetic(?![ -](?:long|short|forwards?|futures?|positions?|calls?|puts?|stock|straddles?))|"
                       r"toy[- ]world|toy data|fictional|made-up data|simulated data|no real data|\bplanted\b|known truth|"
                       r"(?<![a-z])syn(?![a-z]))", re.I)
# A whole document is synthetic only when it says so as a whole: a toy world or made-up data, a callout
# ('> **Synthetic data.** ...') or a sentence about all its data or results ('All results are on the synthetic ...',
# 'These figures come from ... a simulated exchange'). 'Tests run on synthetic data' says nothing about its results.
DOC_SYNTHETIC = re.compile(r"(toy[- ]world|toy data|fictional|made-up data|no real data)|"
                           r"^[ \t]*>[^\n]{0,200}\bsynthetic\b|"
                           r"\ball (?:of )?(?:the |its )?(?:data|results?|numbers|matches|experiments|figures)\b[^.\n]{0,40}"
                           r"\b(?:synthetic|simulated)\b|"
                           r"\b(?:these|the) (?:numbers|results|figures) (?:describe|come from|are from)\b[^.\n]{0,60}"
                           r"\b(?:synthetic|simulated)\b", re.I | re.M)
SIMULATION = re.compile(r"(simulat\w+|agent-based|monte carlo|discrete-event)", re.I)
LIVE = re.compile(r"(live trading|live results?|real money|real-money|in production)", re.I)
PAPER = re.compile(r"(paper[- ]trad\w+|forward test\w*|shadow trad\w+)", re.I)
BACKTEST = re.compile(r"(backtest\w*|historical (?:test|simulation)|walk-forward|net of costs|annual return|sharpe)", re.I)
FORECAST_EVAL = re.compile(r"(forecast\w*|brier|log loss|mae\b|rmse|calibrat\w+|beat rate|hit rate)", re.I)
# ('not pre-registered' and 'non-preregistered' label exploratory work, the opposite of a held-out test)
OOS = re.compile(r"(out-of-sample|out of sample|\bOOS\b|walk-forward|walk forward|hold-?out|test set|test period|post-publication|"
                 r"(?<!not )(?<!non-)(?<!non )pre-?registered|forward test|leave-one-out|unseen|after the training)", re.I)
IN_SAMPLE_ONLY = re.compile(r"(in-sample only|in sample only|full-sample fit|no holdout)", re.I)
# a write-up calling one result in-sample, in its sentence or the comment after it: 'though this was in-sample', 'this is
# an in-sample result until later data confirm it', 'the rule has no out-of-sample test yet' (not 'in-sample results set
# the window length', which is about how a parameter was chosen, nor 'data before it is in-sample', which defines a split)
IN_SAMPLE_SAID = re.compile(r"\b(?:in-sample only|in sample only|full-sample fit|no holdout|an in-sample result|"
                            r"(?<!before )(?<!after )(?<!until )(?<!since )(?<!from )(?<!than )(?<!of )(?<!to )(?<!in )"
                            r"(?<!on )(?<!at )(?<!by )(?:that|this|which|it)(?:'s| is| was) (?:still |also )?in[- ]sample\b|"
                            r"(?:the|these|its) results? (?:is|are|was|were) in[- ]sample\b|"
                            r"has no out-of-sample test|not (?:yet )?(?:been )?tested out of sample)", re.I)
# the significance bar a write-up sets itself: 'across 12 tests the Holm-adjusted bar is t = 2.87', 'clears the hurdle
# (t >= 2.5, Bonferroni)', 'reached t = 2.1, against a bar of 2.6'. The word needs a t-statistic or a multiple-testing
# word beside it: an entry threshold of 1.8 standard deviations is a trading rule.
BAR_VALUE = re.compile(r"\b(bar|hurdle|threshold|cut-?off)\b(?:\s+(?:is|of|at|was))?\s*\(?\s*((?:t|\|t\|)\s*(?:=|≥|>=|>)\s*)?"
                       r"(\d(?:\.\d+)?)(?![\d%]|\.\d)", re.I)
MULTI_TEST = re.compile(r"bonferroni|holm|šidák|sidak|multiple[- ](?:testing|comparisons?)|family-?wise|harvey|pre-?registered", re.I)
COSTS_YES = re.compile(r"(net of (?:\w+ )?costs|after (?:\w+ )?costs|transaction costs?|cost model|commission\w*|slippage|fees|"
                       r"half-spread|market impact|borrow cost|\bbps\b|costs modell?ed|costs_modeled)", re.I)
COSTS_NO = re.compile(r"(before costs|gross of costs|ignor\w+ costs|no transaction costs|costs? (?:are|were) not (?:included|modell?ed))", re.I)
HYPOTHESIS = re.compile(r"\b(H\d{1,2}[a-z]?)\b[^.\n]{0,220}?\b(not supported|supported|narrowly rejected|rejected|confirmed|failed|passed|"
                        r"inconclusive|holds|does not hold)\b", re.I)
VERDICT = re.compile(r"\bverdict\b\s*[:\-–]\s*([^.\n]{3,120})", re.I)
# a section its author labels unusable ('4.4 The original test (invalid, reported for completeness)'): what it states is
# no result, whatever its numbers ('invalidation conditions' is another word)
INVALID_SECTION = re.compile(r"\binvalid(?:ated)?\b|\b(?:superseded|discarded|retracted|do not use)\b", re.I)


def section_verdict(heading: str | None) -> str | None:
    """'invalid: <section title>' when the innermost heading of a result says the author does not stand by it."""
    last = (heading or "").split(" > ")[-1]
    return f"invalid: {C._clean_md(last)}"[:300] if INVALID_SECTION.search(last) else None


@dataclass
class Experiment:
    name: str
    source_kind: str
    metrics: dict = field(default_factory=dict)
    hypothesis: str | None = None
    verdict: str | None = None
    location: str = ""
    line: int | None = None
    variant_of: str | None = None
    extra: dict = field(default_factory=dict)


# ----------------------------------------------------------------------------------------- document context
def doc_context(text: str) -> dict:
    t = text[:200_000]
    kind = "statistical_study"
    if DOC_SYNTHETIC.search(t):
        kind = "synthetic_demo"
    elif LIVE.search(t) and not re.search(r"no live|not live|never (?:trade|traded) live|nothing here .* order", t, re.I):
        kind = "live"
    elif PAPER.search(t):
        kind = "paper"
    elif BACKTEST.search(t):
        kind = "historical_backtest"
    elif SIMULATION.search(t):
        kind = "simulation"
    elif FORECAST_EVAL.search(t):
        kind = "forecast_evaluation"
    costs = "stated" if COSTS_YES.search(t) else None
    if COSTS_NO.search(t):
        costs = "excluded" if not costs else "mixed"
    lim = None
    m = re.search(r"^#{1,4}\s*(?:limitations?|caveats?|what this (?:does not|doesn't) show|threats to validity)[^\n]*\n(.{40,1500}?)(?=^#{1,4}\s|\Z)",
                  t, re.I | re.M | re.S)
    if m:
        lim = C._clean_md(m.group(1))[:900]
    return {"result_kind": kind, "oos": bool(OOS.search(t)) and not IN_SAMPLE_ONLY.search(t), "costs": costs,
            "periods": C.periods(t), "limitations": lim,
            "preregistered": bool(re.search(r"pre-?registered|preregistered", t, re.I))}


def synthetic_result(*texts: str | None) -> bool:
    """A result's own words (row, heading path, sentence, file path) say that its data are synthetic."""
    return bool(SYNTHETIC.search(" ".join(t for t in texts if t)))


def result_kind(e: Experiment, doc_kind: str | None) -> str | None:
    """The kind of result its document (or its file) states, unless the result's own words say its data are synthetic."""
    x = e.extra or {}
    explicit = (x.get("explicit") or {}).get("result_kind")
    if explicit:
        return explicit
    if synthetic_result(e.name, x.get("statement"), x.get("row"), e.variant_of, x.get("section"), e.location):
        return "synthetic_demo"
    return doc_kind


def _section_path(section: str | None) -> list[str]:
    return [C._clean_md(p).lower() for p in (section or "").split(" > ") if p.strip()]


def stated_bars(chunks: list) -> list[dict]:
    """The t-statistic bars a document sets itself, each with the section it is stated in and its sentence."""
    out = []
    for ch in chunks:
        for _, s in C.statements(ch.text):
            for m in BAR_VALUE.finditer(s):
                value = float(m.group(3))
                explicit_t = bool(m.group(2)) or (m.group(1).lower() == "bar" and re.search(r"\bt\s*=", s[:m.start()]))
                if 1.6 <= value <= 5 and (explicit_t or MULTI_TEST.search(s)):
                    out.append({"path": _section_path(ch.heading), "value": value, "sentence": s[:400]})
    return out


def bar_for(section: str | None, bars: list[dict]) -> dict | None:
    """The bar stated in a result's own section or a section above it: the nearest one, the strictest if a section
    states several."""
    path = _section_path(section)
    hits = [b for b in bars if path[:len(b["path"])] == b["path"]]
    return max(hits, key=lambda b: (len(b["path"]), b["value"])) if hits else None


def said_in_sample(e: Experiment) -> str | None:
    """The words in which a result's write-up calls it in-sample (its sentence or the comment after it), if it does."""
    x = e.extra or {}
    for part in (e.name, x.get("statement"), e.variant_of, x.get("after")):
        m = IN_SAMPLE_SAID.search(part or "")
        if m:                                   # quoted from the start of its sentence (at most 160 characters before)
            cut = part.rfind(". ", 0, m.start())
            return part[max(cut + 2 if cut >= 0 else 0, m.start() - 160):m.end() + 60].strip()
    return None


# ----------------------------------------------------------------------------------------- results their write-up discounts
# Post hoc: a result its write-up calls post hoc, exploratory, not pre-registered or chosen after seeing the data, in its
# table row or a heading above it ('Post hoc: gadget window', 'Widget checks (exploratory)'), in its sentence before its
# first statistic ('The post-hoc gadget book earns ...') or in a comment after it ('That split was chosen after seeing
# the data'). Not a check made later ('..., and a post-hoc look at the fills agrees'), a reference to another study
# ('unlike the exploratory gadget run') or a heading that names both kinds ('Registered and exploratory widget tests').
POST_HOC = re.compile(r"\bpost[- ]hoc\b|\bexploratory\b|\b(?:not|non)[- ]?pre-?registered\b|"
                      r"\b(?:chosen|picked|selected|decided|named|added|identified)\s+after\s+(?:the fact|seeing|looking)\b", re.I)
POST_HOC_REF = re.compile(r"\b(?:without|excluding|outside|beyond|unlike|than|versus|vs\.?|other than)\b[^.;:()]{0,40}?"
                          r"\b(?:the|an?|its|their|this|that)\s+(?:post[- ]hoc|exploratory)\b", re.I)
POST_HOC_PAIR = re.compile(r"\b(?:confirmatory|(?:pre-?)?registered)\s+(?:and|&|or|vs\.?|versus)\s+(?:exploratory|post[- ]hoc)\b|"
                           r"\b(?:exploratory|post[- ]hoc)\s+(?:and|&|or|vs\.?|versus)\s+(?:confirmatory|(?:pre-?)?registered)\b",
                           re.I)
# a multiple-testing correction a write-up applies to a result: 'Holm p 0.41', 'its Bonferroni p-value is 0.84', '(Holm
# 0.66)', 'BH q 0.08', 'adjusted p = 0.2', '0.03 after Holm'. A bound ('Holm p < 0.05') states a rule or a pass. (A
# bare 'BH' or 'FDR' before a number may be a buy-and-hold figure: those need their p or q.)
ADJ_P = re.compile(r"(?:\b(?:holm|bonferroni|šidák|sidak|romano[- ]wolf|westfall[- ]young)(?:[- ](?:adjusted|corrected))?"
                   r"(?:[^.;:\d()]{0,40}?\b[pq](?:[- ]?values?)?)?|"
                   r"\b(?:hochberg|benjamini[- ]hochberg|bh|fdr)(?:[- ](?:adjusted|corrected))?[^.;:\d()]{0,40}?\b[pq](?:[- ]?values?)?|"
                   r"\b(?:adjusted|corrected)[- ][pq](?:[- ]?values?)?|\bp[_-]?adj(?:usted)?\b)"
                   r"(?:\s+(?:is|was|are|were|of))?\s*(<=|>=|=|<|>|≤|≥|≈)?\s*(\d+(?:\.\d+)?(?:e[-−]?\d+)?)(?![\d%]|\.\d)", re.I)
ADJ_P_AFTER = re.compile(r"(?<![\d.])(\d*\.\d+)\s+(?:after|with|under)\s+(?:a\s+|the\s+)?"
                         r"(?:holm|bonferroni|šidák|sidak|benjamini[- ]hochberg)\b", re.I)
# a table column of adjusted p-values: 'Holm p', 'BH q (20d)', 'p (Holm, 4 tests)', 'Romano-Wolf p', 'adj. p'; a bare
# 'Holm' or 'BH' column only beside a p column
ADJ_HEADER = re.compile(r"\b(?:holm|bonferroni|šidák|sidak|hochberg|bh|fdr|romano[- ]wolf|westfall[- ]young|adj(?:usted|\.)?|"
                        r"corrected)\b|\bp[_-]?adj\b", re.I)
# a sentence (or the part after a semicolon) that comments on the result before it: 'That does not hold for gadgets ...',
# 'With three names a side it is not significant (Holm p 0.33)'
COMMENT_LEAD = re.compile(r"^\W*(?:this|that|these|those|it|its|which)\b|^[^.;]{0,60}?\b(?:it|its)\b", re.I)
PAREN = {"(": 1, "[": 1, ")": -1, "]": -1}


def _method(text: str) -> str:
    for word, name in (("holm", "Holm"), ("bonferroni", "Bonferroni"), ("šidák|sidak", "Šidák"), ("romano", "Romano-Wolf"),
                       ("westfall", "Westfall-Young"), ("benjamini|bh", "Benjamini-Hochberg"), ("hochberg", "Hochberg"),
                       ("fdr", "FDR")):
        if re.search(rf"\b(?:{word})", text, re.I):
            return name
    return "multiple-testing"


def _first_stat(text: str) -> int | None:
    """Where the first statistic a sentence states begins (a Sharpe ratio, a t, a p-value, a return a year ...)."""
    starts = [m.start() for _, rx in C.TEXT_METRICS for m in [rx.search(text)] if m]
    return min(starts) if starts else None


def _segments(text: str, start: int) -> list[tuple[int, int]]:
    """(start, end) of the clause holding position start and of each clause after it: a clause ends at a semicolon or a
    sentence's end outside brackets ('(t 2.2; Holm p 0.3)' is one clause)."""
    depth = 0
    for ch in text[:start]:
        depth = max(0, depth + PAREN.get(ch, 0))
    out, a = [], 0
    for i, ch in enumerate(text):
        if i >= start:
            depth = max(0, depth + PAREN.get(ch, 0))
        if i < start or depth:
            continue
        if ch == ";" or (ch in ".!?" and re.match(r"\s+[A-Z(\"“*]|\s*$", text[i + 1:])):
            out.append((a, i + 1))
            a = i + 1
    if a < len(text.rstrip()):
        out.append((a, len(text)))
    return out


def _own_text(e: Experiment) -> tuple[str, str, list[str]]:
    """A result's own words: (subject, clause, comments). The subject is its sentence up to its first statistic, the
    clause runs on to the end of the clause holding that statistic, and the comments are the clauses after it that
    speak of it (COMMENT_LEAD) and state no statistic of another result; a clause stating another result ends them.
    A table result's words are its row label and cell."""
    x = e.extra or {}
    stmt = x.get("statement") or (e.name if e.source_kind in ("text", "hypothesis") else "")
    first = _first_stat(stmt)
    if first is None:
        return (stmt if e.source_kind == "report_table" else ""), stmt, []
    segs = _segments(stmt, first)
    k = next((j for j, (a, b) in enumerate(segs) if a <= first < b), len(segs) - 1)
    clause = stmt[:segs[k][1]] if segs else stmt
    rest = [stmt[a:b].strip() for a, b in segs[k + 1:]]
    after = x.get("after") or ""
    rest += [after[a:b].strip() for a, b in _segments(after, 0)] if after else []
    own = {n: f"{v:.3g}" for n, v in e.metrics.items() if isinstance(v, (int, float))}
    comments = []
    for seg in rest:
        stats = C.text_metrics(seg)
        if any(n != "p_value" and own.get(n) != f"{v:.3g}" for n, v in stats.items()):
            break                                         # another result's statistics
        if COMMENT_LEAD.search(seg):
            comments.append(seg)
    return stmt[:first], clause, comments


def _quote(text: str, m) -> str:
    cut = text.rfind(". ", 0, m.start())
    return text[max(cut + 2 if cut >= 0 else 0, m.start() - 160):m.end() + 60].strip()


def _post_hoc_in(text: str | None, bare: bool = False):
    """The first word of text that calls something post hoc (POST_HOC), if any; with bare, not one in brackets."""
    if not text or POST_HOC_PAIR.search(text):
        return None
    refs = [r.span() for r in POST_HOC_REF.finditer(text)]
    for m in POST_HOC.finditer(text):
        if any(a <= m.start() < b for a, b in refs):
            continue
        depth = 0
        for ch in text[:m.start()] if bare else "":
            depth = max(0, depth + PAREN.get(ch, 0))
        if not depth:
            return m
    return None


def _row_label(e: Experiment) -> str:
    """A table result's own row label: its name after '<heading> — ' (a name is cut at 200 characters)."""
    head = f"{e.variant_of or 'Table'} — "
    return e.name[len(head):] if e.name.startswith(head) else "" if head.startswith(e.name) else e.name


LABEL_STOP = {"the", "an", "of", "and", "or", "with", "without", "ex", "excluding", "in", "on", "at", "to", "for", "by",
              "from", "vs", "only", "all", "every"}


def _label_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9][a-z0-9.+/-]*", text.lower()) if len(w) > 1 and w not in LABEL_STOP}


def said_post_hoc(e: Experiment) -> tuple[str, str] | None:
    """(the words, where) in which a result's write-up calls it post hoc or exploratory, if it does: 'row' for its own
    table row, 'section' for a heading above it, 'sentence' for its own sentence or a comment on it. A heading does not
    count for a result marked as a reference (link_restatements). A comment counts only when it says so of the result,
    not in brackets after another clause ('But it leans on two names, and its edge came from one quarter
    (exploratory).')."""
    x = e.extra or {}
    if e.source_kind == "report_table" and _post_hoc_in(_row_label(e)):
        return C._clean_md(e.name)[:300], "row"
    if not x.get("reference"):
        for part in (x.get("section"), e.variant_of):
            for seg in (part or "").split(" > "):
                if _post_hoc_in(seg):
                    return C._clean_md(seg)[:300], "section"
    subject, _, comments = _own_text(e)
    m = _post_hoc_in(subject)
    if m:
        return _quote(subject, m)[:300], "sentence"
    for seg in comments:
        if _post_hoc_in(seg, bare=True):
            return seg[:300], "sentence"
    return None


def _adjusted(m, text: str, method: str | None = None) -> dict | None:
    """An adjusted p-value read by ADJ_P (or a table cell), if it is one: {'method', 'p', 'p_text', 'bound', 'quote'}."""
    bound, raw = (m.group(1), m.group(2)) if m.re is ADJ_P else (None, m.group(1))
    v = C.to_float(raw.replace("−", "-"))
    if v is None or not 0 <= v <= 1:
        return None
    return {"method": method or _method(m.group(0)), "p": v, "p_text": raw, "bound": bound, "quote": _quote(text, m)[:300]}


def stated_corrections(e: Experiment) -> list[dict]:
    """The multiple-testing corrections a result's write-up states for it: in an adjusted-p column of its table row, or
    in its own clause or a comment on it (the first one each states)."""
    x = e.extra or {}
    out = list(x.get("adjusted_p") or [])
    _, clause, comments = _own_text(e)
    for text in [clause] + comments:
        hits = sorted((m for rx in (ADJ_P, ADJ_P_AFTER) for m in rx.finditer(text)), key=lambda m: m.start())
        a = next((a for m in hits for a in [_adjusted(m, text)] if a), None)
        if a:
            out.append(a)
            break
    return out


def _adjusted_cols(header: list[str], cur: dict) -> list[int]:
    """A table's columns of adjusted p-values: a header that names a correction and a p or q ('Holm p', 'BH q (20d)',
    'Romano-Wolf p', 'adj. p', 'p (Holm, 4 tests)'), or only a correction ('Holm', 'BH') beside a p column. Not a column
    that states something else first ('Gap (t; Holm p)')."""
    has_p = any(n == "p_value" and not ADJ_HEADER.search(C._clean_md(header[k])) for k, n in cur.items())
    out = []
    for k, h in enumerate(header):
        clean = C._clean_md(h)
        base = _strip_unit(clean)
        if not k or len(base) > 30:
            continue
        if re.fullmatch(r"[pq](?:[- ]?values?)?", base, re.I) and ADJ_HEADER.search(clean):
            out.append(k)
        elif ADJ_HEADER.search(base) and (re.search(r"(?:^|[\s_-])[pq](?:[- ]?values?)?$", base, re.I)
                                          or re.fullmatch(r"p[_-]?adj(?:usted)?", base, re.I)):
            out.append(k)
        elif has_p and re.fullmatch(r"holm|bonferroni|šidák|sidak|hochberg|bh|fdr|romano[- ]wolf|westfall[- ]young", base, re.I):
            out.append(k)
    return out


def _adjusted_cells(cells: list[str], header: list[str], cols: list[int], src: int | None = None,
                    cur: dict | None = None) -> list[dict]:
    """The adjusted p-value of a table row in its adjusted-p columns ('< 0.001', '0.41'), the first one stated. A table
    with a group of such columns for each statistic ('Gap [95%] | p | Holm p | IC gap (t) | Holm p') gives a row the
    group of the column its t or p came from (src): the group right after it, with only p or t columns between, or the
    rest of the group src is in. A row whose group is unclear gets none."""
    cur = cur or {}
    groups: list[list[int]] = []
    for k in cols:                                         # columns with only p columns between them are one group
        if groups and all(cur.get(j) == "p_value" for j in range(groups[-1][-1] + 1, k)):
            groups[-1].append(k)
        else:
            groups.append([k])
    if len(groups) > 1:
        if src is None:
            return []
        g = next((g for g in groups if g[-1] >= src and (src in g or all(cur.get(j) in ("t_stat", "p_value")
                                                                        for j in range(src + 1, g[0])))), None)
        cols = [k for k in g if k >= src] if g else []
    for k in cols:
        text = C._clean_md(cells[k])
        m = re.match(r"\s*(<=|>=|<|>|≤|≥|=)?\s*(\d+(?:\.\d+)?(?:e[-−]?\d+)?)(?![\d%]|\.\d)", text, re.I)
        v = C.to_float(m.group(2).replace("−", "-")) if m else None
        if v is not None and 0 <= v <= 1:
            col = C._clean_md(header[k])
            return [{"method": _method(col), "p": v, "p_text": m.group(2), "bound": m.group(1), "quote": f"{col} {text}"[:300]}]
    return []


def failed_correction(e: Experiment) -> dict | None:
    """The correction its write-up states for a result when the adjusted p-value is 0.05 or more ('Holm p 0.41'): a bound
    below ('Holm p < 0.10') is no failure."""
    for a in stated_corrections(e):
        if a.get("bound") not in ("<", "<=", "≤") and a["p"] >= 0.05 and not (a.get("bound") in (">", ">=", "≥") and a["p"] < 0.05):
            return a
    return None


def _numbers(text: str) -> set[str]:
    return {f"{abs(float(n)):.3g}" for n in re.findall(r"\d+\.\d+", text or "")}


def link_restatements(exps: list[Experiment]) -> None:
    """Results of one document that restate each other. A table row under an exploratory heading that repeats a row of
    its document outside that part (the full book beside the same book without two names: every number of it, two or
    more, in a row whose label shares a word with its own) is a reference to it, not a post hoc result: it gets
    extra['reference'] = True and the heading does not count (said_post_hoc). A sentence that restates a table row
    passes on what it says of the result: the row gets extra['restated'] = [{'line', 'post_hoc', 'correction'}]. A
    sentence restates a row when every statistic it states is the row's and another number of its clause is in the row
    ('Paired buys: 15.2% alpha, t +2.71' and the row '... | 15.2% | +2.71 | ...'). Only what the sentence itself says
    passes on, not its heading."""
    tables = [r for r in exps if r.source_kind == "report_table"]
    homes = [r for r in tables if not said_post_hoc(r)]
    for r in tables:
        ph = said_post_hoc(r)
        own = {k: f"{v:.3g}" for k, v in r.metrics.items() if isinstance(v, (int, float))}
        if not ph or ph[1] != "section" or len(own) < 2 or not set(own) - {"n_obs"}:
            continue
        words = _label_words(_row_label(r))
        for h in homes:
            hm = {k: f"{v:.3g}" for k, v in h.metrics.items() if isinstance(v, (int, float))}
            if all(hm.get(k) == v for k, v in own.items()) and words & _label_words(_row_label(h)):
                r.extra["reference"] = True
                break
    for t in exps:
        if t.source_kind not in ("text", "hypothesis") or not tables:
            continue
        ph = said_post_hoc(t)
        ph = ph[0] if ph and ph[1] == "sentence" else None
        fc = failed_correction(t)
        stats = {k: f"{v:.3g}" for k, v in t.metrics.items() if isinstance(v, (int, float)) and k != "n_obs"}
        if not (ph or fc) or not stats:
            continue
        others = _numbers(_own_text(t)[1]) - {f"{abs(float(v)):.3g}" for v in stats.values()}
        for r in tables:
            rm = {k: f"{v:.3g}" for k, v in r.metrics.items() if isinstance(v, (int, float))}
            if all(rm.get(k) == v for k, v in stats.items()) and others & _numbers((r.extra or {}).get("row") or ""):
                r.extra.setdefault("restated", []).append({"line": t.line, "post_hoc": ph, "correction": fc})


# ----------------------------------------------------------------------------------------- results files
def _flatten(d, prefix="", depth=0, out=None):
    out = {} if out is None else out
    if depth > 3:
        return out
    if isinstance(d, dict):
        for k, v in d.items():
            _flatten(v, f"{prefix}.{k}" if prefix else str(k), depth + 1, out)
    elif isinstance(d, (int, float)) and not isinstance(d, bool):
        out[prefix] = float(d)
    return out


LIMITS = {"t_stat": (-40, 40), "p_value": (0, 1), "sharpe": (-8, 15), "ic": (-1, 1), "hit_rate": (0, 100), "r2": (-5, 1),
          "brier": (0, 1), "auc": (0, 1), "accuracy": (0, 100), "corr": (-1, 1)}


def plausible_metric(name: str, v: float) -> bool:
    """Reject values that cannot be the named statistic (a parsing slip, not a result)."""
    lo, hi = LIMITS.get(name, (float("-inf"), float("inf")))
    return lo <= v <= hi


def file_verdict(d) -> str | None:
    """The verdict a results file states for itself ({"verdict": "no-edge", "verdict_reason": "..."}), at its top level or
    under 'report' (a validation report), with the reason when there is one."""
    if not isinstance(d, dict):
        return None
    for node in (d, d.get("report")):
        if isinstance(node, dict) and isinstance(node.get("verdict"), str) and node["verdict"].strip():
            reason = node.get("verdict_reason")
            v = node["verdict"].strip()
            return (f"{v}: {reason.strip()}" if isinstance(reason, str) and reason.strip() else v)[:300]
    return None


def _metrics_from_flat(flat: dict) -> dict:
    metrics = {}
    for k, v in flat.items():
        name = C.metric_name(k.split(".")[-1])
        if name and name not in metrics and plausible_metric(name, v):
            metrics[name] = v
    return metrics


SDK_LOG_PATH = "results/terminal_experiments.json"     # where terminal_sdk.log_experiment writes
SDK_LOG_MAX = 500


def is_sdk_log(rel: str) -> bool:
    """The project's own SDK log: results/terminal_experiments.json at its root (where terminal_sdk.log_experiment writes).
    A copy elsewhere (a web terminal's download folder, a website's published app) is an ordinary results file, so its
    entries are neither counted twice nor filed under the project that holds the copy."""
    return rel.replace("\\", "/").lower().removeprefix("./") == SDK_LOG_PATH


def from_results_file(rel: str, fmt: str, raw: str) -> tuple[list[Experiment], list[dict]]:
    """Return (experiments, strategy registry entries).

    The SDK's own log (results/terminal_experiments.json at the project root, every entry a dict with a name and a
    metrics dict) is read exactly as stated: each entry is one result, also when it is judged by counts ('7 of 9 cases')
    rather than by a statistic the terminal names. Its verdict states the result, and no statistic is made up for it; up
    to SDK_LOG_MAX entries are read. Other results files, copies of the log elsewhere included, keep the stricter rule:
    a result needs a statistic."""
    exps: list[Experiment] = []
    strategies: list[dict] = []
    stem = rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    sdk_log = False
    try:
        if fmt in ("json", "yaml", "yml"):
            data = json.loads(raw) if fmt == "json" else yaml.safe_load(raw)
        else:
            data = None
    except Exception:
        return exps, strategies
    if isinstance(data, dict):
        m = _metrics_from_flat(_flatten(data))
        if len([k for k in m if k not in ("n_obs", "volatility", "corr", "beta")]) >= 2:
            exps.append(Experiment(name=str(data.get("name") or data.get("label") or data.get("id") or stem), source_kind="results_file",
                                   metrics=m, location=rel, verdict=file_verdict(data)))
        # dict of variants: {"variant": {"sharpe": ..}}
        elif all(isinstance(v, dict) for v in data.values()) and 1 < len(data) <= 60:
            for k, v in data.items():
                mm = _metrics_from_flat(_flatten(v))
                if len([x for x in mm if x not in ("n_obs", "volatility", "corr", "beta")]) >= 2:
                    exps.append(Experiment(name=f"{stem}: {k}", source_kind="results_file", metrics=mm, location=rel, variant_of=stem,
                                           verdict=file_verdict(v)))
    elif isinstance(data, list) and data and all(isinstance(x, dict) for x in data[:50]):
        keys = set().union(*[set(x) for x in data[:50]])
        sdk_log = is_sdk_log(rel) and all(isinstance(x, dict) and isinstance(x.get("metrics"), dict)
                                          and str(x.get("name") or "").strip() for x in data)
        if {"id", "label"} & keys and ({"description", "family", "note"} & keys):
            for x in data[:200]:
                strategies.append({"key": str(x.get("id") or x.get("label")), "name": str(x.get("label") or x.get("id")),
                                   "family": x.get("family"), "description": x.get("description"),
                                   "costs_modeled": x.get("costs_modeled"), "first": x.get("first"), "last": x.get("last")})
        for x in data[:SDK_LOG_MAX if sdk_log else 60]:
            mm = _metrics_from_flat(_flatten(x.get("metrics", x) if isinstance(x.get("metrics"), dict) else x))
            if sdk_log or (len([k for k in mm if k not in ("n_obs", "volatility", "corr", "beta")]) >= 1
                           and (len(mm) >= 2 or "metrics" in x)):
                label = x.get("label") or x.get("name") or x.get("id") or x.get("strategy") or x.get("model")
                explicit = {k: x[k] for k in ("oos", "costs", "result_kind", "hypothesis", "verdict", "period", "dataset") if k in x}
                exps.append(Experiment(name=f"{stem}: {label}" if label else stem, source_kind="results_file", metrics=mm,
                                       location=rel, variant_of=stem, hypothesis=explicit.get("hypothesis"),
                                       verdict=explicit.get("verdict"), extra={"explicit": explicit} if explicit else {}))
    if fmt in ("csv", "tsv"):
        exps += _from_csv(rel, raw, stem, "\t" if fmt == "tsv" else ",")
    return exps[:SDK_LOG_MAX if sdk_log else 80], strategies


def _from_csv(rel: str, raw: str, stem: str, delim: str) -> list[Experiment]:
    try:
        rows = list(csv.reader(io.StringIO(raw), delimiter=delim))
    except csv.Error:
        return []
    if len(rows) < 2 or len(rows) > 202:
        return []
    header = rows[0]
    mcols = {i: C.metric_name(h) for i, h in enumerate(header) if C.metric_name(h)}
    strong = [i for i, n in mcols.items() if n not in ("n_obs", "volatility", "corr", "beta")]
    if not strong:
        return []
    label_col = next((i for i, h in enumerate(header) if i not in mcols and re.search(r"(name|label|strategy|model|variant|book|id|signal|method|spec|test)", h, re.I)), 0)
    out = []
    for r in rows[1:61]:
        if len(r) != len(header):
            continue
        metrics = {}
        for i, n in mcols.items():
            v = C.to_float(r[i])
            if v is not None and n not in metrics and plausible_metric(n, v):
                metrics[n] = v
        if len([k for k in metrics if k not in ("n_obs", "volatility", "corr", "beta")]) >= 1 and len(metrics) >= 2:
            out.append(Experiment(name=f"{stem}: {r[label_col]}", source_kind="results_file", metrics=metrics, location=rel, variant_of=stem))
    return out


# ----------------------------------------------------------------------------------------- markdown tables
TABLE_ROW = re.compile(r"^\s*\|(.+)\|\s*$")
# Statistics a cell states in words ('0.31 (t 12)', '+2.15%, t = 2.80', '+6.1% (alpha t 2.2)', '-0.12 (p = 0.37)',
# 'Holm p < 0.001'). A lone 't' followed by a space or '=' is a t-statistic; '(t+1)' and 't^2' are formulas, 'T = 1.5' a
# maturity, 'pp' a unit.
CELL_T = re.compile(r"(?<![\w.^/])t(?:-stat(?:istic)?s?)?(?:\s*[=:]\s*|\s+(?:of\s+)?)([-+−–]?\d+(?:\.\d+)?)(?![\d.]*%)(?![\w.])")
CELL_P = re.compile(r"(?<![\w.])p(?:-value)?(?:\s*([=<≤:])\s*|\s+(?:of\s+)?)(0?\.\d+|1(?:\.0+)?|\d(?:\.\d+)?[eE][-−]\d+)(?![\w.])")
# ... but not inside a formula ('p = 1 - PSR(0)'), at a point in time ('including t = 0', 'at t = 1') or in a rule
# ('traded only when the p-value < 0.05')
FORMULA_AFTER = re.compile(r"\s*[-+*/×÷^·]\s*(?:[A-Z(]|[a-z]\w*\()")
TIME_BEFORE = re.compile(r"\b(?:at|from|to|until|till|including|after|before|time|step|period|date|day|when|where|if)\s*$", re.I)
RULE_BEFORE = re.compile(r"\b(?:when|if|unless|only|requires?|required|threshold|cut-?off|must|should|needs?)\b", re.I)
HEADER_T = re.compile(r"\(\s*t(?:-stat(?:istic)?)?\s*\)", re.I)        # 'Alpha per year (t)': cells read '+1.5% (1.21)'
PAREN_T = re.compile(r"^[^()]*?\(\s*([-+−–]?\d+(?:\.\d+)?)\s*[,;)]")
# the number a cell opens with, when a unit, a bracket or a comparison follows it: '6.5 pp (t 4.4)', '0.512 vs 0.488',
# '−0.021 (t −1.35)'; not '12/12' or '3 data feeds', which are counts
LEAD_NUM = re.compile(r"^[\s~≈]*([-+−–]?)\$?(\d[\d,]*(?:\.\d+)?)(?![\d,.]*\s*/)"
                      r"(?=\s*(?:%|pp\b|bps?\b|x\b|×|percentage points?\b|points?\b|cents?\b|c\b|nats?\b|bits?\b)"
                      r"|\s*(?:$|[(\[,;:±→]|->|vs\.?(?!\w)|versus\b|per\b|a year\b|on\b|in\b|over\b|against\b|relative\b))", re.I)
LEAD_COUNT = re.compile(r"^[\s~≈]*\$?(\d[\d,]*(?:\.\d+)?)")
# the statistic a row label or column header names, when it names exactly one ('Rank IC, full model' -> ic)
NAMED = [("ic", re.compile(r"\b(?:rank\s+)?IC\b|(?i:\binformation coefficient\b)")), ("sharpe", re.compile(r"\bsharpe\b", re.I)),
         ("alpha", re.compile(r"\balpha\b", re.I)), ("hit_rate", re.compile(r"\b(?:hit|win)\s+rate\b", re.I)),
         ("cagr", re.compile(r"\bCAGR\b")), ("r2", re.compile(r"\bR(?:²|\^2)|\bR2\b|\br-squared\b", re.I)),
         ("brier", re.compile(r"\bbrier\b", re.I)), ("auc", re.compile(r"\bAUC\b"))]
ANNUAL = re.compile(r"\b(?:return|mean)\b[^|]{0,20}?\b(?:per year|a year|annual(?:i[sz]ed)?)\b|\bannual(?:i[sz]ed)? (?:return|mean)\b", re.I)
# a label that compares two things states a difference, whatever statistic it names ('Δ IC from adding build')
CONTRAST = re.compile(r"Δ|\s[−–-]\s|\bminus\b|\bdifference\b|\bvs\.?\b|\bversus\b|\bchange\b|\bgap\b", re.I)
# a verdict a cell opens with ('**Supported:** +2.7% a year', 'Rejected, narrowly: ...', 'opposite direction')
TABLE_VERDICT = re.compile(r"^(not supported|supported|rejected|confirmed|pass(?:e[sd])?|holds?|does not hold|prediction failed|failed|"
                           r"opposite direction|wrong sign|null|not significant|inconclusive|no[- ]edge)\b"
                           r"(,[^:;.()]{1,30}|\s\([^:;.()]{1,30}\))?[\s:;.]*", re.I)
VERDICT_HEADER = re.compile(r"^(?:verdict|conclusion|outcome|decision)\b", re.I)
LABEL_HEADER = re.compile(r"^(?:hypothes\w*|question|test|description|claim|rule|falsifier|contrast|comparison|measure|statistic)\b", re.I)
# columns that hold no result: what was expected or planned, rules and conventions, sources and commentary
SKIP_HEADER = re.compile(r"\b(?:expect\w*|predict(?:ion|ed)?|prior|threshold|target|plan(?:ned)?|sources?|notes?|citations?|"
                         r"references?|definitions?|construction|criteri(?:on|a)|link|url|path|conventions?|formulas?|caveats?|"
                         r"comments?|remarks?|interpretation|meaning|limitations?)\b"
                         r"|\b(?:when|if)\s*$"                                    # 'Passes when'
                         r"|^(?:candidates?|rules?|conditions?|assumptions?|parameters?|settings?|inputs?|how\b.*|why\b.*|"
                         r"method|implementation|files?|code|commands?|scripts?|config\w*)$", re.I)
OLD_HEADER = re.compile(r"\b(?:first run|first look|published|original|second look|as first|before)\b", re.I)    # next to a 'Corrected' column
# a column header that names nothing beyond the statistic: a row read only from it needs no '— t (NW)'
BARE_STAT = re.compile(r"t|p|t-?stat(?:istic)?s?|t[-_ ]?value|p-?val(?:ue)?s?|nw[-_ ]t|t[-_ ]nw|tstat", re.I)
ESTIMATE_HEADER = re.compile(r"^(?:estimate|effect|coefficient|difference)\b", re.I)
# a column header that says nothing about what its cells measure: a result's name needs no '— Result'
GENERIC_HEADER = re.compile(r"(?:results?|values?|findings?|answers?|outcomes?|evidence|estimates?|statistics?|numbers?|"
                            r"figures?|summary|details?|what (?:it|we|i) found)?", re.I)
STRONG_NAMED = C.RETURN_METRICS | {"ic", "hit_rate", "brier", "r2"}
# A column that names a statistic and a variant of its row: 'IC core' | 'IC +gadget' | 't core' | 't +gadget', 'Live
# Sharpe' | 'Paper Sharpe', 'MAE train' | 'MAE holdout', 'Net Sharpe, low fees' | 'Net Sharpe, high fees'. Each variant
# of a row is a result of its own (_variant_grid). A figure before costs, a comparison, a dispersion, the bound of an
# interval or a rate names no variant ('Gross Sharpe, day 2', 'DM t vs widget model', 'PnL s.d. over runs',
# 'Sharpe lo' | 'Sharpe hi', 'Sharpe p95', 'PnL per trade').
VARIANT_STATS = C.RETURN_METRICS | {"ic", "hit_rate", "brier", "r2", "mae", "rmse", "mape", "auc", "log_loss", "accuracy"}
VARIANT_UNIT = re.compile(r"[$€£×x]|bps?|pp|cents?|usd", re.I)
VARIANT_COST = re.compile(r"net|net of costs|(?:after|before) costs?", re.I)
VARIANT_NOT = re.compile(r"\b(?:s\.?d|s\.?e|std|stdev|ci|sign|share|drag|bounds?)\b|^(?:per|each|an?)\b|"
                         r"^(?:lo|hi|lower|upper|lb|ub|min|max|[pq]\d{1,3}|\d{1,2}(?:\.\d+)?(?:th)?)$", re.I)
# the sample a variant is measured on: a training, development or validation sample is no out-of-sample test
SAMPLE_IN = re.compile(r"is|in[- ]sample|train(?:ing)?|dev(?:elopment)?|fit|estimation|calibration|formation|val(?:idation)?", re.I)
SAMPLE_OUT = re.compile(r"oos|out[- ]of[- ]sample|test(?:ing)?(?: set| split| period)?|hold-?out|forward", re.I)


def table_verdict(text: str) -> tuple[str | None, str]:
    """(verdict, rest of the cell) for a cell that opens with its verdict, in the words the answers read:
    'supported', 'rejected', 'rejected, narrowly', 'rejected: opposite direction', 'inconclusive'."""
    m = TABLE_VERDICT.match(text)
    if not m:
        return None, text
    w = m.group(1).lower()
    base = ("supported" if w in ("supported", "confirmed", "pass", "passes", "passed", "hold", "holds")
            else "inconclusive" if w == "inconclusive" else "rejected")
    plain = base == "supported" or w in ("rejected", "inconclusive", "not supported", "failed", "does not hold")
    return ((base if plain else f"{base}: {w}") + (m.group(2) or "").rstrip())[:120], text[m.end():]


def _named(text: str) -> str | None:
    found = [k for k, rx in NAMED if rx.search(text)]
    if len(found) == 1:
        return found[0]
    return "ann_return" if not found and ANNUAL.search(text) else None


def _stat(rx: re.Pattern, text: str) -> re.Match | None:
    """The first t (CELL_T) or p (CELL_P) the text states as a result: not part of a formula, a point in time or a rule."""
    for m in rx.finditer(text):
        before = text[:m.start()]
        if FORMULA_AFTER.match(text, m.end()) or TIME_BEFORE.search(before):
            continue
        if rx is CELL_T and m.group(1).lstrip("+-−–") == "0":         # 't = 0' is a start date, not a statistic
            continue
        if rx is CELL_P and m.group(1) in ("<", "≤") and RULE_BEFORE.search(re.split(r"[;(]|\.\s", before)[-1]):
            continue
        return m
    return None


def _cell_stats(text: str, header: str) -> dict:
    """t, p and the statistics the cell names in words ('net Sharpe 0.47, t 1.62 (p 0.06)')."""
    m = {k: v for k, v in C.text_metrics(text).items() if k not in ("t_stat", "p_value")}
    tm = _stat(CELL_T, text) or (PAREN_T.match(text) if HEADER_T.search(header) else None)
    t = C.to_float(tm.group(1)) if tm else None
    if t is not None and plausible_metric("t_stat", t):
        m["t_stat"] = t
    pm = _stat(CELL_P, text)
    p = C.to_float(pm.group(2)) if pm else None
    if p is not None and plausible_metric("p_value", p):
        m["p_value"] = p
    return m


# a measured value, not a label: '0.47', '+2.6%', '0.120 [0.041, 0.199]', '+125 (2.15)' (whole numbers such as a fund
# size or a horizon can label a row)
MEASURED = re.compile(r"[\s~≈]*[-+−–]?\$?(?:\d[\d,]*\.\d+|\d[\d,]*\s*%|\d[\d,]*(?=\s*[\[(]))(?:\s*(?:%|pp|bps?|x|×))?(?:\s*[\[(].*)?")
# ... unless its header names a setting the rows vary: a fund size, a window, a horizon ('aum_usd': '1000000000.0')
GRID_HEADER = re.compile(r"\b(?:aum|size|capacity|capital|fund|notional|window|period|horizon|lag|leverage|scenario|universe)s?\b|\busd$",
                         re.I)


def _distinguishing_cols(rows: list[list[str]], label_cols: list[int], exclude: set, header: list[str]) -> list[int]:
    """When rows repeat a label ('Correlation within industry' twice), the columns of short labels, left to right, that
    tell them apart ('full' / 'headline'; 'dev', 'Backlog growth'; a fund size), at most three: they join the label in
    brackets."""
    labels = [tuple(t[j] for j in label_cols) for t in rows]
    picked: list[int] = []
    for j in range(1, len(rows[0]) if rows else 0):
        if len(set(labels)) == len(labels) or len(picked) == 3:
            break
        if j in label_cols or j in exclude:
            continue
        cells = [t[j] for t in rows]
        grid = GRID_HEADER.search(C._clean_md(header[j]).replace("_", " "))
        if not all(0 < len(c) <= 40 for c in cells) or (not grid and sum(bool(MEASURED.fullmatch(c)) for c in cells) * 2 > len(cells)):
            continue
        if len(set(zip(labels, cells))) > len(set(labels)):
            picked.append(j)
            labels = [lab + (c,) for lab, c in zip(labels, cells)]
    return picked


def _label_part(cell: str, head: str) -> str:
    """A distinguishing cell as it joins a label: a measured-looking number says what it is ('aum_usd 1,000,000,000';
    a year or a count stays as it is)."""
    v = C.to_float(cell) if re.fullmatch(r"[-+]?\d[\d,]*\.\d+", cell.strip()) else None
    if v is None:
        return cell
    return f"{C._clean_md(head)} {v:,.0f}" if v == int(v) and abs(v) >= 1000 else f"{C._clean_md(head)} {cell.strip()}"


def _old_cols(clean: list[str]) -> set[int]:
    """Next to a 'Corrected' column, the first run's columns ('First look | Difference | Holm p | Corrected run | ...'):
    those whose header says so, and those from the first of them up to the corrected column. They hold no result."""
    norm = [h.replace("_", " ") for h in clean]
    c = next((j for j, h in enumerate(norm) if j and re.search(r"\bcorrect", h, re.I)), None)
    if c is None:
        return set()
    old = {j for j, h in enumerate(norm) if j and OLD_HEADER.search(h)}
    first = min(old, default=c)
    return old | set(range(first, c))


def _inline_table(heading: str, header: list[str], body: list, mcols: dict, rel: str, max_rows: int,
                  skip: set = frozenset()) -> list[Experiment]:
    """A table whose header names no statistic. A cell is a result when it states a t-statistic or a p-value (or two named
    statistics); the row label (and a 'Hypothesis' or 'Test' column) names it, a 'Verdict' column or the cell's own
    opening word gives its verdict. Columns of expectations, sources or notes hold no result, and next to a 'Corrected'
    column the first-run figures are not results either; nor do the columns in skip (a table's variant columns, read
    by _variant_results). The number a cell opens with is the statistic the label (or else the header) names, otherwise
    an 'estimate'. A result's name carries its column's header unless the header says nothing ('Result')."""
    clean = [C._clean_md(h) for h in header]
    vcol = next((j for j, h in enumerate(clean) if j and VERDICT_HEADER.match(h)), None)
    label_cols = [0] + ([1] if len(clean) > 2 and LABEL_HEADER.match(clean[1]) else [])
    old = _old_cols(clean)
    ncols = {j for j, n in mcols.items() if n == "n_obs"}
    ecol = next((j for j, h in enumerate(clean) if j and ESTIMATE_HEADER.match(h)), None)
    values = [j for j in range(1, len(clean)) if j not in label_cols and j != vcol and j not in ncols and j != ecol
              and not SKIP_HEADER.search(clean[j]) and not SKIP_HEADER.search(_strip_unit(clean[j])) and j not in old
              and j not in skip]
    rows = []
    for ln, cells in body[:max_rows]:
        if len(cells) != len(header):
            continue
        texts = [C._clean_md(c) for c in cells]
        found = {}
        for j in values:
            verdict, rest = table_verdict(texts[j])
            stats = _cell_stats(rest, clean[j])
            if {"t_stat", "p_value"} & stats.keys() or len(STRONG_NAMED & stats.keys()) >= 2:
                found[j] = (verdict, rest, stats)
        if found:
            rows.append((ln, texts, found))
    if not rows:
        return []
    stat_cols = {j for _, _, f in rows for j in f}
    multi = len(stat_cols) > 1
    extra = _distinguishing_cols([t for _, t, _ in rows], label_cols, set(mcols) | stat_cols | {vcol, ecol}, clean)
    out = []
    for ln, texts, found in rows:
        label = ": ".join(texts[j] for j in label_cols if texts[j]) or f"row {ln}"
        if extra:
            label += f" ({', '.join(_label_part(texts[j], clean[j]) for j in extra)})"
        hyp = re.match(r"(H\d{1,2}[a-z]?(?:-[a-z0-9]+)*)\b", label, re.I)
        row_verdict = section_verdict(heading) or (table_verdict(texts[vcol])[0] if vcol is not None else None)
        for j, (verdict, rest, stats) in found.items():
            metrics = dict(stats)
            lead = LEAD_NUM.match(rest)
            v = C.to_float(lead.group(1) + lead.group(2)) if lead else None
            if v is None and ecol is not None:
                lead = LEAD_NUM.match(texts[ecol])
                v = C.to_float(lead.group(1) + lead.group(2)) if lead else None
            # (a named statistic already read from the cell is not stated twice; a t-statistic of the same size is
            # another number: '+0.1% (0.1)' under 'Alpha per year (t)')
            if v is not None and v not in [x for k, x in metrics.items() if k not in ("t_stat", "p_value")]:
                key = (None if CONTRAST.search(label) else _named(label)) or _named(clean[j]) or "estimate"
                metrics.setdefault(key if key == "estimate" or plausible_metric(key, v) else "estimate", v)
            for k in ncols:
                n = LEAD_COUNT.match(texts[k])
                if n and C.to_float(n.group(1)) is not None:
                    metrics.setdefault("n_obs", C.to_float(n.group(1)))
            named = multi or not GENERIC_HEADER.fullmatch(_strip_unit(clean[j]))
            col = f" — {clean[j]}" if named and clean[j] else ""
            out.append(Experiment(name=f"{heading or 'Table'} — {label}{col}"[:200], source_kind="report_table", metrics=metrics,
                                  hypothesis=hyp.group(1).upper() if hyp else None, verdict=row_verdict or verdict,
                                  location=rel, line=ln, variant_of=heading or None,
                                  extra={"columns": header[:12], "statement": f"{label}{f' ({clean[j]})' if col else ''}: {texts[j]}"[:600],
                                         "row": " | ".join(texts)}))
    return out


def _contrast(text: str) -> bool:
    t = C._clean_md(text).replace("_", " ")
    return bool(CONTRAST.search(t) or re.search(r"\bdiff\b", t, re.I))


def _result_cols(header: list[str], mcols: dict) -> dict:
    """The columns that state a row's statistics, in column order. A statistic stated before and after costs is the net
    column's ('Sharpe (gross) | Sharpe (net)', 'sharpe_gross | sharpe_net'). A t column named after another column
    ('IC_beat | IC_beat_t') is that column's t: when that column's header names a statistic ('IC') the row has, it is
    read as that statistic, so the t does not stand next to another one ('MAPE')."""
    hn = {k: C._clean_md(h).replace("_", " ") for k, h in enumerate(header)}
    out = {k: n for k, n in mcols.items()
           if not (re.search(r"\bgross\b", hn[k], re.I)
                   and any(n2 == n and k2 != k and re.search(r"\bnet\b", hn[k2], re.I) for k2, n2 in mcols.items()))}
    for k, n in list(out.items()):
        if n != "t_stat":
            continue
        h = C._clean_md(header[k])
        base = re.sub(r"[\s_\-]+t(?:[-_ ]?stat(?:istic)?s?)?$", "", h, flags=re.I).lower()
        j = next((j for j, x in enumerate(header) if j != k and base != h.lower() and C._clean_md(x).lower() == base), None)
        if j is None or j in out or _contrast(hn[j]):
            continue
        m = _named(hn[j])
        if m and m not in out.values():
            out[j] = m
    return dict(sorted(out.items()))


def _metric_row(cells: list[str], header: list[str], mcols: dict, tcols: list[int]) -> tuple[dict, int | None]:
    """One row of a table whose header names its statistics, and the column its t (else its p) came from. Each
    statistic is its column's first number, the first column naming it wins. A t-statistic sits in a 't' column or in a
    cell's brackets ('0.80 (t 3.4)'; under 'Alpha (t)', '4.1% (2.2)'); when the row has an alpha and a t belongs to it
    ('t (alpha)', 'Alpha t'), that t and its p are the row's, not the t of a mean in an earlier column. The t or p of a
    comparison ('Sharpe vs STATIC, p', 'Difference vs Q [95% CI] | p') is not the row's when the row states its own
    return and is no comparison itself: a strategy significantly worse than the reference would read as significant."""
    metrics, ts, ps = {}, [], []                           # ts, ps: (column, value) in column order
    for k, n in mcols.items():
        cell = re.sub(r"[*_`]", "", cells[k])
        v = C.to_float(cell.split(" ")[0])
        read = v is not None and plausible_metric(n, v)
        if read:
            if n in ("t_stat", "p_value"):
                (ts if n == "t_stat" else ps).append((k, v))
            elif n not in metrics:
                metrics[n] = v
        if n != "n_obs":
            st = _cell_stats(C._clean_md(cells[k]), header[k])
            if "t_stat" in st and not (read and n == "t_stat"):
                ts.append((k, st["t_stat"]))
            if "p_value" in st and not (read and n == "p_value"):
                ps.append((k, st["p_value"]))

    def owner(k):
        return _named(re.sub(r"_", " ", C._clean_md(header[k])))

    def compares(k):              # a comparison's column, or a t or p column after one ('Difference vs Q [95% CI] | p')
        j = k
        while j > 0 and not _contrast(header[j]) and C.metric_name(_strip_unit(header[j]), table=True) in ("t_stat", "p_value"):
            j -= 1
        return _contrast(header[j]) and (j == k or j > 0)
    if metrics.keys() & C.RETURN_METRICS and not _contrast(cells[0]):
        ts = [(k, t) for k, t in ts if not compares(k)]
        ps = [(k, p) for k, p in ps if not compares(k)]
    src = None
    if ts:
        pick = next(((k, t) for k, t in ts if "alpha" in metrics and owner(k) == "alpha"), ts[0])
        metrics["t_stat"], src = pick[1], pick[0]
        if pick != ts[0]:                                  # the alpha's t: only the alpha's p goes with it
            ps = [(k, p) for k, p in ps if k == pick[0] or owner(k) == "alpha"]
    if ps:
        metrics["p_value"] = ps[0][1]
        src = ps[0][0] if src is None else src
    for k in tcols:                                        # 'Slope, bp (t)': '+125 (2.15)'
        if metrics and "t_stat" not in metrics:
            t = _cell_stats(C._clean_md(cells[k]), header[k]).get("t_stat")
            if t is not None:
                metrics["t_stat"], src = t, k
    return metrics, src


def _variant_col(header: str) -> tuple[str, str] | None:
    """(statistic, variant) for a column header that names both: 'IC core' -> ('ic', 'core'), 't +gadget' -> ('t_stat',
    '+gadget'), 'Long-short Sharpe core' -> ('sharpe', 'core'), 'Live Sharpe' -> ('sharpe', 'Live'), 'Net Sharpe, high
    fees (t)' -> ('sharpe', 'high fees'), 'Other: α t' -> ('t_stat', 'Other'). The words after the statistic name the
    variant, else the words before it; a qualifier before it ('Long-short', 'Net') is the statistic's own, and a header
    that ends in t or p is a t or p of the statistic before it. The column names of a printed data frame are left to
    the rules above: their suffixes qualify the statistic more often than they name a variant ('ic_widget',
    'rmse_log', 'sharpe_lo')."""
    clean = C._clean_md(header)
    if _contrast(clean) or re.search(r"\bgross\b", clean, re.I):
        return None
    text = _strip_unit(clean)
    if not re.search(r"\s", text):
        return None
    stat = C.metric_name(text, table=True)
    if stat in ("t_stat", "p_value"):
        text = re.sub(r"[\s_\-]+[tp](?:[-_ ]?(?:stat(?:istic)?s?|val(?:ue)?))?$", "", text, flags=re.I)
    else:
        stat = None
    toks = [t for t in re.split(r"[\s,:;]+", text) if t and not VARIANT_UNIT.fullmatch(t)]
    if any(t.lower() in ("t", "p") for t in toks[1:]):
        return None                                       # 'Alpha 2020 on t': a t or p of a column, not a variant
    span = None
    for n in (3, 2, 1):
        for a in range(len(toks) - n + 1):
            name = C.metric_name(" ".join(toks[a:a + n]), table=True)
            # 'Other α t base' is no t of a statistic 'Other α': its statistic is 'α t', and its variant 'base'
            if name and not (n > 1 and name in ("t_stat", "p_value") and not C.metric_name(" ".join(toks[a:a + n - 1]), table=True)):
                span = (a, n, name)
                break
        if span:
            break
    if span:
        a, n, name = span
        label, stat = " ".join(toks[a + n:]) or " ".join(toks[:a]), stat or name
    elif stat:
        label = " ".join(toks)                            # 'core t', 'Holm p': the words before the t or p
    else:
        return None
    if not label or VARIANT_COST.fullmatch(label) or VARIANT_NOT.search(label) or len(label) > 30 or len(label.split()) > 4:
        return None
    return stat, label


def _grid_holds(grid: dict) -> bool:
    """Two or more variants state a statistic of a result, and some statistic is stated for two of them."""
    strong = [s for s in (set(g["cols"]) & VARIANT_STATS for g in grid.values()) if s]
    return len(strong) >= 2 and any(sum(x in s for s in strong) >= 2 for x in set().union(*strong))


def _variant_grid(header: list[str], cur: dict, skip: set) -> dict:
    """A table's variant columns, {variant: {'label': as written, 'cols': {statistic: column}}}, when they make a grid
    (_grid_holds), else {}. A t or p column carries its variant ('t core'), and a t right after a variant's statistic
    that names that statistic is the variant's t ('Factor α/yr | α t'). Columns of expectations, sources or notes and a
    verdict column hold no variant."""
    found: dict = {}
    for j, h in enumerate(header):
        clean = C._clean_md(h)
        if (not j or j in skip or (cur.get(j) and cur[j] not in ("t_stat", "p_value")) or VERDICT_HEADER.match(clean)
                or SKIP_HEADER.search(clean) or SKIP_HEADER.search(_strip_unit(clean))):
            continue
        vc = _variant_col(clean)
        if vc:
            found.setdefault(vc[1].lower(), {"label": vc[1], "cols": {}})["cols"].setdefault(vc[0], j)
    grid = {k: g for k, g in found.items() if set(g["cols"]) & VARIANT_STATS}
    if not _grid_holds(grid):
        return {}
    taken = {j for g in grid.values() for j in g["cols"].values()}
    for j, n in cur.items():
        if n not in ("t_stat", "p_value") or j in taken or j in skip:
            continue
        base = re.sub(r"[\s_\-]+[tp](?:[-_ ]?(?:stat(?:istic)?s?|val(?:ue)?))?$", "", _strip_unit(C._clean_md(header[j])))
        owner = C.metric_name(base, table=True) if base else None
        g = next((g for g in grid.values() if owner and g["cols"].get(owner) == j - 1 and n not in g["cols"]), None)
        if g:
            g["cols"][n] = j
    return grid


def _variant_results(heading: str, section: str, header: list[str], body: list, grid: dict, used: set, vcol: int | None,
                     rel: str, max_rows: int) -> list[Experiment]:
    """One result per row and variant of a table's variant columns, named '<row> (<variant>)'. Each statistic is its
    column's first number (after a verdict the cell opens with), and a t in a cell's brackets under '(t)' is the
    variant's; a cell that states a change ('-0.21 → -0.19', a published and a corrected figure) gives no value. A
    variant measured on a training, development or validation sample is marked in-sample, one on a test or holdout
    sample out-of-sample."""
    clean = [C._clean_md(h) for h in header]
    gcols = {j for g in grid.values() for j in g["cols"].values()}
    rows = []
    for ln, cells in body[:max_rows]:
        if len(cells) != len(header):
            continue
        texts = [C._clean_md(c) for c in cells]
        found = {}
        for key, g in grid.items():
            metrics: dict = {}
            said = None                                    # a verdict a cell of the variant opens with
            for stat, j in sorted(g["cols"].items(), key=lambda x: x[1]):
                word, rest = table_verdict(texts[j])
                if re.search(r"→|->", rest):
                    continue
                said = said or word
                v = C.to_float(rest.split(" ")[0]) if rest else None
                if v is not None and plausible_metric(stat, v):
                    metrics.setdefault(stat, v)
                if stat not in ("t_stat", "p_value"):
                    for k, x in _cell_stats(rest, clean[j]).items():
                        if k in ("t_stat", "p_value"):
                            metrics.setdefault(k, x)
            if set(metrics) & VARIANT_STATS:
                found[key] = (metrics, said)
        if found:
            rows.append((ln, cells, texts, found))
    if not rows:
        return []
    lcol = 1 if len(header) > 2 and 1 not in used | gcols and LABEL_HEADER.match(clean[1]) else None
    extra = _distinguishing_cols([t for _, _, t, _ in rows], [0] + ([lcol] if lcol else []), used | gcols | {vcol}, header)
    out = []
    for ln, cells, texts, found in rows:
        label = ": ".join(t for t in (re.sub(r"[*_`]", "", cells[0]), texts[lcol] if lcol else "") if t) or f"row {ln}"
        if extra:
            label += f" ({', '.join(_label_part(texts[j], header[j]) for j in extra)})"
        hyp = re.match(r"(H\d{1,2}[a-z]?(?:-[a-z0-9]+)*)\b", label, re.I)
        verdict = section_verdict(heading) or (table_verdict(texts[vcol])[0] if vcol is not None else None)
        for key, (metrics, said) in found.items():
            g = grid[key]
            sample = "in" if SAMPLE_IN.fullmatch(g["label"]) else "out" if SAMPLE_OUT.fullmatch(g["label"]) else None
            stmt = f"{label} ({g['label']}): " + "; ".join(f"{clean[j]} {texts[j]}" for j in sorted(g["cols"].values()))
            out.append(Experiment(name=f"{heading or 'Table'} — {label} ({g['label']})"[:200], source_kind="report_table",
                                  metrics=metrics, hypothesis=hyp.group(1).upper() if hyp else None, verdict=verdict or said,
                                  location=rel, line=ln, variant_of=heading or None,
                                  extra={"columns": header[:12], "section": section, "row": " | ".join(texts),
                                         "statement": stmt[:600], "variant": g["label"], "sample": sample}))
    return out


def from_markdown_tables(text: str, rel: str, max_tables: int = 40, max_rows: int = 25) -> list[Experiment]:
    lines = text.splitlines()
    out: list[Experiment] = []
    heading = ""
    path: list[tuple[int, str]] = []          # the headings a table sits under ('5. Synthetic checks > 5.1 Strong signal')
    fenced = False
    i, tables = 0, 0
    while i < len(lines) and tables < max_tables:
        line = lines[i]
        if re.match(r"^\s*(?:```|~~~)", line):
            fenced = not fenced
        hm = re.match(r"^(#{1,5})\s+(.+)", line)
        if hm:
            heading = hm.group(2).strip()
            if not fenced:                    # (a '# comment' in a code block is no heading)
                path = [(n, h) for n, h in path if n < len(hm.group(1))] + [(len(hm.group(1)), heading)]
        if TABLE_ROW.match(line) and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):
            header = [c.strip() for c in TABLE_ROW.match(line).group(1).split("|")]
            cur = {k: C.metric_name(_strip_unit(h), table=True) for k, h in enumerate(header)}
            j = i + 2
            body = []
            while j < len(lines) and TABLE_ROW.match(lines[j]):
                body.append((j + 1, [c.strip() for c in TABLE_ROW.match(lines[j]).group(1).split("|")]))
                j += 1
            old = _old_cols([C._clean_md(h) for h in header])      # next to 'corrected' figures, the first run's
            section = " > ".join(h for _, h in path)
            vcol = next((k for k, h in enumerate(header) if k and VERDICT_HEADER.match(C._clean_md(h))), None)
            # a statistic beside a variant of the row ('IC core | IC +gadget | t core | t +gadget'): those columns state
            # the variants' results (below), not the row's
            grid = _variant_grid(header, cur, old) if body else {}
            gcols = {k for g in grid.values() for k in g["cols"].values()}
            mcols = _result_cols(header, {k: n for k, n in cur.items() if n and k not in old and k not in gcols})
            strong = [k for k, n in mcols.items() if n not in ("n_obs", "volatility", "corr", "beta")]
            counted = False
            if strong:
                tables += 1
                counted = True
                # a column that names no statistic but says its brackets hold t ('Slope, bp (t)'): '+125 (2.15)'
                tcols = [k for k, h in enumerate(header) if k and k not in mcols and k not in old and k not in gcols
                         and HEADER_T.search(h)]
                acols = [k for k in _adjusted_cols(header, cur) if k not in old and k not in gcols]
                rows = []
                for ln, cells in body[:max_rows]:
                    if len(cells) != len(header):
                        continue
                    metrics, src = _metric_row(cells, header, mcols, tcols)
                    if metrics:
                        rows.append((ln, cells, metrics, src))
                texts = [[C._clean_md(c) for c in cells] for _, cells, _, _ in rows]
                # a second column of names ('| | Comparison | ...', '| H1 | Hypothesis | ...') joins the label
                lcol = 1 if len(header) > 2 and 1 not in mcols and LABEL_HEADER.match(C._clean_md(header[1])) else None
                extra = _distinguishing_cols(texts, [0] + ([lcol] if lcol else []), set(mcols) | {vcol}, header)
                for (ln, cells, metrics, src), tx in zip(rows, texts):
                    label = ": ".join(t for t in (re.sub(r"[*_`]", "", cells[0]), tx[lcol] if lcol else "") if t) or f"row {ln}"
                    if extra:
                        label += f" ({', '.join(_label_part(tx[j], header[j]) for j in extra)})"
                    # a row whose only statistic is a t or p from a column that says whose ('ic_t', 'Holm p') says so
                    col = C._clean_md(header[src]) if src is not None else ""
                    if col and not set(metrics) - {"t_stat", "p_value", "n_obs"} and not BARE_STAT.fullmatch(_strip_unit(col)):
                        label += f" — {col}"
                    verdict = section_verdict(heading) or (table_verdict(C._clean_md(cells[vcol]))[0] if vcol is not None else None)
                    adj = _adjusted_cells(cells, header, acols, src, cur)
                    out.append(Experiment(name=f"{heading or 'Table'} — {label}"[:200], source_kind="report_table",
                                          metrics=metrics, verdict=verdict, location=rel, line=ln, variant_of=heading or None,
                                          extra={"columns": header[:12], "section": section, "row": " | ".join(tx),
                                                 **({"adjusted_p": adj} if adj else {})}))
            elif body:
                found = _inline_table(heading, header, body, mcols, rel, max_rows, skip=gcols)
                for x in found:
                    x.extra["section"] = section
                if found:
                    tables += 1
                    counted = True
                    out += found
            if grid:
                found = _variant_results(heading, section, header, body, grid, set(mcols) | old, vcol, rel, max_rows)
                if found and not counted:
                    tables += 1
                out += found
            i = j
            continue
        i += 1
    return out


def _strip_unit(h: str) -> str:
    return re.sub(r"\(.*?\)|\[.*?\]|%|\*", "", h).strip()


# ----------------------------------------------------------------------------------------- text results
def from_text(chunks: list, rel: str) -> list[Experiment]:
    out: list[Experiment] = []
    seen = set()
    def strong_of(metrics):
        return [k for k in metrics if k in C.RETURN_METRICS or k in ("t_stat", "p_value", "ic", "hit_rate", "brier", "r2")]

    for ch in chunks:
        role = C.section_role(ch.heading or "")
        unusable = section_verdict(ch.heading)
        sts = C.statements(ch.text)
        for k, (off, stmt) in enumerate(sts):
            if len(stmt) > 700:
                continue
            hm = HYPOTHESIS.search(stmt)
            metrics = C.text_metrics(stmt)
            strong = strong_of(metrics)
            if not hm and len(strong) < 2 and not (strong and role in ("summary", "findings", "verdict")):
                continue
            # the author's comment on this result: the rest of its paragraph (sentences share the paragraph's line), up
            # to the next sentence that states a result of its own
            after = []
            for off2, s2 in sts[k + 1:]:
                if off2 != off or strong_of(C.text_metrics(s2)):
                    break
                after.append(s2)
            key = (hm.group(1).upper() if hm else None, tuple(sorted(metrics.items())))
            if key in seen:
                continue
            seen.add(key)
            name = (hm.group(1).upper() + ": " if hm else "") + C._clean_md(stmt)[:140]
            out.append(Experiment(name=name, source_kind="hypothesis" if hm else "text", metrics=metrics,
                                  hypothesis=hm.group(1).upper() if hm else None,
                                  verdict=unusable or (_norm_verdict(hm.group(2)) if hm else None), location=rel,
                                  line=(ch.line_start or 1) + off,
                                  extra={"statement": C._clean_md(stmt)[:600], "section": ch.heading or "",
                                         "after": " ".join(after)[:600]}))
    return out[:60]


def _norm_verdict(v: str) -> str:
    v = v.lower()
    if v in ("supported", "confirmed", "passed", "holds"):
        return "supported"
    if v in ("narrowly rejected",):
        return "rejected (narrowly)"
    if v in ("rejected", "not supported", "failed", "does not hold"):
        return "rejected"
    return "inconclusive"


# ----------------------------------------------------------------------------------------- research-practice flags
def practice_flags(doc_text: str, code_texts: list[tuple[str, str]], n_hypotheses: int) -> list[dict]:
    """Heuristic warnings. 'acknowledged' means the author discusses and handles the issue."""
    t = doc_text
    flags = []

    def add(key, status, detail, evidence=None):
        flags.append({"flag": key, "status": status, "detail": detail, "evidence": evidence})

    if re.search(r"survivor(?:ship)?", t, re.I):
        add("survivorship_bias", "acknowledged", "Survivorship is discussed in the documents.",
            _snippet(t, r"survivor(?:ship)?"))
    elif re.search(r"(current (?:s&p|index) (?:500 )?(?:constituents|members)|today's (?:constituents|members)|current constituents)", t, re.I):
        add("survivorship_bias", "possible", "Universe may be built from today's index members.",
            _snippet(t, r"current (?:s&p|index)|today's (?:constituents|members)|current constituents"))
    if re.search(r"look-?ahead|leakage|point-in-time", t, re.I):
        add("look_ahead", "acknowledged", "Look-ahead/leakage controls are discussed.", _snippet(t, r"look-?ahead|leakage|point-in-time"))
    if re.search(r"(re-?ran (?:it )?on the hold-?out|tuned on the (?:hold-?out|test)|hold-?out (?:again|twice|reused)|after seeing the (?:hold-?out|test))", t, re.I):
        add("holdout_reuse", "possible", "Text suggests the holdout/test set was used more than once.",
            _snippet(t, r"hold-?out|test set"))
    if n_hypotheses >= 10 and not re.search(r"(bonferroni|holm|false discovery|\bfdr\b|multiple[- ]testing|multiple comparisons|"
                                             r"deflated sharpe|reality check|data[- ]snooping|pre-?regist)", t, re.I):
        add("multiple_testing", "possible", f"{n_hypotheses} tests/variants found with no multiple-testing control mentioned.")
    elif n_hypotheses >= 10:
        add("multiple_testing", "acknowledged", "Multiple testing is controlled or tests are pre-registered.",
            _snippet(t, r"bonferroni|holm|false discovery|multiple[- ]testing|deflated sharpe|pre-?regist"))
    code_hits = []
    for path, code in code_texts:
        for rx, label in ((r"\.shift\(\s*-\s*\d", "negative shift (future values)"), (r"\b(?:bfill|backfill)\b|method=['\"]bfill", "backward fill"),
                          (r"train_test_split\([^)]*shuffle\s*=\s*True", "shuffled split")):
            for m in re.finditer(rx, code):
                line = code[: m.start()].count("\n") + 1
                code_hits.append({"path": path, "line": line, "pattern": label})
                if len(code_hits) > 12:
                    break
    if code_hits:
        add("look_ahead_code_review", "review", "Code patterns that can leak future data (often legitimate, e.g. building targets).",
            code_hits[:12])
    return flags


def _snippet(t: str, pattern: str, width: int = 160) -> str | None:
    m = re.search(pattern, t, re.I)
    if not m:
        return None
    s = max(0, m.start() - width // 2)
    return C._clean_md(t[s: m.end() + width // 2].replace("\n", " "))
