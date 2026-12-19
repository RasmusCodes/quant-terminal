"""Financial models (Excel): type, key outputs and assumptions, read from cached cell values (never recalculated)."""
from __future__ import annotations

import re

OUTPUT_LABELS = [
    ("price_target", re.compile(r"(price target|target price|12[- ]?m(?:onth)? target|probability[- ]weighted (?:value|target|price)|weighted (?:value|target))", re.I)),
    ("value_per_share", re.compile(r"(value per share|implied (?:share )?price|intrinsic value|fair value|dcf value|equity value per share|implied value)", re.I)),
    ("upside", re.compile(r"(upside|downside|implied return)", re.I)),
    ("wacc", re.compile(r"^\s*wacc\b|weighted average cost of capital", re.I)),
    ("cost_of_equity", re.compile(r"cost of equity", re.I)),
    ("terminal_growth", re.compile(r"terminal (?:growth|g)\b|perpetuity growth", re.I)),
    ("enterprise_value", re.compile(r"^\s*enterprise value|^\s*\bEV\b", re.I)),
    ("equity_value", re.compile(r"^\s*equity value", re.I)),
    ("irr", re.compile(r"\birr\b", re.I)),
    ("current_price", re.compile(r"(current (?:share )?price|share price|last price|price today)", re.I)),
    ("bear_value", re.compile(r"^\s*bear\b", re.I)),
    ("base_value", re.compile(r"^\s*base\b", re.I)),
    ("bull_value", re.compile(r"^\s*bull\b", re.I)),
]
# labels that name a related figure, not the output itself: 'a lower entry price (weighted value less a margin of
# safety)' is a buy level derived from the target, not the target
NOT_OUTPUT = {"price_target": re.compile(r"\bentry\b|\bbuy (?:below|under|at)\b|\baccumulat\w*|\bstop[- ]loss\b", re.I)}
TYPE_HINTS = [
    ("dcf", re.compile(r"(dcf|discounted cash|free cash flow|terminal value|wacc)", re.I)),
    ("wacc", re.compile(r"(\bwacc\b|cost of equity|levered beta|unlevered beta)", re.I)),
    ("comps", re.compile(r"(comps|comparable|peer multiples|trading multiples)", re.I)),
    ("operating", re.compile(r"(operating model|revenue build|segment|income statement|quarterly|p&l|unit economics|households|subscribers)", re.I)),
    ("scenario", re.compile(r"(bear|bull|scenario|sensitivity)", re.I)),
    ("data", re.compile(r"(data|raw|inputs?|series|tracker)", re.I)),
]
ASSUMPTION_SHEETS = re.compile(r"(assumption|input|driver|dial|parameter|setting)", re.I)
# corner cell of a two-way sensitivity grid ("WACC \ g"): the numbers next to it are axis values, not the output
GRID_CORNER = re.compile(r"\\|^\s*wacc\s*/\s*(?:g|tg|growth)\b|^\s*(?:g|tg|growth)\s*/\s*wacc\b", re.I)
CASE_HEAD = re.compile(r"^\s*(bear|base|bull)(?:\s*case)?\s*$", re.I)
CASE_LOOKBACK = 30           # rows above a label searched for its table's Bear | Base | Bull header
ROW_LOOKBACK = 10            # rows above a case row ('Bear') searched for its table's column headers
CASE_KEYS = {"bear_value", "base_value", "bull_value"}
# in a case table, the column or row that holds the value per share (not the probability, return or revenue next to it)
PER_SHARE = re.compile(r"(value\s*(?:/|per)\s*sh|per[ -]?share|\$\s*/\s*sh|dcf value|fair value|intrinsic value|implied (?:share )?price|"
                       r"implied value|price target|target price|^\s*(?:value|price|target)\s*(?:\(\$\))?\s*$)", re.I)
NOT_VALUE = re.compile(r"(prob|weight|return|upside|downside|\birr\b|contribution|%|multiple|growth|margin|cagr|revenue|ebitda|"
                       r"\beps\b|sales|new equity|\bshares\b)", re.I)


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return None


