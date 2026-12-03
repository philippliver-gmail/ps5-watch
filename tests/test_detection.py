"""End-to-end tests: realistic fixture pages -> real extract.js in Chrome -> real decide() with the real config.

Each fixture recreates a trap seen on Australian retailer pages (Dec 2026) or a common bot-protection page.
Run:  pytest -q
"""
from __future__ import annotations

import asyncio
import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ps5watch import detect  # noqa: E402
from ps5watch.browser import Session  # noqa: E402
from run import load_config  # noqa: E402

CHROME = os.environ.get("PS5WATCH_CHROME") or shutil.which("google-chrome") or shutil.which("chromium")


def page(main: str, head: str = "", title: str = "Product") -> str:
    # Every fixture carries site chrome that must be ignored: a header "Add to cart" and footer "Sold out / Notify me".
    return f"""<!doctype html><html><head><title>{title}</title>{head}
<style>body{{font-family:sans-serif}} .spacer{{height:1600px}}</style></head><body>
<header class="site-header"><nav><a href="/">Home</a> <button>Add to cart</button></nav></header>
<main>{main}</main>
<footer>Sold out items may not be restocked. <a href="/n">Notify me</a></footer></body></html>"""


LD_IN = '<script type="application/ld+json">{"@context":"https://schema.org","@type":"Product","name":"x","offers":{"@type":"Offer","price":"%s","availability":"https://schema.org/InStock"}}</script>'

