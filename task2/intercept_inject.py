"""
Task 2: Network Interception — Block Turnstile, Capture Details, Inject Token
==============================================================================
1. Opens the target page
2. Intercepts / blocks all Cloudflare Turnstile network requests (CDN JS + API)
3. Captures: sitekey, pageaction, cdata, pagedata from intercepted requests
4. Injects a valid pre-solved token (obtained from Task 1) directly into the DOM
5. Clicks Submit and verifies the "Success! Verified" message

Usage:
    # Step A – get a token from Task 1 first, then:
    python intercept_inject.py --token <YOUR_TOKEN>
    
    # Or let the script solve it automatically (needs API key in .env):
    python intercept_inject.py --auto-solve

Requirements:
    pip install playwright python-dotenv requests
    playwright install chromium
"""

import asyncio
import json
import os
import re
import sys
import time
import requests
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote
from dotenv import load_dotenv
from playwright.async_api import async_playwright, Request, Route, Page

load_dotenv()

TARGET_URL     = "https://cd.captchaaiplus.com/turnstile.html"
CAPSOLVER_KEY  = os.getenv("CAPSOLVER_API_KEY", "")
TWOCAPTCHA_KEY = os.getenv("TWOCAPTCHA_API_KEY", "")
VIDEO_DIR      = Path("videos_task2")
VIDEO_DIR.mkdir(exist_ok=True)

# Cloudflare Turnstile CDN & API patterns to intercept/block
TURNSTILE_PATTERNS = [
    "**/challenges.cloudflare.com/**",
    "**/turnstile/**",
    "**cf-turnstile**",
    "**turnstile.min.js**",
    "**turnstile.js**",
    "**/cdn-cgi/challenge-platform/**",
]

# ─── Captured request details ────────────────────────────────────────────────
captured_details: dict = {
    "sitekey":    None,
    "pageaction": None,
    "cdata":      None,
    "pagedata":   None,
    "blocked_urls": [],
}


# ─── Route handler: block + capture ──────────────────────────────────────────
async def handle_turnstile_route(route: Route, request: Request) -> None:
    url = request.url
    captured_details["blocked_urls"].append(url)

    # Parse query params for metadata
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)

    def grab(key):
        val = qs.get(key, [None])[0]
        if val:
            return unquote(val)
        # Also try POST body if available
        return None

    for field in ("sitekey", "pageaction", "cdata", "pagedata", "k"):
        val = grab(field)
        if val and field == "k":
            captured_details["sitekey"] = val
        elif val:
            captured_details[field] = val

    # Try to extract sitekey from URL path segments (e.g. /turnstile/v0/<sitekey>/...)
    path_parts = parsed.path.split("/")
    for part in path_parts:
        if len(part) > 20 and re.match(r'^[0-9A-Za-z_-]+$', part):
            if not captured_details["sitekey"]:
                captured_details["sitekey"] = part

    print(f"  [BLOCK] {url[:80]}…")
    print(f"         captured so far → sitekey={captured_details['sitekey']} "
          f"action={captured_details['pageaction']} "
          f"cdata={captured_details['cdata']}")

    # Block the request — return empty 200 so the page doesn't error out
    await route.fulfill(
        status=200,
        content_type="application/javascript",
        body="/* Turnstile blocked by interceptor */",
    )


# ─── Grab sitekey from DOM as fallback ───────────────────────────────────────
async def extract_sitekey_from_dom(page: Page) -> str | None:
    sitekey = await page.evaluate("""() => {
        const el = document.querySelector('[data-sitekey]');
        return el ? el.getAttribute('data-sitekey') : null;
    }""")
    if not sitekey:
        html = await page.content()
        m = re.search(r'sitekey["\s:=\']+([0-9A-Za-z_-]{20,})', html)
        if m:
            sitekey = m.group(1)
    return sitekey


# ─── Solver helpers (same as Task 1) ─────────────────────────────────────────
def capsolver_solve(sitekey: str, page_url: str) -> str | None:
    if not CAPSOLVER_KEY:
        return None
    print("  [CapSolver] Submitting …")
    r = requests.post("https://api.capsolver.com/createTask", json={
        "clientKey": CAPSOLVER_KEY,
        "task": {"type": "AntiTurnstileTaskProxyLess",
                 "websiteURL": page_url, "websiteKey": sitekey},
    }, timeout=30).json()
    task_id = r.get("taskId")
    if not task_id:
        return None
    for _ in range(60):
        time.sleep(3)
        res = requests.post("https://api.capsolver.com/getTaskResult", json={
            "clientKey": CAPSOLVER_KEY, "taskId": task_id
        }, timeout=30).json()
        if res.get("status") == "ready":
            return res["solution"]["token"]
        if res.get("status") == "failed":
            return None
    return None


def twocaptcha_solve(sitekey: str, page_url: str) -> str | None:
    if not TWOCAPTCHA_KEY:
        return None
    r = requests.post("https://2captcha.com/in.php", data={
        "key": TWOCAPTCHA_KEY, "method": "turnstile",
        "sitekey": sitekey, "pageurl": page_url, "json": 1,
    }, timeout=30).json()
    if r.get("status") != 1:
        return None
    cap_id = r["request"]
    for _ in range(60):
        time.sleep(3)
        res = requests.get(
            f"https://2captcha.com/res.php?key={TWOCAPTCHA_KEY}&action=get&id={cap_id}&json=1",
            timeout=30,
        ).json()
        if res.get("status") == 1:
            return res["request"]
    return None


