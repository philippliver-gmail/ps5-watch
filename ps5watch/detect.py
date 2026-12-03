"""Turns raw page signals (from extract.js) into a stock decision.

Philosophy: an alert must never fire on a guess. IN_STOCK needs every one of these:
  * the page is not a bot challenge / error page
  * the product title matches the model we expect (not a controller, not pre-owned, not a bundle we didn't ask for)
  * the seller is the retailer itself, not a marketplace reseller
  * no visible "sold out / unavailable / notify me" style text outside recommendation blocks
  * structured data (JSON-LD / meta) does not say OutOfStock
  * an enabled, visible buy button sits next to the product title (not in a carousel)
  * if a price can be found, it sits inside the sane band for that model (filters scalpers and accessories)
Anything less is OUT_OF_STOCK, BLOCKED, WRONG_PAGE, NOT_FIRST_PARTY, SUSPECT or UNKNOWN, none of which alert.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

IN_STOCK = "IN_STOCK"
PREORDER = "PREORDER"
OUT = "OUT_OF_STOCK"
BLOCKED = "BLOCKED"
WRONG_PAGE = "WRONG_PAGE"
NOT_FIRST_PARTY = "NOT_FIRST_PARTY"
SUSPECT = "SUSPECT"
UNKNOWN = "UNKNOWN"
ERROR = "ERROR"
UNCONFIRMED = "UNCONFIRMED"
DELISTED = "DELISTED"
ALERTABLE = {IN_STOCK, PREORDER}

DEFAULTS: dict = {
    # Button text that means "you can buy this now". Note: "Buy now, pay later" (Afterpay blurbs) is excluded.
    "buy_regex": r"\b(add (it )?to (my )?(cart|bag|basket|trolley)|buy (it )?now(?!,? ?pay)|pre-?order( now)?|reserve now)\b",
    "preorder_regex": r"pre-?order|reserve now",
    "disabled_class_regex": r"(^|[\s_-])(is-)?(disabled|inactive|unavailable|sold-?out|out-?of-?stock)($|[\s_-])",
    # class/id tokens that mark containers we never trust (recommendation carousels, reviews, site chrome)
    "exclude_segments": [
        "recommend", "recommended", "recommendation", "recommendations", "recs", "related", "upsell", "upsells",
        "crosssell", "cross", "also", "frequently", "fbt", "recently", "similar", "sponsored", "ads", "sims",
        "minicart", "mini", "megamenu", "newsletter", "cookie", "cookies", "consent", "breadcrumb", "breadcrumbs",
        "review", "reviews", "ratings", "footer", "navbar",
    ],
    "negative_phrases": [
        r"sold[\s_-]*out",
        r"out[\s_-]*of[\s_-]*stock",
        r"currently\s+unavailable",
        r"temporarily\s+(out of stock|unavailable)",
        r"(unavailable|not available)\s+(online|for (home )?delivery)",
        r"(home\s*)?delivery\s*:?\s*(currently\s*)?(unavailable|not available)",
        r"no longer available",
        r"notify me",
        r"email me when",
        r"register (your )?interest",
        r"coming soon",
        r"available to purchase in",          # EB Games timed-drop countdown
        r"(you can )?only (buy|purchase) (this )?in[- ]?store",
        r"in[- ]?store only",
        r"special order",
        r"don't know when or if this item will be back",
    ],
    # A negative phrase on a line about a physical store is recorded but not decisive.
    "store_context_regex": r"in[- ]?store|at (this|your|selected|nearby|the) store|store stock|click\s*(&|and)\s*collect|pick ?up|nearby stores?|no store set",
    "online_context_regex": r"deliver|online|ship|post(age)?\b",
    "blocked_markers": [
        "access denied", "you don't have permission to access", "pardon our interruption", "incapsula incident",
        "request unsuccessful", "are you a robot", "not a robot", "robot check", "enter the characters you see below",
        "verify you are a human", "verify you are human", "human verification", "press & hold", "press and hold",
        "checking your browser", "just a moment...", "attention required", "unusual traffic", "too many requests",
        "the requested url was rejected", "error 1020", "bot detection",
    ],
    "seller_must_not_match": [r"a marketplace seller", r"sold (and|&) shipped by[^\n]{0,60}marketplace"],
    "max_lca_buttons": 3,
    "max_title_distance_px": 1200,   # buy button must be within this vertical distance of the product title
}


@dataclass
class Result:
    status: str
    reasons: list[str] = field(default_factory=list)
    title: str | None = None
    price: float | None = None
    button: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def why(self) -> str:
        return "; ".join(self.reasons)


def merged_defaults(overrides: dict | None) -> dict:
    d = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
    for k, v in (overrides or {}).items():
        if k.startswith("extra_") and k[6:] in d:
            d[k[6:]] = d[k[6:]] + list(v)
        else:
            d[k] = v
    return d


# ---------------------------------------------------------------------------
# individual checks
# ---------------------------------------------------------------------------

def blocked_reason(sig: dict, det: dict) -> str | None:
    status = sig.get("http_status")
    if status in (401, 403, 407, 429, 503):
        return f"HTTP {status}"
    head = f"{(sig.get('title') or {}).get('doc') or ''}\n{sig.get('raw_head') or ''}".lower()
    for marker in det["blocked_markers"]:
        if marker in head:
            return f"challenge page ('{marker}')"
    has_h1 = bool((sig.get("title") or {}).get("h1"))
    body_len = sig.get("body_len") or 0
    if sig.get("challenge_elements") and (not has_h1 or body_len < 1500):
        return f"bot-protection element {sig['challenge_elements'][0]}"
    if body_len < 200 and not has_h1:
        return "near-empty page (likely blocked or not rendered)"
    return None


def redirect_problem(job_url: str, final_url: str | None) -> str | None:
    """The configured page's identifier (last path segment) must survive any redirect."""
    if not final_url or job_url.startswith("file:"):
        return None
    from urllib.parse import urlparse
    seg = [s for s in urlparse(job_url).path.split("/") if s]
    if not seg:
        return None
    key = seg[-1].rsplit(".", 1)[0].lower()
    if key and key not in final_url.lower():
        return f"redirected to {final_url[:90]} (product page removed?)"
    return None