CASES = [
    # name, model, retailer, expected, html
    ("in_stock_basic", "pro", None, detect.IN_STOCK, page(f"""
<div class="product-detail"><div class="gallery"><img alt="PlayStation 5 Pro" width="300" height="200"></div>
<div class="info"><h1>PS5 PlayStation 5 Pro Console</h1><div class="price">$1,399.95</div>
<div>Home Delivery<br>Available</div>
<form action="/cart/add"><button type="submit" class="btn btn-primary">Add to Cart</button></form></div></div>
<section class="you-may-also-like"><h2>You may also like</h2>
<div class="tile">DualSense Edge <span>Sold out</span> <button>Add to cart</button></div></section>
{LD_IN % '1399.95'}""")),

    # Sony Store AU, Pro page today: "Add to Cart" still rendered, but SOLD_OUT badge + "currently unavailable" + OutOfStock meta.
    ("sony_sold_out_with_add_to_cart", "pro", None, detect.OUT, page("""
<div class="product"><div class="images"><img alt="SOLD_OUT" width="200" height="200"></div>
<h1>PlayStation 5 Pro Console</h1><button class="add-to-cart">Add to Cart</button>
<p>This item is currently unavailable</p><button class="add-to-cart sticky">Add to Cart</button></div>""",
        head='<meta property="product:availability" content="https://schema.org/OutOfStock"><meta property="product:price:amount" content="1399.95">')),

    ("disabled_attribute", "digital", None, detect.OUT, page("""
<div class="pdp"><h1>PlayStation 5 Digital Edition – 825GB</h1><div>$919</div>
<button disabled>Add to Cart</button></div>""")),

    ("disabled_by_class_and_bnpl_link", "disc", None, detect.OUT, page("""
<div class="pdp"><h1>PlayStation 5 Disc Console</h1><div>$949</div>
<a href="/afterpay" class="info">Buy now pay later</a>
<a href="#" class="btn btn--disabled">Add To Basket</a></div>""")),

    # Main product silently lost its buy box; a product grid below still has enabled buttons.
    ("grid_buttons_only", "pro", None, detect.OUT, page("""
<div class="pdp"><h1>PlayStation 5 Pro Console</h1><div>$1398</div></div>
<div class="spacer"></div><div class="product-grid">""" + "".join(
        f'<div class="card">Item {i} $59 <button>Add to cart</button></div>' for i in range(6)) + "</div>")),

    # Same, but only two tiles (passes the button-count rule; must be caught by distance from title).
    ("two_far_tiles_only", "pro", None, detect.OUT, page("""
<div class="pdp"><h1>PlayStation 5 Pro Console</h1><div>$1398</div></div>
<div class="spacer"></div><div class="grid"><div>Game A $79 <button>Add to cart</button></div>
<div>Game B $69 <button>Add to cart</button></div></div>""")),

    ("blocked_akamai", "disc", None, detect.BLOCKED, """<html><head><title>Access Denied</title></head><body>
<h1>Access Denied</h1>You don't have permission to access "http://www.bigw.com.au/product/x" on this server.<p>Reference #18.4f2</p></body></html>"""),

    ("blocked_incapsula", "disc", None, detect.BLOCKED, """<html><head><meta name="robots" content="noindex,nofollow">
<script src="/_Incapsula_Resource?SWJIYLWA=719d34d31c8e3a6e6fffd425f7e032f3"></script></head><body></body></html>"""),

    ("blocked_amazon_captcha", "pro", "amazon", detect.BLOCKED, """<html><head><title>Amazon.com.au</title></head><body>
<h4>Enter the characters you see below</h4><p>Sorry, we just need to make sure you're not a robot.</p>
<form action="/errors/validateCaptcha"><input name="field-keywords"><button>Continue shopping</button></form></body></html>"""),

    ("wrong_product_redirect", "pro", None, detect.WRONG_PAGE, page("""
<div class="pdp"><h1>DualSense Wireless Controller – Midnight Black</h1><div>$119</div><button>Add to cart</button></div>""")),

    ("preowned_listing", "pro", None, detect.WRONG_PAGE, page("""
<div class="pdp"><h1>PlayStation 5 Pro Disc Console (Refurbished by EB Games) (preowned)</h1><div>$1,318.00</div><button>Add to cart</button></div>""")),

    # Big W / Kmart / Everyday style marketplace listing.
    ("marketplace_seller", "disc", None, detect.NOT_FIRST_PARTY, page("""
<div class="pdp"><h1>PlayStation 5 Console (Slim)</h1><div>$1,165</div><div>Delivery Only · Online Only</div>
<div>Sold &amp; shipped by Skyphonez - a Marketplace Seller</div><button>Add to cart</button></div>""")),

    ("preorder", "pro", None, detect.PREORDER, page("""
<div class="pdp"><h1>PS5 PlayStation 5 Pro Console</h1><div>$1,399.95</div><button>Pre-order now</button></div>""")),

    # Store-level "out of stock" must not hide genuine online stock.
    ("store_level_negative_only", "disc", None, detect.IN_STOCK, page("""
<div class="pdp"><h1>PS5 PlayStation 5 Slim Console</h1><div>$999</div>
<div class="fulfil"><div>Click &amp; Collect</div><div>Out of stock at Bondi Junction</div>
<div>Home Delivery</div><div>Available</div></div><button>Add to cart</button></div>""")),

    ("home_delivery_unavailable", "disc", None, detect.OUT, page("""
<div class="pdp"><h1>PlayStation 5 (Slim) Disc Console</h1><div>$999.95</div>
<div>Click &amp; Collect</div><div>No store set</div><div>Home Delivery</div><div>Unavailable</div>
<button>Add to Cart</button></div>""")),

    # EB Games timed drop: countdown shown, buy button hidden until it ends.
    ("eb_countdown", "pro", None, detect.OUT, page("""
<div class="pdp"><h1>PlayStation 5 Pro Console</h1><div>$1,399.95</div>
<div>Available to purchase in</div><div>Days Hours Minutes Seconds</div>
<button style="display:none">Add to Cart</button></div>""")),

    ("hidden_sold_out_template", "digital", None, detect.IN_STOCK, page("""
<div class="pdp"><h1>PS5 PlayStation 5 Slim Digital Console (825GB)</h1><div>$919</div>
<div style="display:none">Sold out</div><template><p>Sold out</p></template><button>Add to cart</button></div>""")),

    ("scalper_price", "digital", None, detect.SUSPECT, page("""
<div class="pdp"><h1>PlayStation 5 Slim Digital Console</h1><div>$1,899.00</div><button>Add to cart</button></div>""")),

    ("structured_out_of_stock", "digital", None, detect.OUT, page(
        """<div class="pdp"><h1>PlayStation 5 Digital Edition 825GB</h1><div>$919</div><button>Add to cart</button></div>""",
        head='<script type="application/ld+json">{"@type":"Product","name":"PS5 Digital","offers":{"@type":"Offer","price":"919","availability":"http://schema.org/OutOfStock"}}</script>')),

    # Amazon: twister says another format is unavailable; buy box is in stock and sold by Amazon AU.
    ("amazon_in_stock", "digital", "amazon", detect.IN_STOCK, page("""
<div id="dp"><div id="centerCol"><h1 id="title"><span id="productTitle">PlayStation 5 Slim Digital Console (825GB)</span></h1>
<div id="twister">PS5 Disc <span>Currently unavailable</span></div></div>
<div id="rightCol"><div id="desktop_buybox"><div id="corePrice_feature_div"><span class="a-offscreen">$919.95</span></div>
<div id="availability"><span>In stock</span></div>
<input id="add-to-cart-button" type="submit" value="Add to Cart">
<div id="tabular-buybox">Ships from Amazon AU Sold by Amazon AU</div></div></div></div>
<div id="sims-consolidated">Sold by: Amazon Resale <span>Currently unavailable</span></div>""")),

    ("amazon_resale_buybox", "digital", "amazon", detect.NOT_FIRST_PARTY, page("""
<div id="dp"><h1 id="title"><span id="productTitle">PlayStation 5 Slim Digital Console (825GB)</span></h1>
<div id="desktop_buybox"><div id="corePrice_feature_div"><span class="a-offscreen">$812.00</span></div>
<div id="availability">In stock</div><input id="add-to-cart-button" type="submit" value="Add to Cart">
<div id="tabular-buybox">Ships from Amazon Sold by Amazon Resale</div></div></div>""")),

    ("amazon_currently_unavailable", "pro", "amazon", detect.OUT, page("""
<div id="dp"><h1 id="title"><span id="productTitle">PlayStation 5 Pro Console</span></h1>
<div id="availability">Currently unavailable. We don't know when or if this item will be back in stock.</div>
<div id="buybox"><a href="/gp/offer-listing">See All Buying Options</a></div></div>""")),
]


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    if not CHROME:
        pytest.skip("No Chrome/Chromium found; set PS5WATCH_CHROME")
    cfg, settings, det, models = load_config(ROOT / "config.yaml")
    settings.update(user_data_dir=None, executable_path=CHROME, channel=None, polite_delay_s=[0, 0],
                    settle_ms=300, extra_wait_ms=50, concurrency=6)
    amazon = {k: v for k, v in next(r for r in cfg["retailers"] if r["id"] == "amazon").items() if k != "products"}
    d = tmp_path_factory.mktemp("fixtures")
    jobs = []
    for name, model, retailer, _expected, html in CASES:
        f = d / f"{name}.html"
        f.write_text(html)
        base = dict(amazon) if retailer == "amazon" else {}
        jobs.append({**base, "id": name, "retailer_id": name, "retailer": "Test", "model": model, "url": f.as_uri()})

    async def go():
        async with Session(settings, det) as s:
            return await s.fetch_many(jobs)

    sigs = asyncio.run(go())
    return {j["id"]: (detect.decide(sg, j, models[j["model"]], det), sg) for j, sg in zip(jobs, sigs)}


