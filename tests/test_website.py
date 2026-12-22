import re

from bs4 import BeautifulSoup

from quant_terminal.connectors.website import parse_live_page, parse_sheet_call, unreadable_calls
from quant_terminal.db import DB
from quant_terminal.ingest import Ctx
from quant_terminal.sync import check_calls_readable

SHEET = """<html><body><article><header><h1 class="post__title">Wynn</h1></header>
<section class="sheet sheet--neutral"><div class="sheet__head"><div class="sheet__id"><span class="sheet__ticker">WYNN</span>
<span class="sheet__company">Wynn Resorts · NASDAQ</span></div><span class="pill pill--neutral pill--lg">Watchlist</span></div>
<dl class="sheet__facts"><div><dt>Price, 12 Oct 2026</dt><dd>$74.96</dd></div>
<div><dt>Base-case value (SOTP)</dt><dd>$75 <span>+0%</span></dd></div>
<div><dt>Probability-weighted (SOTP)</dt><dd>$70 <span>−7%</span></dd></div>
<div><dt>DCF base / weighted</dt><dd>$87 / $79</dd></div>
<div><dt>Horizon</dt><dd>3 years</dd></div></dl>
<figure class="range"><div class="range__lbl"><b>Bear</b><span>$38 · 25%</span></div><div class="range__lbl"><b>Base</b><span>$75 · 45%</span></div></figure>
</section><div class="post__body"><p>Text.</p></div></article></body></html>"""


def test_sheet_call_ignores_secondary_methods():
    call = parse_sheet_call(BeautifulSoup(SHEET, "html.parser"))
    assert call["rating"] == "watchlist" and call["price"] == 74.96
    assert call["target"] == 75 and call["weighted"] == 70
    assert call["scenarios"] == [{"label": "Bear", "value": 38.0, "prob": 25}, {"label": "Base", "value": 75.0, "prob": 45}]


def test_live_page_tickers():
    page = parse_live_page("https://example.org/research/wynn/", SHEET)
    assert page.ticker == "WYNN" and page.tickers == ["WYNN"] and page.call["weighted"] == 70


# The newer page design: the call sits in a key box (aside.doc-key) with a rating stamp, the title in .doc-head.
KEYBOX = """<html><head><title>Acme: priced for perfection · A. Writer</title><meta property="og:site_name" content="A. Writer">
</head><body><main><div class="doc-paper"><div class="doc-band"><div class="tm-wrap doc-band__inner">
<span><b>A. Writer</b>, equity research: investment memo</span><span><time datetime="2026-10-04">4 October 2026</time>, 9 min read</span>
</div></div><article class="doc"><header class="doc-head"><h1>Acme: priced for perfection</h1>
<p class="doc-sub">The plan needs everything to go right.</p><div class="doc-by"><a href="/about/">A. Writer</a></div></header>
<aside aria-label="Key data" class="doc-key"><div class="doc-key__rating"><span>ACME NASDAQ</span>
<span class="doc-key__stamp doc-key__stamp--short">Short</span></div>
<dl><div><dt>Company</dt><dd class="is-text">Acme Corp.</dd></div><div><dt>Price, 2 Oct 2026</dt><dd>$50.00</dd></div>
<div><dt>Base-case value (DCF)</dt><dd>$40<span class="delta down">−20.0%</span></dd></div>
<div><dt>Probability-weighted</dt><dd>$45<span class="delta down">−10.0%</span></dd></div>
<div><dt>Horizon</dt><dd class="is-text">12 months</dd></div><div><dt>Conviction</dt><dd class="is-text">Moderate</dd></div></dl>
<figure class="range"><div class="range__lbl"><b>Bear</b><span>$20 · 30%</span></div>
<div class="range__lbl"><b>Base</b><span>$40 · 50%</span></div><div class="range__lbl"><b>Bull</b><span>$90 · 20%</span></div></figure>
</aside><div class="prose"><p>Body text. <a href="https://github.com/example/acme-model">model</a></p></div>
<footer class="doc-foot"><div class="doc-tags"><a href="/tags/widgets/">widgets</a></div></footer></article></div></main></body></html>"""

PROJECT_BOX = """<html><head><title>Widget lab · A. Writer</title><meta property="og:site_name" content="A. Writer"></head>
<body><main><div class="doc-band__inner"><span><b>A. Writer</b>, project tear sheet</span></div>
<article class="doc"><header class="doc-head"><h1>Widget lab</h1></header>
<aside aria-label="Project summary" class="doc-key"><div class="doc-key__rating"><span>WDGT, Since Nov 2026</span>
<span class="doc-key__stamp doc-key__stamp--live">Live</span></div>
<dl><div><dt>Tests</dt><dd class="is-text">12 Python</dd></div></dl>
<div class="doc-key__links"><a href="https://github.com/example/widget-lab"><span>Code on GitHub</span><small>github.com</small></a></div>
<ul class="doc-key__stack"><li>Python</li></ul></aside><div class="prose"><p>About widgets.</p></div></article></main></body></html>"""


