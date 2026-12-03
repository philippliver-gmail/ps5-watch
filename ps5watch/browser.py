"""Headless Chrome session that loads product pages like a normal visitor and runs extract.js."""
from __future__ import annotations

import asyncio
import random
import sys
from pathlib import Path

from playwright.async_api import async_playwright

EXTRACT_JS = (Path(__file__).parent / "extract.js").read_text()


def js_cfg(det: dict, job: dict) -> dict:
    return {
        "buy_regex": det["buy_regex"],
        "disabled_class_regex": det["disabled_class_regex"],
        "exclude_segments": det["exclude_segments"],
        "buy_button_selector": job.get("buy_button_selector"),
        "title_selector": job.get("title_selector"),
        "price_selector": job.get("price_selector"),
        "seller_selector": job.get("seller_selector"),
        "negatives_selector": job.get("negatives_selector"),
    }


class Session:
    def __init__(self, settings: dict, det: dict):
        self.s = settings
        self.det = det

    async def __aenter__(self) -> "Session":
        s = self.s
        self._pw = await async_playwright().start()
        launch: dict = {"headless": s.get("headless", True), "args": ["--disable-blink-features=AutomationControlled"]}
        if s.get("channel"):
            launch["channel"] = s["channel"]
        if s.get("executable_path"):
            launch["executable_path"] = s["executable_path"]

        ua = s.get("user_agent")
        if not ua:  # headless Chrome announces itself as "HeadlessChrome"; present as normal desktop Chrome instead
            probe = await self._pw.chromium.launch(**launch)
            major = probe.version.split(".")[0]
            await probe.close()
            platform = {"darwin": "Macintosh; Intel Mac OS X 10_15_7", "win32": "Windows NT 10.0; Win64; x64"}.get(
                sys.platform, "X11; Linux x86_64")  # keep the UA consistent with navigator.platform
            ua = (f"Mozilla/5.0 ({platform}) AppleWebKit/537.36 "
                  f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36")
        ctx_opts = {
            "locale": "en-AU", "timezone_id": "Australia/Sydney", "user_agent": ua,
            "viewport": {"width": 1366, "height": 900},
            "extra_http_headers": {"Accept-Language": "en-AU,en;q=0.9"},
        }
        self._browser = None
        if s.get("user_data_dir"):  # persistent profile keeps cookies, which bot-protection vendors like to see
            self.ctx = await self._pw.chromium.launch_persistent_context(str(s["user_data_dir"]), **launch, **ctx_opts)
        else:
            self._browser = await self._pw.chromium.launch(**launch)
            self.ctx = await self._browser.new_context(**ctx_opts)
        await self.ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")

        block = set(s.get("block_resources") or [])
        if block:
            async def _route(route):
                if route.request.resource_type in block:
                    await route.abort()
                else:
                    await route.continue_()
            await self.ctx.route("**/*", _route)

        self._sem = asyncio.Semaphore(int(s.get("concurrency", 3)))
        self._locks: dict[str, asyncio.Lock] = {}
        return self

    async def __aexit__(self, *exc) -> None:
        await self.ctx.close()
        if self._browser:
            await self._browser.close()
        await self._pw.stop()

    async def fetch(self, job: dict, screenshot: Path | None = None) -> dict:
        """Load one product page and return raw signals (never raises)."""
        s = self.s
        lock = self._locks.setdefault(job.get("retailer_id", "?"), asyncio.Lock())
        async with self._sem, lock:  # parallel across retailers, one page at a time per retailer
            page = await self.ctx.new_page()
            try:
                resp = await page.goto(job["url"], wait_until="domcontentloaded",
                                       timeout=int(s.get("nav_timeout_s", 45)) * 1000)
                try:
                    await page.wait_for_load_state("networkidle", timeout=int(s.get("settle_ms", 5000)))
                except Exception:
                    pass  # many retail sites never go fully idle (analytics beacons)
                if job.get("wait_for"):
                    try:
                        await page.wait_for_selector(job["wait_for"], timeout=8000)
                    except Exception:
                        pass
                await page.wait_for_timeout(int(s.get("extra_wait_ms", 1500)))
                sig = await page.evaluate(EXTRACT_JS, js_cfg(self.det, job))
                sig["http_status"] = resp.status if resp else None
                sig["final_url"] = page.url
                if screenshot:
                    await page.screenshot(path=str(screenshot))
            except Exception as e:  # timeouts, DNS, crashes: reported as ERROR, never as a stock state
                sig = {"error": f"{type(e).__name__}: {str(e).splitlines()[0][:200]}", "final_url": job["url"]}
            finally:
                await page.close()
                lo, hi = s.get("polite_delay_s", [1.0, 3.0])
                await asyncio.sleep(random.uniform(lo, hi))
            return sig

    async def fetch_many(self, jobs: list[dict], shots_dir: Path | None = None) -> list[dict]:
        return await asyncio.gather(*[
            self.fetch(j, (shots_dir / f"{j['id']}.png") if shots_dir else None) for j in jobs
        ])
