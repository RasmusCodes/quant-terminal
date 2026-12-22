"""Website connector: crawl the live site from its sitemap and (in private mode) read the site's local source.

The live crawl decides what is published. The local source adds exact front matter (the `source:` path of a research
note, project links, drafts), which links pages to the projects they describe.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse

import yaml

from ..textproc import parse_html, parse_markdown
from ..util import HttpClient, clean_ws, log, parse_date, read_text, sha1

SECTIONS = ("research", "projects", "essays", "portfolio", "pages")


@dataclass
class WebPage:
    url: str
    path: str                      # e.g. /research/netflix-between-earnings/
    section: str                   # research | projects | essays | portfolio | about | home
    slug: str
    title: str = ""
    subtitle: str = ""
    kind: str = ""                 # e.g. "Quant study", "Investment memo"
    date: str | None = None
    tags: list[str] = field(default_factory=list)
    ticker: str | None = None
    company: str | None = None
    facts: list[tuple[str, str]] = field(default_factory=list)
    status: str | None = None
    stack: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    text: str = ""
    content_hash: str = ""
    published: bool = True
    draft: bool = False
    source_hint: str | None = None  # front matter `source:` (relative path to the project file)
    local_file: str | None = None
    category: str | None = None
    tickers: list[str] = field(default_factory=list)
    call: dict = field(default_factory=dict)   # structured call: rating, price, target, weighted, scenarios, ...
    visible_text: str = ""                     # the live page's whole text, for the readability check (not stored)


CALL_KEYS = ("rating", "rating_label", "conviction", "horizon", "currency", "price", "price_date", "target", "target_label",
             "weighted", "weighted_label", "scenarios")


def _money(s: str) -> float | None:
    m = re.search(r"\$\s?([\d,]+(?:\.\d+)?)", s or "")
    return float(m.group(1).replace(",", "")) if m else None


# Exchange names the key box writes after the tickers ("ACME NASDAQ"). Only names that are not also US tickers.
EXCHANGES = {"NASDAQ", "NASDAQGS", "NASDAQGM", "NASDAQCM", "NYSE", "NYSEARCA", "NYSEAMERICAN", "AMEX", "OTC", "OTCQX",
             "OTCQB", "OTCMKTS", "LSE", "TSX", "TSXV", "XETRA", "EURONEXT", "HKEX"}
TICKER = re.compile(r"[A-Z][A-Z0-9.]{0,6}")


def _doc_key(soup, project: bool):
    """The key-data box of the newer page design (aside.doc-key): beside a note it holds the call, on a project page the
    project summary, whose stamp is the status (Live / Done) and not a rating."""
    box = soup.select_one("aside.doc-key")
    if box is None or (box.get("aria-label") or "").lower().startswith("project") != project:
        return None
    return box


def _dl_pairs(el) -> list[tuple[str, str]]:
    out = []
    for div in el.select("dl > div"):
        dt_, dd = div.find("dt"), div.find("dd")
        if dt_ and dd:
            out.append((dt_.get_text(" ", strip=True), dd.get_text(" ", strip=True)))
    return out


def parse_sheet_call(soup) -> dict:
    """The summary of a published research page: rating, price, base/weighted values, scenarios.

    Two page designs: the tear sheet (section.sheet with a rating pill) and the key box (aside.doc-key with a rating
    stamp). Both carry the same facts as <dl><div><dt/><dd/></div></dl> and the same scenario labels."""
    sheet = soup.select_one("section.sheet")
    if sheet is not None:
        pill = sheet.select_one(".sheet__head .pill")
        mod = next((c.split("--", 1)[1] for c in sheet.get("class", []) if c.startswith("sheet--")), "")
        divs = sheet.select(".sheet__facts > div")
    else:
        sheet = _doc_key(soup, project=False)
        if sheet is None:
            return {}
        pill = sheet.select_one(".doc-key__stamp")
        mod = next((c.split("--", 1)[1] for c in (pill.get("class", []) if pill else []) if c.startswith("doc-key__stamp--")), "")
        divs = sheet.select("dl > div")
    call: dict = {}
    label = pill.get_text(" ", strip=True) if pill else ""
    low = label.lower()
    call["rating_label"] = label or None
    call["rating"] = low if low in ("buy", "sell", "short", "long", "hold", "neutral", "watch", "watchlist") else \
        ("pair" if "+" in label else (mod if mod in ("short", "long") else ("watch" if "watch" in low else None)))
    for div in divs:
        dt_, dd = div.find("dt"), div.find("dd")
        if not dt_ or not dd:
            continue
        k, v = dt_.get_text(" ", strip=True), dd.get_text(" ", strip=True)
        kl = k.lower()
        combined = "/" in k or "/" in v          # e.g. "DCF base / weighted: $87 / $79" is a secondary method, not the call
        if kl.startswith("price") and "price" not in call:
            call["price"] = _money(v)
            call["price_date"] = k.split(",", 1)[1].strip() if "," in k else None
        elif "weighted" in kl and not combined and "weighted" not in call:
            call["weighted"], call["weighted_label"] = _money(v), k
        elif ("value" in kl or "target" in kl) and not combined and _money(v) and "target" not in call:
            call["target"], call["target_label"] = _money(v), k
        elif kl == "horizon":
            call["horizon"] = v
        elif kl == "conviction":
            call["conviction"] = v
    scen = []
    for lbl in sheet.select(".range__lbl"):
        b, span = lbl.find("b"), lbl.find("span")
        if b and span:
            m = re.search(r"\$\s?([\d,.]+)\s*·\s*(\d+)%", span.get_text(" ", strip=True))
            if m:
                scen.append({"label": b.get_text(strip=True), "value": float(m.group(1).replace(",", "")), "prob": int(m.group(2))})
    if scen:
        call["scenarios"] = scen
    return {k: v for k, v in call.items() if v not in (None, "")} if call.get("rating") else {}


def _section_of(path: str) -> tuple[str, str]:
    parts = [p for p in path.strip("/").split("/") if p]
    if not parts:
        return "home", ""
    if parts[0] in ("research", "projects", "essays") and len(parts) >= 2:
        return parts[0], parts[1]
    if parts[0] == "portfolio":
        return "portfolio", parts[1] if len(parts) > 1 else ""
    if parts[0] == "about":
        return "about", "about"
    return parts[0], parts[-1]


def sitemap_urls(base: str, http: HttpClient) -> list[str]:
    r = http.get(base + "/sitemap.xml")
    if r.status_code != 200:
        raise RuntimeError(f"sitemap {r.status_code}: {base}/sitemap.xml is not served (site offline or replaced, e.g. by a "
                           "placeholder); published pages are kept as of the last successful crawl")
    return re.findall(r"<loc>([^<]+)</loc>", r.text)


def _doc_title(soup) -> str:
    """<title> without the site-name suffix ("About · A. Writer"), for pages without a title heading."""
    t = soup.title.get_text(strip=True) if soup.title else ""
    site = soup.select_one('meta[property="og:site_name"]')
    suffix = " · " + (site.get("content") or "").strip() if site else ""
    return t[: -len(suffix)].strip() if suffix.strip(" ·") and t.endswith(suffix) else t


def _band_kind(soup) -> str:
    """The newer design's top band reads "<author>, equity research: investment memo"; the kind follows the colon."""
    span = soup.select_one(".doc-band__inner > span")
    s = span.get_text(" ", strip=True) if span else ""
    k = s.split(":", 1)[1].strip() if ":" in s else ""
    return k[:1].upper() + k[1:]