PRICE_KEYS = {"price_target", "value_per_share", "current_price", "bear_value", "base_value", "bull_value"}
RATE_KEYS = {"wacc", "cost_of_equity", "terminal_growth", "irr"}


def valid(key: str, v: float | None) -> bool:
    """Plausibility per output type, so a probability or a share count next to a label is not read as the value."""
    if v is None or v == 0:
        return False
    if key in PRICE_KEYS:
        return 0.5 <= v <= 1e5
    if key in ("wacc", "cost_of_equity"):
        return 0.02 <= v <= 0.4 or 2 <= v <= 40
    if key == "terminal_growth":
        return -0.05 <= v <= 0.08 or -5 <= v <= 8
    if key == "irr":
        return -1 <= v <= 5
    if key == "upside":
        return -1 <= v <= 10
    if key in ("enterprise_value", "equity_value"):
        return v > 0
    return True


def _base_column(rows: list, r_i: int, c_i: int) -> int | None:
    """In a case table (a header row naming Bear, Base and/or Bull to the right of the label), the Base column: a row
    such as 'DCF value per share | 14.2 | 37.8 | 57.2' states one value per case, and the first number is the bear case."""
    for up in range(1, CASE_LOOKBACK + 1):
        if r_i - up < 0:
            break
        hdr = rows[r_i - up]
        heads = {(m.group(1).lower()): j for j in range(c_i + 1, min(len(hdr), c_i + 8))
                 if isinstance(hdr[j], str) and (m := CASE_HEAD.match(hdr[j]))}
        if "base" in heads and len(heads) >= 2:
            return heads["base"]
    return None


def _case_header(row: list) -> dict:
    """The case columns of a row that names two or more cases (Bear | Base | Bull): a header row, not labels."""
    heads: dict = {}
    for j, c in enumerate(row):
        if isinstance(c, str) and (m := CASE_HEAD.match(c)):
            heads.setdefault(m.group(1).lower(), j)
    return heads if len(heads) >= 2 else {}


def _price(v) -> bool:
    """A value per share read from a cell the table's own headers identify: zero is a real value (a bear case at $0)."""
    return v is not None and 0 <= v <= 1e5


def _per_share(text: str) -> bool:
    """The header or label names a value per share ('DCF value', 'Value/sh', 'fair_value_usd'), not a probability,
    return, revenue or other number that case tables also hold."""
    t = text.replace("_", " ")
    return bool(PER_SHARE.search(t)) and not NOT_VALUE.search(t)


def _case_columns(rows: list, r_h: int, heads: dict) -> list[tuple]:
    """Under a Bear | Base | Bull header, the first row whose label names the value per share gives the three values.
    The rows that follow such a header also hold probabilities, dials and revenue by case; those are not values.
    Returns (key, label, value, cell, table) per case found."""
    first = min(heads.values())
    for r in range(r_h + 1, min(len(rows), r_h + 31)):
        row = rows[r]
        if _case_header(row):
            break                                       # the next case table
        label = next((c for c in row[:first] if isinstance(c, str) and c.strip()), None)
        if not label or not _per_share(label):
            continue
        out = [(f"{case}_value", f"{label.strip()[:60]} ({case.title()})", _num(row[j]), f"R{r + 1}C{j + 1}", f"R{r + 1}")
               for case, j in heads.items() if j < len(row) and _price(_num(row[j]))]
        if out:
            return out
    return []


def _case_rows_distinct(rows: list, r_i: int, c_i: int) -> bool:
    """The run of rows named after cases around this one names each case once (a scenario table), not over and over
    (a change log listing every step of each case, or a metric-by-case table)."""
    names = []
    for step in (-1, 1):
        k = r_i - 1 if step < 0 else r_i
        while 0 <= k < len(rows):
            c = rows[k][c_i] if c_i < len(rows[k]) else None
            m = CASE_HEAD.match(c) if isinstance(c, str) else None
            if not m:
                break
            names.append(m.group(1).lower())
            k += step
    return len(names) == len(set(names))