@pytest.mark.parametrize("name,expected", [(c[0], c[3]) for c in CASES])
def test_fixture(results, name, expected):
    r, sig = results[name]
    assert r.status == expected, f"{name}: got {r.status} ({r.why}) notes={r.notes} buttons={sig.get('buttons')}"


def test_negative_context_rules():
    det = detect.merged_defaults(None)
    decisive, store = detect.find_negatives("Click & Collect\nOut of stock\nHome Delivery\nAvailable", det, [])
    assert not decisive and store
    decisive, _ = detect.find_negatives("Home Delivery\nOut of stock", det, [])
    assert decisive
    decisive, _ = detect.find_negatives("Out of stock online", det, [])
    assert decisive


def test_buy_regex_ignores_afterpay_blurb():
    import re
    rx = re.compile(detect.DEFAULTS["buy_regex"], re.I)
    assert rx.search("Add to Cart") and rx.search("ADD TO BASKET") and rx.search("Pre-order now")
    assert not rx.search("Buy now pay later") and not rx.search("Buy now, pay later")
    assert not rx.search("Add to wishlist")


def test_alert_flow(tmp_path, monkeypatch):
    import run
    monkeypatch.setattr(run, "STATE_FILE", tmp_path / "state.json")
    sent = []
    send = lambda t, b, u=None, urgent=False: sent.append((t, urgent))
    models = {"pro": {"label": "PS5 Pro"}}
    jobs = [{"id": "x-pro", "retailer": "X", "model": "pro", "url": "https://x"}]
    settings = {"realert_minutes": 30, "blocked_alert_after_runs": 3}
    R = detect.Result
    run.handle_alerts(jobs, [R(detect.OUT, ["sold out"])], models, settings, send)
    assert sent == []
    run.handle_alerts(jobs, [R(detect.IN_STOCK, ["ok"], price=1399.95, button="Add to cart")], models, settings, send)
    assert len(sent) == 1 and sent[0][1] is True and "IN STOCK" in sent[0][0]
    run.handle_alerts(jobs, [R(detect.IN_STOCK, ["ok"], price=1399.95, button="Add to cart")], models, settings, send)
    assert len(sent) == 1  # no repeat inside the re-alert window
    for _ in range(4):
        run.handle_alerts(jobs, [R(detect.BLOCKED, ["HTTP 403"])], models, settings, send)
    assert len(sent) == 2 and "can't see" in sent[1][0]  # exactly one coverage warning per streak


def test_redirect_to_category_is_delisted():
    det = detect.merged_defaults(None)
    model = {"must": ["play\\s*station\\W{0,3}5"], "must_not": [], "price_range": [700, 1250]}
    sig = {"http_status": 200, "final_url": "https://www.thegoodguys.com.au/gaming/consoles/playstation-5-consoles",
           "title": {"h1": "PlayStation 5 Consoles"}, "body_len": 5000, "raw_head": "", "buttons": []}
    job = {"url": "https://www.thegoodguys.com.au/playstation-5-console-slim-166601"}
    assert detect.decide(sig, job, model, det).status == detect.DELISTED
    sig["final_url"] = job["url"] + "?srsltid=abc"
    assert detect.decide(sig, job, model, det).status != detect.DELISTED
    job2 = {"url": "https://store.sony.com.au/playstation-5-console/PLAYSTATION5PRO.html"}
    assert detect.redirect_problem(job2["url"], "https://store.sony.com.au/playstation-5-console/PLAYSTATION5PRO.html") is None