def parse_live_page(url: str, html: str) -> WebPage:
    from bs4 import BeautifulSoup

    path = urlparse(url).path or "/"
    section, slug = _section_of(path)
    soup = BeautifulSoup(html, "html.parser")
    page = WebPage(url=url, path=path, section=section, slug=slug)
    page.visible_text = (soup.select_one("main") or soup.body or soup).get_text(" ", strip=True)

    def txt(sel):
        el = soup.select_one(sel)
        return el.get_text(" ", strip=True) if el else ""

    key, proj = _doc_key(soup, project=False), _doc_key(soup, project=True)
    page.title = txt(".post__title") or txt(".doc-head h1") or _doc_title(soup)
    page.subtitle = txt(".post__sub") or txt(".doc-sub")
    page.kind = txt(".kicker__kind") or _band_kind(soup)
    t = soup.select_one("time[datetime]")
    page.date = parse_date(t["datetime"]) if t else None
    page.tags = sorted({a.get_text(strip=True) for a in soup.select("a.tag, .doc-tags a") if a.get_text(strip=True)})
    tick = txt(".sheet__ticker")
    if not tick and key is not None:
        first = key.select_one(".doc-key__rating > span:not(.doc-key__stamp)")
        tick = first.get_text(" ", strip=True) if first else ""
    if not tick:          # a note without a key box names its companies in the byline: "Covers ACME, WIDG"
        tick = next((s.get_text(" ", strip=True)[len("Covers "):] for s in soup.select(".doc-by span")
                     if s.get_text(" ", strip=True).startswith("Covers ")), "")
    page.tickers = [t for t in re.split(r"[\s,·/]+", tick) if TICKER.fullmatch(t) and t not in EXCHANGES] if tick else []
    page.ticker = page.tickers[0] if len(page.tickers) == 1 else None
    page.call = parse_sheet_call(soup)
    page.company = txt(".sheet__company") or (next((v for k, v in _dl_pairs(key) if k.lower() == "company"), "")
                                              if key is not None else "") or None
    stamp = proj.select_one(".doc-key__stamp") if proj is not None else None
    page.status = txt(".pstatus") or (stamp.get_text(" ", strip=True) if stamp else "") or None
    stack_sel = ".doc-key__stack li" if proj is not None else ".stack li, .stack span"
    page.stack = [s.get_text(strip=True) for s in soup.select(stack_sel) if s.get_text(strip=True)][:20]
    facts = soup.select_one(".sheet__facts")
    if facts is None and (key is not None or proj is not None):
        page.facts = [(k, v) for k, v in _dl_pairs(key if key is not None else proj) if k.lower() != "company"]
    elif facts:
        dts = facts.find_all("dt")
        if dts:
            for dt_ in dts:
                dd = dt_.find_next_sibling("dd")
                page.facts.append((dt_.get_text(" ", strip=True), dd.get_text(" ", strip=True) if dd else ""))
        else:
            for item in facts.find_all(["li", "div"], recursive=False):
                parts = [x.get_text(" ", strip=True) for x in item.find_all(recursive=False)] or [item.get_text(" ", strip=True)]
                if len(parts) >= 2:
                    page.facts.append((parts[0], " ".join(parts[1:])))
                elif parts and parts[0]:
                    page.facts.append(("", parts[0]))
    for a in soup.select(".sheet__files a, .doc-key__links a, .post__body a, .prose a"):
        href = a.get("href") or ""
        if href.startswith("http") and "github.com" in href:
            page.links.append(href.split("#")[0])
    page.links = sorted(set(page.links))
    body = soup.select_one(".post__body") or soup.select_one("article.doc .prose") or soup.select_one("main") or soup.body
    parsed = parse_html(str(body)) if body else parse_html(html)
    head = "\n".join(x for x in [f"# {page.title}", page.subtitle,
                                 "\n".join(f"- {k}: {v}" for k, v in page.facts)] if x)
    page.text = clean_ws(head + "\n\n" + parsed.text)
    page.content_hash = sha1(page.text)
    return page