def _case_label_value(rows: list, r_i: int, c_i: int, label: str) -> tuple | None:
    """Bear / Base / Bull from a row label: (value, column header or None, table, column). A row named after a case
    ('Base') takes the column whose header names the value per share, never the probability or return before it; without
    column headers only a lone number counts. A longer label must itself name a value ('Bear 12-month value')."""
    row = rows[r_i]
    if CASE_HEAD.match(label):
        if not _case_rows_distinct(rows, r_i, c_i):
            return None
        for up in range(1, ROW_LOOKBACK + 1):
            if r_i - up < 0:
                break
            hdr = rows[r_i - up]
            if c_i < len(hdr) and isinstance(hdr[c_i], str) and CASE_HEAD.match(hdr[c_i]):
                continue                                # another case row of the same table
            names = {j: hdr[j] for j in range(c_i + 1, min(len(hdr), c_i + 10)) if isinstance(hdr[j], str) and hdr[j].strip()}
            if len(names) < 2:
                continue
            j = next((j for j, h in names.items() if _per_share(h)), None)
            v = _num(row[j]) if j is not None and j < len(row) else None
            return (v, names[j], f"H{r_i - up + 1}C{j + 1}", j) if _price(v) else None
        nums = [(j, v) for j, v in ((j, _num(row[j])) for j in range(c_i + 1, min(len(row), c_i + 8))) if v is not None]
        if len(nums) == 1 and valid("base_value", nums[0][1]):
            return nums[0][1], None, f"L{r_i + 1}", nums[0][0]
        return None
    if not (_per_share(label) or (re.search(r"\bvalue\b", label, re.I) and not NOT_VALUE.search(label))):
        return None
    j = next((j for j in range(c_i + 1, min(len(row), c_i + 8)) if valid("base_value", _num(row[j]))), None)
    return (_num(row[j]), None, f"L{r_i + 1}", j) if j is not None else None


def _case_set(outs: list[dict]) -> dict:
    """Bear, Base and Bull from one table: the first table (summary sheets first) that states all three, else the first
    value of each. Three values out of order (bear above base, or base above bull) are not one set of cases: none is kept."""
    tables: dict = {}
    for o in outs:
        tables.setdefault(o.get("table"), {}).setdefault(o["key"], o)
    chosen = next((t for t in tables.values() if len(t) == 3), None)
    if chosen is None:
        chosen = {}
        for o in outs:
            chosen.setdefault(o["key"], o)
    if len(chosen) == 3 and not chosen["bear_value"]["value"] <= chosen["base_value"]["value"] <= chosen["bull_value"]["value"]:
        return {}
    return chosen


def _base_row_below(rows: list, r_i: int, c_i: int) -> int | None:
    """Under a column header of a table whose rows are the cases (Scenario | Probability | DCF value, then a Bear, a Base and
    a Bull row): the Base row. -1 when the rows below are cases but none is Base; None when they are not cases."""
    cases = False
    for k in range(1, 6):
        if r_i + k >= len(rows):
            break
        label = next((c for c in rows[r_i + k][:c_i] if isinstance(c, str) and c.strip()), None)
        m = CASE_HEAD.match(label) if label else None
        if m and m.group(1).lower() == "base":
            return r_i + k
        cases = cases or bool(m)
    return -1 if cases else None


def _value(rows: list, r_i: int, c_i: int, key: str) -> float | None:
    row = rows[r_i]
    j = _base_column(rows, r_i, c_i)
    if j is not None and j < len(row) and valid(key, _num(row[j])):
        return _num(row[j])
    val = next((_num(v) for v in row[c_i + 1: c_i + 8] if valid(key, _num(v))), None)
    if val is not None:
        return val
    b = _base_row_below(rows, r_i, c_i)
    if b is not None:                                   # the first row below would be the Bear case
        v = _num(rows[b][c_i]) if b >= 0 and c_i < len(rows[b]) else None
        return v if valid(key, v) else None
    if r_i + 1 < len(rows) and c_i < len(rows[r_i + 1]):
        below = _num(rows[r_i + 1][c_i])
        return below if valid(key, below) else None
    return None