def page_title(sig: dict) -> str:
    t = sig.get("title") or {}
    return t.get("h1") or t.get("og") or (sig.get("ld_names") or [None])[0] or t.get("doc") or ""


def identity_problem(title: str, model: dict) -> str | None:
    if not title:
        return "no product title found"
    for pat in model.get("must", []):
        if not re.search(pat, title, re.I):
            return f"title '{title[:70]}' lacks /{pat}/"
    for pat in model.get("must_not", []):
        if re.search(pat, title, re.I):
            return f"title '{title[:70]}' matches excluded /{pat}/"
    return None


def seller_problem(sig: dict, job: dict, det: dict) -> str | None:
    # With a seller_selector configured, only that box counts (an empty box fails a must_match rule).
    text = (sig.get("seller_text") or "") if job.get("seller_selector") else (sig.get("visible_text") or "")
    for pat in job.get("seller_must_match", []):
        if not re.search(pat, text, re.I):
            return f"seller check: /{pat}/ not found"
    for pat in det["seller_must_not_match"] + list(job.get("seller_must_not_match", [])):
        m = re.search(pat, text, re.I)
        if m:
            return f"seller check: '{m.group(0)[:60]}'"
    return None


def find_negatives(text: str, det: dict, ignore: list[str]) -> tuple[list[str], list[str]]:
    """Returns (decisive, store_level) snippets."""
    decisive: list[str] = []
    store_level: list[str] = []
    store_re = re.compile(det["store_context_regex"], re.I)
    online_re = re.compile(det["online_context_regex"], re.I)
    for pat in det["negative_phrases"]:
        for m in re.finditer(pat, text, re.I):
            ls = text.rfind("\n", 0, m.start()) + 1
            le = text.find("\n", m.end())
            line = text[ls: le if le != -1 else len(text)]
            prev = text[text.rfind("\n", 0, max(ls - 1, 0)) + 1: max(ls - 1, 0)] if ls > 0 else ""
            snippet = (prev + " | " + line).strip(" |").replace("\n", " ")[:140]
            if any(re.search(ig, line, re.I) for ig in ignore):
                continue
            ctx = prev + "\n" + line
            if store_re.search(ctx) and not online_re.search(ctx):
                store_level.append(snippet)
            else:
                decisive.append(snippet)
    # de-duplicate while keeping order
    return list(dict.fromkeys(decisive)), list(dict.fromkeys(store_level))


def negative_text(sig: dict) -> str:
    if sig.get("negatives_text"):
        return sig["negatives_text"]
    return (sig.get("visible_text") or "") + "\n" + "\n".join(sig.get("badge_texts") or [])


def structured_state(sig: dict) -> str | None:
    seen = set()
    for v in sig.get("availability") or []:
        v = v.lower().replace(" ", "").replace("_", "")
        if any(k in v for k in ("outofstock", "soldout", "discontinued", "instoreonly")):
            seen.add("out")
        elif any(k in v for k in ("preorder", "presale", "backorder")):
            seen.add("preorder")
        elif any(k in v for k in ("instock", "limitedavailability", "onlineonly")):
            seen.add("in")
    if not seen:
        return None
    if seen == {"out"}:
        return "out"
    if "in" in seen and "out" not in seen:
        return "in"
    if seen == {"preorder"}:
        return "preorder"
    return "mixed"