MONEY = re.compile(r"\$\s?([\d,]+(?:\.\d+)?)")


def unreadable_calls(expected: dict, live: list[WebPage]) -> tuple[list[str], dict]:
    """Published research pages whose call the parser read before and no longer reads (no call at all, or a rating
    without the figures it had) while the call is still on the page: its target or weighted value, or for a call
    without figures its rating label, still appears in the page's text. That is a page design the parser does not
    know. A call taken off its page is a change of the call, not of the design, and is not flagged.

    `expected` is what the last crawl read ({path: {"label", "values"}}). Returns the unreadable paths and what to expect
    next time: every call read now, plus the unreadable ones until they read again or leave the site."""
    by_path = {p.path: p for p in live}
    lost, keep = [], {}
    for path, exp in expected.items():
        p = by_path.get(path)
        if p is None or _reads(exp, p.call):
            continue
        if _on_page(exp, p.visible_text):
            lost.append(path)
            keep[path] = exp
    for p in live:
        if p.section == "research" and p.call and p.path not in keep:
            keep[p.path] = {"label": p.call.get("rating_label") or p.call.get("rating"),
                            "values": [float(v) for v in (p.call.get("target"), p.call.get("weighted")) if v]}
    return sorted(lost), keep


def _reads(exp: dict, call: dict) -> bool:
    return bool(call) and (not exp.get("values") or bool(call.get("target") or call.get("weighted")))