def analyse(structure: dict, name: str) -> dict:
    sheets = structure.get("sheets", [])
    names = [s["name"] for s in sheets]
    blob = " ".join(names) + " " + " ".join(
        str(c) for s in sheets[:12] for r in s["rows"][:60] for c in r if isinstance(c, str))[:40000]
    types = [t for t, rx in TYPE_HINTS if rx.search(blob) or rx.search(name)]
    model_type = types[0] if types else "spreadsheet"
    outputs, assumptions = [], []
    for s in sheets:
        rows = s["rows"]
        for r_i, row in enumerate(rows):
            heads = _case_header(row)
            for key, label, val, cell, table in (_case_columns(rows, r_i, heads) if heads else []):
                if len(outputs) < 40:
                    outputs.append({"key": key, "label": label, "value": round(val, 6), "sheet": s["name"], "cell": cell,
                                    "table": f"{s['name']}!{table}"})
            for c_i, cell in enumerate(row):
                if not isinstance(cell, str) or len(cell) > 80 or GRID_CORNER.search(cell):
                    continue
                if heads and c_i in heads.values():
                    continue                            # a column header of a case table, not a label
                for key, rx in OUTPUT_LABELS:
                    if not rx.search(cell) or (key in NOT_OUTPUT and NOT_OUTPUT[key].search(cell)):
                        continue
                    if key in CASE_KEYS:
                        got = _case_label_value(rows, r_i, c_i, cell)
                        if got and len(outputs) < 40:
                            val, head, table, j = got
                            outputs.append({"key": key, "label": (f"{cell.strip()} ({head.strip()})" if head else cell.strip())[:80],
                                            "value": round(val, 6), "sheet": s["name"], "cell": f"R{r_i + 1}C{j + 1}",
                                            "table": f"{s['name']}!{table}"})
                    else:
                        val = _value(rows, r_i, c_i, key)
                        if val is not None and len(outputs) < 40:
                            outputs.append({"key": key, "label": cell.strip()[:80], "value": round(val, 6), "sheet": s["name"],
                                            "cell": f"R{r_i + 1}C{c_i + 1}"})
                    break
            if ASSUMPTION_SHEETS.search(s["name"]) and len(assumptions) < 60:
                label = next((c for c in row if isinstance(c, str) and 2 < len(c) < 90), None)
                val = next((_num(c) for c in row if _num(c) is not None), None)
                if label and val is not None:
                    assumptions.append({"label": label.strip(), "value": round(val, 6), "sheet": s["name"]})
    # one output per key (first found), keeping the sheet that looks most like a summary
    summary_first = sorted(outputs, key=lambda o: (0 if re.search(r"(summary|output|valuation|dcf|cover)", o["sheet"], re.I) else 1))
    cases = _case_set([o for o in summary_first if o["key"] in CASE_KEYS])
    base = cases.get("base_value", {}).get("value")
    # the value per share the model's own Base case uses, when several cells are labelled value per share
    vps = next((o for o in summary_first if o["key"] == "value_per_share" and base and abs(o["value"] - base) <= 1e-6 * abs(base)), None)
    seen, primary = set(), []
    for o in summary_first:
        if o["key"] in seen or (o["key"] in CASE_KEYS and o is not cases.get(o["key"])) \
                or (vps is not None and o["key"] == "value_per_share" and o is not vps):
            continue
        seen.add(o["key"])
        primary.append(o)
    for o in outputs:
        o.pop("table", None)
    return {"model_type": model_type, "types": types, "sheets": names, "outputs": primary, "all_outputs": outputs[:40],
            "assumptions": assumptions}
