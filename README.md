# PS5 stock watcher (Australia)

Loads 24 PS5 product pages across 10 Australian retailers in a real (headless) Chrome, decides whether each one can actually be bought right now, and pushes an alert to your phone only when it's sure.

## What it watches

| Retailer | Disc | Digital | Pro |
|---|---|---|---|
| JB Hi-Fi | ✓ | ✓ | ✓ |
| EB Games | ✓ | ✓ | ✓ (timed drops: countdown counts as out) |
| Amazon AU (sold by Amazon AU only) | needs ASIN | ✓ | ✓ |
| Big W (not Big W Market sellers) | ✓ | ✓ | needs URL |
| Target | ✓ | ✓ | ✓ |
| Harvey Norman | ✓ | ✓ | ✓ (URL is a best guess) |
| The Good Guys | ✓ | ✓ | doesn't range it |
| Sony Store AU | ✓ | ✓ | ✓ |
| The Gamesmen | ✓ | needs URL | needs URL |
| Telstra (outright) | needs URL | ✓ | ✓ |

Every URL is in `config.yaml`. To add one, paste it under the retailer with its model.

**On GitHub Actions (4 Dec 2026):** EB Games, Amazon, Big W, Sony Store and The Gamesmen refuse automated access from GitHub's servers (403 / captcha), so they're set to `enabled: false`. The hosted watcher covers JB Hi-Fi, Target, Harvey Norman, Telstra and The Good Guys (currently delisted). Run it from a home machine to include the others.

## How it avoids false positives

A page is `IN_STOCK` only if **all** of these hold, and then it's loaded a second time 20 s later and must say the same thing:

1. **Not a bot wall.** Akamai "Access Denied", Incapsula, Amazon captcha, Cloudflare and so on all show as `BLOCKED`, never as in or out of stock.
2. **Right product.** The title must match the model (Pro must say "Pro", Digital must say "digital") and must not be pre-owned, refurbished, a controller, a disc drive, a deposit and so on. A redirect to a different page shows as `WRONG_PAGE`.
3. **No "sold out" text anywhere that counts.** It checks for sold out, out of stock, currently unavailable, notify me, coming soon, "available to purchase in" (EB countdown), "home delivery unavailable", "in-store only" and similar. Text inside recommendation carousels, reviews, the header and the footer is ignored, and so is hidden template text. A store-only line ("Click & Collect: out of stock at Bondi") is noted but doesn't count against online stock.
4. **Structured data agrees.** If the page's JSON-LD or meta tags say OutOfStock, the result is out.
5. **An enabled buy button sits next to the title.** It has to be visible, not disabled (by attribute, ARIA or CSS class), share a container with the product title, and be within about 1,200 px of it. Carousel and grid buttons for other items don't count. "Buy now, pay later" blurbs don't count either.
6. **The retailer is the seller.** Marketplace listings show as `NOT_FIRST_PARTY`. On Amazon, the buy box must say "Sold by Amazon" and not Amazon Resale.
7. **The price makes sense.** If a price is found, it must fall inside the model's band in `config.yaml`. Scalper prices show as `SUSPECT`.

This matters in practice. Sony's sold-out Pro page still shows two **Add to Cart** buttons today, next to "This item is currently unavailable" and an OutOfStock tag. A naive scraper would alert on it, and this one says `OUT_OF_STOCK`. `tests/` recreates that page and 21 other traps. Run `pytest -q`.

## Setup (Mac)

```bash
cd ps5-stock-checker
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium      # or skip this and set `channel: chrome` in config.yaml to use your Chrome
```

**Phone alerts:** install the free **ntfy** app, subscribe to a topic name nobody will guess, then:

```bash
export NTFY_TOPIC=ps5-philipp-<random>
python run.py notify-test
```

(Telegram also works: set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.) Tapping the alert opens the product page.

## First run: calibrate

```bash
python run.py calibrate
open calibration/report.html
```

This gives one card per page with a screenshot, the status and the signals behind it. Check that each status matches what the screenshot shows. Expect some `BLOCKED` results (Harvey Norman, Big W and Amazon all run bot protection). If that happens, set `channel: chrome` (and optionally `headless: false`) in `config.yaml` and rerun. A home connection gets blocked far less often than a cloud server.

If a page is misjudged, the card shows why. Fix it per retailer in `config.yaml`:

- `ignore_negative: ['some phrase']` stops a site-wide banner being read as "sold out".
- `buy_button_selector` / `title_selector` / `price_selector` pin down exact elements (see the Amazon entry).
- `seller_must_match` / `seller_must_not_match` set marketplace rules.

## Run

```bash
python run.py check                    # all pages
python run.py check --model pro        # just the Pro
python run.py check --only jbhifi,amazon --no-alerts
```

Alerts:

- **In stock / pre-order open:** urgent push, repeated every 30 min while it stays in stock.
- **Retailer blocked or erroring 6 runs in a row:** one warning, so you know that retailer isn't covered.
- **URL now points at the wrong product:** one warning.

State lives in `state.json`. Exit code is always 0.

## Statuses

`IN_STOCK`, `PREORDER` (both alert) · `OUT_OF_STOCK` · `BLOCKED` · `WRONG_PAGE` · `NOT_FIRST_PARTY` · `SUSPECT` · `UNCONFIRMED` (passed once, failed the re-check) · `ERROR` (network/timeout)

## Hosted on GitHub Actions

`.github/workflows/ps5-watch.yml` runs `check` every 10 minutes, for free in a public repo.

- **Alerts:** a confirmed hit opens an issue titled `PS5 IN STOCK: ...` that @mentions you, which triggers a GitHub app push and an email. It gets re-pinged every 30 min while still in stock and closes itself when the stock is gone. Open issues show what's buyable right now.
- **Results:** every run page (Actions tab) has a table of all 24 pages.
- **Manual runs:** Actions → ps5-watch → Run workflow → `calibrate` (screenshots go to the `calibration` branch) or `notify-test`.
- **Faster phone push (optional):** add a repo secret `NTFY_TOPIC` and subscribe to it in the ntfy app.
- **To pause:** Actions → ps5-watch → ⋯ → Disable workflow.

GitHub pauses scheduled workflows in a repo with no activity for 60 days.