def solve_captcha(sitekey: str, page_url: str) -> str | None:
    return capsolver_solve(sitekey, page_url) or twocaptcha_solve(sitekey, page_url)


# ─── Inject token into DOM ────────────────────────────────────────────────────
async def inject_token(page: Page, token: str) -> None:
    """
    Inject a solved token into the hidden cf-turnstile-response input.
    We also call the Turnstile callback in case the widget was partially loaded.
    Since the widget is blocked, we primarily rely on the hidden input.
    """
    await page.evaluate("""(token) => {
        // 1. Set or create the hidden response input
        let inp = document.querySelector('[name="cf-turnstile-response"]')
                || document.querySelector('input[name*="turnstile"]');
        if (!inp) {
            inp = document.createElement('input');
            inp.type = 'hidden';
            inp.name = 'cf-turnstile-response';
            document.body.appendChild(inp);
        }
        const setter = Object.getOwnPropertyDescriptor(
            window.HTMLInputElement.prototype, 'value').set;
        setter.call(inp, token);
        inp.dispatchEvent(new Event('input',  { bubbles: true }));
        inp.dispatchEvent(new Event('change', { bubbles: true }));

        // 2. Attempt Turnstile JS callback (may be undefined since we blocked it)
        try {
            if (window.turnstile && window.turnstile.render) {
                const cb = window['onloadTurnstileCallback'];
                if (cb) cb(token);
            }
        } catch (e) {}

        // 3. Mark the widget container as complete so the form isn't blocked
        const widget = document.querySelector('.cf-turnstile, [data-sitekey]');
        if (widget) {
            widget.setAttribute('data-cf-turnstile-response', token);
        }
    }""", token)
    print(f"  [Inject] Token injected: {token[:50]}…")


# ─── Main ────────────────────────────────────────────────────────────────────
async def main(token_arg: str | None, auto_solve: bool, headless: bool):
    print("\n" + "="*60)
    print(" Task 2 – Network Interception + Token Injection")
    print("="*60 + "\n")

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled",
                  "--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = await browser.new_context(
            record_video_dir=str(VIDEO_DIR),
            record_video_size={"width": 1280, "height": 720},
        )
        page = await context.new_page()

        # ── Set up route interception BEFORE navigation ──────────────────────
        print("[Step 1] Registering Turnstile route interceptors …")
        for pattern in TURNSTILE_PATTERNS:
            await page.route(pattern, handle_turnstile_route)

        # ── Navigate ──────────────────────────────────────────────────────────
        print(f"[Step 2] Navigating to {TARGET_URL} …")
        await page.goto(TARGET_URL, wait_until="networkidle", timeout=30_000)
        await asyncio.sleep(2)   # allow any dynamic JS to fire

        # ── Extract sitekey ───────────────────────────────────────────────────
        if not captured_details["sitekey"]:
            captured_details["sitekey"] = await extract_sitekey_from_dom(page)
        print(f"\n[Step 3] Captured Turnstile Details:")
        print(json.dumps(captured_details, indent=2))

        # ── Resolve token ─────────────────────────────────────────────────────
        token = token_arg
        if not token and auto_solve:
            print("\n[Step 4] Auto-solving via API …")
            sitekey = captured_details["sitekey"]
            if not sitekey:
                print("  ERROR: sitekey not found — cannot auto-solve.")
                await browser.close()
                return
            token = solve_captcha(sitekey, TARGET_URL)
            if not token:
                print("  ERROR: Solver returned no token.")
                await browser.close()
                return
        elif not token:
            print("\n  ERROR: No token provided. Use --token <TOKEN> or --auto-solve")
            await browser.close()
            return

        print(f"\n[Step 5] Token to inject: {token[:60]}…")

        # ── Inject token ───────────────────────────────────────────────────────
        await inject_token(page, token)
        await asyncio.sleep(1)

        # ── Click Submit ───────────────────────────────────────────────────────
        print("[Step 6] Clicking Submit …")
        submit_btn = page.locator(
            "button[type=submit], input[type=submit], #submit-btn, button:has-text('Submit')"
        )
        await submit_btn.first.click()
        await asyncio.sleep(3)

        # ── Verify result ──────────────────────────────────────────────────────
        body = (await page.inner_text("body")).lower()
        success = "success" in body or "verified" in body
        print(f"\n[Result] {'✅ SUCCESS — Verified!' if success else '❌ FAIL — not verified'}")
        print(f"  Page text snippet: {body[:200]}")

        # ── Screenshot ────────────────────────────────────────────────────────
        await page.screenshot(path="task2_result.png", full_page=True)
        print("  Screenshot → task2_result.png")

        # ── Save report ───────────────────────────────────────────────────────
        report = {
            "success": success,
            "captured_details": captured_details,
            "token_used": token,
            "blocked_count": len(captured_details["blocked_urls"]),
        }
        with open("task2_report.json", "w") as f:
            json.dump(report, f, indent=2)
        print("  Report → task2_report.json")

        await page.close()
        await context.close()
        await browser.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Task 2 – Intercept & Inject")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--token", help="Pre-solved Turnstile token from Task 1")
    group.add_argument("--auto-solve", action="store_true",
                       help="Auto-solve using configured API key")
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()

    asyncio.run(main(
        token_arg=args.token,
        auto_solve=args.auto_solve,
        headless=args.headless,
    ))
