#!/usr/bin/env python3
"""PS5 stock watcher for Australian retailers.

  python run.py check          one pass over every page; push alert on confirmed stock
  python run.py calibrate      one pass with screenshots -> calibration/report.html (no alerts, no state)
  python run.py notify-test    send a test push to your phone

Options:  --only jbhifi,amazon   --model pro,disc   --no-alerts   --config path/to/config.yaml
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import html
import json
import os
import sys
import time
from pathlib import Path

import yaml

from ps5watch import detect, notify
from ps5watch.browser import Session

ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "state.json"


# ---------------------------------------------------------------- config ----

def load_config(path: Path):
    cfg = yaml.safe_load(path.read_text())
    det = detect.merged_defaults(cfg.get("detection"))
    common = (cfg.get("identity") or {}).get("must_not_all", [])
    models = {k: {**m, "must_not": list(m.get("must_not", [])) + common} for k, m in cfg["models"].items()}
    settings = dict(cfg.get("settings") or {})
    if os.environ.get("PS5WATCH_CHROME"):
        settings["executable_path"] = os.environ["PS5WATCH_CHROME"]
    if os.environ.get("PS5WATCH_CHANNEL"):
        settings["channel"] = os.environ["PS5WATCH_CHANNEL"]
    if settings.get("user_data_dir"):
        settings["user_data_dir"] = str((path.parent / settings["user_data_dir"]).resolve())
    return cfg, settings, det, models


def build_jobs(cfg: dict, only: set | None, model_filter: set | None) -> list[dict]:
    jobs = []
    for r in cfg["retailers"]:
        if (only and r["id"] not in only) or r.get("enabled") is False:
            continue
        for p in r["products"]:
            if (model_filter and p["model"] not in model_filter) or p.get("enabled") is False:
                continue
            job = {k: v for k, v in r.items() if k != "products"}
            job.update(p)
            job.update(retailer_id=r["id"], retailer=r["name"], id=f"{r['id']}-{p['model']}")
            jobs.append(job)
    return jobs


# ------------------------------------------------------------------ run -----

async def run_pass(settings, det, models, jobs, shots_dir: Path | None = None, confirm: bool = True):
    async with Session(settings, det) as sess:
        sigs = await sess.fetch_many(jobs, shots_dir)
        results = [detect.decide(s, j, models[j["model"]], det) for s, j in zip(sigs, jobs)]
        hits = [i for i, r in enumerate(results) if r.status in detect.ALERTABLE]
        if confirm and hits:
            delay = int(settings.get("confirm_delay_s", 20))
            print(f"{len(hits)} possible hit(s); loading again in {delay}s to confirm...")
            await asyncio.sleep(delay)
            again = await sess.fetch_many([jobs[i] for i in hits])
            for i, s2 in zip(hits, again):
                r2 = detect.decide(s2, jobs[i], models[jobs[i]["model"]], det)
                if r2.status != results[i].status:
                    results[i] = detect.Result(detect.UNCONFIRMED,
                                               [f"1st load {results[i].status}, 2nd load {r2.status} ({r2.why})"],
                                               title=r2.title)
    return sigs, results


def print_table(jobs, results, models):
    order = {detect.IN_STOCK: 0, detect.PREORDER: 1, detect.UNCONFIRMED: 2, detect.SUSPECT: 3}
    rows = sorted(zip(jobs, results), key=lambda x: (order.get(x[1].status, 9), x[0]["retailer"]))
    print(f"\n{'RETAILER':<20}{'MODEL':<18}{'STATUS':<17}{'PRICE':>10}  WHY")
    for j, r in rows:
        price = f"${r.price:,.2f}" if r.price else "-"
        print(f"{j['retailer'][:19]:<20}{models[j['model']]['label'][:17]:<18}{r.status:<17}{price:>10}  {r.why[:110]}")
    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    print("\n" + ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())))


def write_job_summary(jobs, results, models):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = ["| Retailer | Model | Status | Price | Why |", "|---|---|---|---|---|"]
    for j, r in sorted(zip(jobs, results), key=lambda x: (x[1].status not in detect.ALERTABLE, x[0]["retailer"])):
        price = f"${r.price:,.2f}" if r.price else ""
        why = r.why.replace("|", "/").replace("\n", " ")[:120]
        lines.append(f"| [{j['retailer']}]({j['url']}) | {models[j['model']]['label']} | **{r.status}** | {price} | {why} |")
    with open(path, "a") as f:
        f.write("\n".join(lines) + "\n")


def iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def handle_alerts(jobs, results, models, settings, send=notify.send):
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    now = time.time()
    for j, r in zip(jobs, results):
        st = state.setdefault(j["id"], {})
        prev = st.get("status")
        if prev != r.status:
            st["since"] = iso(now)
        st.update(status=r.status, why=r.why, checked_at=iso(now), url=j["url"])
        label = models[j["model"]]["label"]

        wants = r.status == detect.IN_STOCK or (r.status == detect.PREORDER and settings.get("alert_on_preorder", True))
        if wants and (prev not in detect.ALERTABLE or now - st.get("last_alert_ts", 0) > settings.get("realert_minutes", 30) * 60):
            kind = "PRE-ORDER OPEN" if r.status == detect.PREORDER else "IN STOCK"
            price = f"${r.price:,.2f}" if r.price else "price not read"
            send(f"PS5 {kind}: {label} @ {j['retailer']}", f"{price} | '{r.button}' | confirmed on 2 loads", j["url"], urgent=True)
            st["last_alert_ts"] = now

        settled = r.status not in (detect.BLOCKED, detect.ERROR, detect.UNCONFIRMED)
        if prev in detect.ALERTABLE and r.status not in detect.ALERTABLE and settled:
            notify.resolve(f"{label} @ {j['retailer']}", f"No longer buyable: {r.status} ({r.why})")

        if r.status in (detect.BLOCKED, detect.ERROR):
            st["bad_streak"] = st.get("bad_streak", 0) + 1
        else:
            st["bad_streak"] = 0
            st.pop("bad_alerted", None)
        limit = settings.get("blocked_alert_after_runs", 6)
        if limit and st["bad_streak"] >= limit and not st.get("bad_alerted"):
            send(f"PS5 watcher can't see {j['retailer']} ({label})",
                 f"{r.status} for {st['bad_streak']} runs in a row: {r.why}. Not being monitored until it clears.", j["url"])
            st["bad_alerted"] = True

        if r.status == detect.WRONG_PAGE and prev != detect.WRONG_PAGE:
            send(f"PS5 watcher: fix URL for {j['retailer']} ({label})", r.why, j["url"])

    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE_FILE)


# ------------------------------------------------------------ calibrate -----

def write_report(out: Path, jobs, sigs, results, models, det):
    badge = {detect.IN_STOCK: "#1a7f37", detect.PREORDER: "#1a7f37", detect.OUT: "#57606a", detect.BLOCKED: "#bf8700",
             detect.WRONG_PAGE: "#cf222e", detect.NOT_FIRST_PARTY: "#8250df", detect.SUSPECT: "#cf222e"}
    e = html.escape
    cards = []
    for j, s, r in zip(jobs, sigs, results):
        (out / f"{j['id']}.json").write_text(json.dumps({**s, "visible_text": (s.get("visible_text") or "")[:4000]}, indent=2))
        btns = "".join(
            f"<li>{e(b['text'])} · {'visible' if b['visible'] else 'hidden'} · {'DISABLED' if b['disabled'] else 'enabled'}"
            f"{' · excluded: ' + e(b['excluded']) if b.get('excluded') else ''}"
            f" · near title: {'no' if b.get('lca_is_root') else 'yes' if b.get('lca_is_root') is False else '?'}"
            f" ({b.get('lca_button_count')} btns in shared box)</li>" for b in (s.get("buttons") or [])[:12]) or "<li>none</li>"
        negs, store = detect.find_negatives(detect.negative_text(s), det, j.get("ignore_negative", []))
        prices = ", ".join(f"${p:,.2f} ({src})" for p, src in detect.price_candidates(s)[:6]) or "none"
        cards.append(f"""