def _on_page(exp: dict, text: str) -> bool:
    if exp.get("values"):
        found = [float(m.replace(",", "")) for m in MONEY.findall(text or "") if m.replace(",", "").replace(".", "", 1).isdigit()]
        return any(abs(v - f) < 0.005 for v in exp["values"] for f in found)
    label = str(exp.get("label") or "").strip().lower()
    return bool(label) and label in (text or "").lower()


def crawl(base: str, http: HttpClient, previous_hashes: dict[str, str] | None = None) -> tuple[list[WebPage], list[str]]:
    """Fetch every sitemap page in the research/projects/essays/portfolio/about sections."""
    errors: list[str] = []
    pages: list[WebPage] = []
    for url in sitemap_urls(base, http):
        path = urlparse(url).path
        section, _ = _section_of(path)
        if section not in ("research", "projects", "essays", "portfolio", "about") or path.rstrip("/") in ("/research", "/projects", "/essays"):
            continue
        try:
            r = http.get(url)
            if r.status_code != 200:
                errors.append(f"{url}: HTTP {r.status_code}")
                continue
            r.encoding = "utf-8"
            pages.append(parse_live_page(url, r.text))
        except Exception as exc:
            errors.append(f"{url}: {exc}")
    return pages, errors


# ----------------------------------------------------------------------------------------- local source
def find_local_source(project_dirs: list[Path], site_url: str) -> Path | None:
    """The workspace folder whose site.yaml points at the website."""
    host = urlparse(site_url).netloc
    for d in project_dirs:
        cfg = d / "site.yaml"
        if cfg.exists():
            try:
                data = yaml.safe_load(read_text(cfg)) or {}
            except yaml.YAMLError:
                continue
            if host and host in str(data.get("url", "")) and (d / "content").is_dir():
                return d
    return None


def read_local_source(site_dir: Path, base: str, live_paths: set[str]) -> list[WebPage]:
    pages: list[WebPage] = []
    content = site_dir / "content"
    for section in ("research", "projects", "essays"):
        for f in sorted((content / section).glob("*.md")):
            parsed = parse_markdown(read_text(f))
            fm = parsed.meta
            slug = f.stem
            path = f"/{section}/{slug}/"
            draft = bool(fm.get("draft"))
            raw_t = fm.get("ticker")
            tickers = [str(t).strip() for t in raw_t] if isinstance(raw_t, list) else ([str(raw_t).strip()] if raw_t else [])
            page = WebPage(url=base + path, path=path, section=section, slug=slug, title=parsed.title,
                           subtitle=str(fm.get("subtitle") or ""), kind=str(fm.get("kind") or ""),
                           date=parse_date(str(fm.get("date") or "")) or parsed.date,
                           tags=[str(t) for t in (fm.get("tags") or [])], ticker=tickers[0] if len(tickers) == 1 else None,
                           tickers=tickers, call={k: fm[k] for k in CALL_KEYS if fm.get(k) not in (None, "")} if fm.get("rating") else {},
                           company=(str(fm["company"]) if fm.get("company") else None), status=fm.get("status"),
                           stack=[str(s) for s in (fm.get("stack") or [])], draft=draft,
                           published=(path in live_paths) and not draft, source_hint=fm.get("source"),
                           local_file=str(f), category=fm.get("category"))
            for key in ("facts", "highlights"):
                for item in fm.get(key) or []:
                    if isinstance(item, dict):
                        page.facts.append((str(item.get("label", "")), str(item.get("value", ""))))
            links = []
            for item in fm.get("links") or []:
                if isinstance(item, dict) and item.get("url"):
                    links.append(str(item["url"]))
                elif isinstance(item, str):
                    links.append(item)
            links += re.findall(r"https?://github\.com/[^\s)\"'>]+", parsed.text)
            page.links = sorted({l.rstrip(".,") for l in links})
            page.text = parsed.text             # line numbers stay aligned with the source file
            page.content_hash = sha1(page.text, page.facts, page.draft, page.published)
            pages.append(page)
    return pages