PRICE_RE = re.compile(r"(?:A?\$|AUD\s?)\s?(\d{1,3}(?:,\d{3})+|\d{2,5})(?:\.(\d{2}))?")


def price_candidates(sig: dict) -> list[tuple[float, str]]:
    structured = [(p["value"], p["source"]) for p in sig.get("structured_prices") or []]
    sel = [(float(m.group(1).replace(",", "") + "." + (m.group(2) or "0")), "selector")
           for m in PRICE_RE.finditer(sig.get("price_selector_text") or "")]
    if sel:
        return sel
    if structured:
        return structured
    return [(float(m.group(1).replace(",", "") + "." + (m.group(2) or "0")), "text")
            for m in PRICE_RE.finditer(sig.get("scope_text") or "")]


# ---------------------------------------------------------------------------
# decision
# ---------------------------------------------------------------------------

def decide(sig: dict, job: dict, model: dict, det: dict) -> Result:
    if sig.get("error"):
        return Result(ERROR, [sig["error"]])

    reason = blocked_reason(sig, det)
    if reason:
        return Result(BLOCKED, [reason], title=page_title(sig))

    status = sig.get("http_status")
    if status in (404, 410):
        return Result(WRONG_PAGE, [f"HTTP {status}: product page gone, update the URL"])
    if status and status >= 500:
        return Result(ERROR, [f"HTTP {status}"])

    moved = redirect_problem(job.get("url", ""), sig.get("final_url"))
    if moved:
        return Result(DELISTED, [moved], title=page_title(sig))

    title = page_title(sig)
    problem = identity_problem(title, model)
    if problem:
        return Result(WRONG_PAGE, [problem], title=title)

    res = Result(UNKNOWN, title=title)

    decisive, store_level = find_negatives(negative_text(sig), det, job.get("ignore_negative", []))
    if store_level:
        res.notes.append("store-level only: " + " / ".join(store_level[:2]))
    if decisive:
        res.status, res.reasons = OUT, ["page says: " + " / ".join(decisive[:3])]
        return res

    ld = structured_state(sig)
    if ld == "out":
        res.status, res.reasons = OUT, ["structured data says OutOfStock"]
        return res

    buttons = [b for b in sig.get("buttons") or [] if b.get("visible") and not b.get("excluded")]
    if job.get("buy_button_selector"):
        by_sel = [b for b in buttons if b.get("by_selector")]
        buttons = by_sel
    has_title_anchor = bool((sig.get("title") or {}).get("h1"))
    if has_title_anchor:
        near = [b for b in buttons if b.get("lca_is_root") is False
                and (b.get("lca_button_count") or 0) <= int(det["max_lca_buttons"])
                and abs(b.get("dy") or 0) <= int(det["max_title_distance_px"])]
    else:
        near = buttons
        res.notes.append("no <h1>; could not check button proximity")
    enabled = [b for b in near if not b.get("disabled")]
    if not enabled:
        if any(b.get("disabled") for b in near):
            res.status, res.reasons = OUT, [f"buy button disabled ('{near[0]['text']}')"]
        elif buttons:
            res.status, res.reasons = OUT, ["only buy buttons found are away from the product (carousel/other items)"]
        else:
            res.status, res.reasons = OUT, ["no buy button"]
        return res
    primary = sorted(enabled, key=lambda b: (b.get("lca_depth") or 99))[0]
    res.button = primary["text"]

    problem = seller_problem(sig, job, det)
    if problem:
        res.status, res.reasons = NOT_FIRST_PARTY, [problem]
        return res

    lo, hi = model.get("price_range", [0, 10**9])
    cands = price_candidates(sig)
    in_band = [p for p, _ in cands if lo <= p <= hi]
    if in_band:
        res.price = in_band[0]
    elif cands:
        res.status = SUSPECT
        res.price = cands[0][0]
        res.reasons = [f"buy button present but price ${cands[0][0]:,.2f} is outside ${lo}-${hi} (scalper, deposit or wrong item?)"]
        return res
    else:
        res.notes.append("price not found; identity + button + no-negatives still passed")

    is_pre = re.search(det["preorder_regex"], primary["text"], re.I) or ld == "preorder"
    res.status = PREORDER if is_pre else IN_STOCK
    res.reasons = [f"enabled '{primary['text']}' next to title" + (", JSON-LD InStock" if ld == "in" else "")]
    return res