<div class="card"><div class="hd"><b>{e(j['retailer'])}</b> · {e(models[j['model']]['label'])}
<span class="b" style="background:{badge.get(r.status, '#57606a')}">{r.status}</span></div>
<div>{e(r.why)}</div>{''.join(f'<div class="n">{e(n)}</div>' for n in r.notes)}
<details><summary>signals</summary><ul>
<li><b>title</b>: {e(detect.page_title(s))}</li><li><b>HTTP</b>: {s.get('http_status')} · final URL: {e(s.get('final_url') or '')}</li>
<li><b>structured availability</b>: {e(', '.join(s.get('availability') or []) or 'none')}</li>
<li><b>price candidates</b>: {e(prices)}</li>
<li><b>negative text</b>: {e(' / '.join(negs) or 'none')} {('· store-level: ' + e(' / '.join(store))) if store else ''}</li>
<li><b>buy buttons</b>:<ul>{btns}</ul></li></ul></details>
<a href="{e(j['url'])}">open page</a> · <a href="{e(j['id'])}.json">raw signals</a>
<a href="{e(j['id'])}.png"><img src="{e(j['id'])}.png" loading="lazy"></a></div>""")
    (out / "report.html").write_text(f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PS5 watcher calibration</title><style>body{{font:14px -apple-system,system-ui,sans-serif;margin:12px;max-width:900px}}
.card{{border:1px solid #d0d7de;border-radius:8px;padding:10px;margin:10px 0}}.hd{{margin-bottom:4px}}
.b{{color:#fff;border-radius:10px;padding:1px 8px;font-size:12px;margin-left:6px}}.n{{color:#57606a;font-size:12px}}
img{{width:100%;border:1px solid #eee;margin-top:6px}}li{{margin:2px 0}}</style>
<h2>PS5 watcher calibration · {dt.datetime.now():%d %b %Y %H:%M}</h2>
<p>Check each card: does the status match what you see in the screenshot? If not, the raw signals show why.</p>
{''.join(cards)}""")