def test_key_box_design_gives_the_same_call():
    page = parse_live_page("https://example.org/research/acme/", KEYBOX)
    assert page.title == "Acme: priced for perfection" and page.subtitle == "The plan needs everything to go right."
    assert page.kind == "Investment memo" and str(page.date).startswith("2026-10-04")
    assert page.tickers == ["ACME"] and page.ticker == "ACME" and page.company == "Acme Corp."
    c = page.call
    assert c["rating"] == "short" and c["rating_label"] == "Short" and c["price"] == 50.0 and c["price_date"] == "2 Oct 2026"
    assert c["target"] == 40 and c["weighted"] == 45 and c["horizon"] == "12 months" and c["conviction"] == "Moderate"
    assert [(s["label"], s["value"], s["prob"]) for s in c["scenarios"]] == [("Bear", 20.0, 30), ("Base", 40.0, 50), ("Bull", 90.0, 20)]
    assert ("Horizon", "12 months") in page.facts and all(k != "Company" for k, _ in page.facts)
    assert page.tags == ["widgets"] and page.links == ["https://github.com/example/acme-model"]
    assert page.text.startswith("# Acme: priced for perfection") and "Body text." in page.text and "min read" not in page.text


def test_key_box_on_a_project_page_is_a_status_not_a_call():
    page = parse_live_page("https://example.org/projects/widget-lab/", PROJECT_BOX)
    assert page.call == {} and page.tickers == [] and page.kind == "" and page.status == "Live"
    assert page.title == "Widget lab" and page.facts == [("Tests", "12 Python")] and page.stack == ["Python"]
    assert page.links == ["https://github.com/example/widget-lab"]


def test_a_call_the_parser_stops_reading_is_flagged_until_it_reads_again():
    url = "https://example.org/research/acme/"
    good = parse_live_page(url, KEYBOX)
    lost, seen = unreadable_calls({}, [good])                   # the first crawl only records what it read
    assert lost == [] and seen == {"/research/acme/": {"label": "Short", "values": [40.0, 45.0]}}
    # the same note in a page design the parser does not know: the call is still on the page but reads as none
    unknown = parse_live_page(url, KEYBOX.replace('class="doc-key"', 'class="keyfacts"').replace("doc-key__", "keyfacts__"))
    assert unknown.call == {}
    lost, nxt = unreadable_calls(seen, [unknown])
    assert lost == ["/research/acme/"] and nxt == seen            # still expected: flagged on every run until fixed
    assert unreadable_calls(nxt, [unknown])[0] == ["/research/acme/"]
    # the rating still reads but its figures do not
    partial = parse_live_page(url, KEYBOX.replace("<dl>", "<ul>").replace("</dl>", "</ul>"))
    assert partial.call.get("rating") == "short" and not partial.call.get("target")
    assert unreadable_calls(seen, [partial])[0] == ["/research/acme/"]
    assert unreadable_calls(nxt, [good]) == ([], seen)             # reads again: nothing flagged
    # the author takes the call off the page, or the page leaves the site: a change of the call, not of the design
    no_call = parse_live_page(url, re.sub(r"<aside.*?</aside>", "", KEYBOX, flags=re.S))
    assert unreadable_calls(seen, [no_call]) == ([], {})
    assert unreadable_calls(seen, []) == ([], {})


def test_the_website_sync_logs_unreadable_calls(tmp_path):
    db = DB(tmp_path / "t.db")
    rid = db.insert("sync_runs", {"started_at": "2026-12-14T00:00:00+00:00", "mode": "public", "trigger": "test", "status": "running"})
    ctx = Ctx(db=db, settings=None, tax=None, linker=None, run_id=rid)
    url = "https://example.org/research/acme/"
    assert check_calls_readable(ctx, "web:example.org", [parse_live_page(url, KEYBOX)]) == []
    broken = parse_live_page(url, KEYBOX.replace('class="doc-key"', 'class="keyfacts"'))
    assert check_calls_readable(ctx, "web:example.org", [broken]) == ["/research/acme/"]
    e = db.one("SELECT * FROM sync_errors")
    assert e["stage"] == "parse" and e["source_key"] == "web:example.org" and "/research/acme/" in e["message"]
    assert ctx.stats["errors"] == 1                                # the run is reported 'partial', not 'ok'


def test_title_without_heading_drops_the_site_name():
    page = parse_live_page("https://example.org/about/", '<html><head><title>About · A. Writer</title>'
                           '<meta property="og:site_name" content="A. Writer"></head><body><main><p>Hi.</p></main></body></html>')
    assert page.title == "About"