# ----------------------------------------------------------------- main -----

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["check", "calibrate", "notify-test"])
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--only", help="comma-separated retailer ids")
    ap.add_argument("--model", help="comma-separated models: disc,digital,pro")
    ap.add_argument("--no-alerts", action="store_true", help="print alerts instead of sending them")
    a = ap.parse_args()

    if a.command == "notify-test":
        sent = notify.send("PS5 watcher test", "Test only, nothing is in stock. A real alert looks like this: it @mentions you and links straight to the product page.",
                           "https://www.jbhifi.com.au/products/ps5-playstation-5-pro-console", urgent=True)
        return 0 if sent else 1

    cfg, settings, det, models = load_config(Path(a.config))
    jobs = build_jobs(cfg, set(a.only.split(",")) if a.only else None, set(a.model.split(",")) if a.model else None)
    if not jobs:
        print("No pages match those filters.")
        return 1
    print(f"Checking {len(jobs)} pages across {len({j['retailer_id'] for j in jobs})} retailers...")

    if a.command == "calibrate":
        out = ROOT / "calibration"
        out.mkdir(exist_ok=True)
        sigs, results = asyncio.run(run_pass(settings, det, models, jobs, shots_dir=out, confirm=False))
        print_table(jobs, results, models)
        write_job_summary(jobs, results, models)
        write_report(out, jobs, sigs, results, models, det)
        print(f"\nReport: {out / 'report.html'}")
        return 0

    _, results = asyncio.run(run_pass(settings, det, models, jobs))
    print_table(jobs, results, models)
    write_job_summary(jobs, results, models)
    sender = (lambda t, b, u=None, urgent=False: print(f"  [alert] {t} | {b} | {u}")) if a.no_alerts else notify.send
    handle_alerts(jobs, results, models, settings, send=sender)
    return 0


if __name__ == "__main__":
    sys.exit(main())
