"""
Task 1: Automation - Stealth Turnstile CAPTCHA Solver
=====================================================
Uses Playwright with capsolver/2captcha to solve Cloudflare Turnstile.
Retries 10 times and reports success rate (target: >= 60%).

Requirements:
    pip install playwright python-dotenv requests
    playwright install chromium
    
    Set CAPSOLVER_API_KEY or TWOCAPTCHA_API_KEY in .env
"""

import asyncio
import json
import os
import time
import re
import requests
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv
from playwright.async_api import async_playwright, Page

load_dotenv()

# ─── Configuration ───────────────────────────────────────────────────────────
TARGET_URL    = "https://cd.captchaaiplus.com/turnstile.html"
TOTAL_RUNS    = 10
MIN_SUCCESS   = 6          # 60 % threshold
CAPSOLVER_KEY = os.getenv("CAPSOLVER_API_KEY", "")
TWOCAPTCHA_KEY= os.getenv("TWOCAPTCHA_API_KEY", "")
VIDEO_DIR     = Path("videos")
VIDEO_DIR.mkdir(exist_ok=True)

# ─── Helper: detect sitekey from page ────────────────────────────────────────
async def get_sitekey(page: Page) -> str:
    """Extract Turnstile sitekey from the page."""
    await page.wait_for_load_state("domcontentloaded")

    # Method 1 – data-sitekey attribute on cf-turnstile widget
    sitekey = await page.evaluate("""() => {
        const el = document.querySelector('[data-sitekey]');
        return el ? el.getAttribute('data-sitekey') : null;
    }""")
    if sitekey:
        return sitekey

    # Method 2 – scan scripts for sitekey pattern
    html = await page.content()
    match = re.search(r'sitekey["\s:=\']+([0-9A-Za-z_-]{20,})', html)
    if match:
        return match.group(1)

    raise RuntimeError("Could not locate Turnstile sitekey on page.")


# ─── Solver: CapSolver ───────────────────────────────────────────────────────
def capsolver_solve(sitekey: str, page_url: str) -> str | None:
    """Submit task to CapSolver and poll for result."""
    if not CAPSOLVER_KEY:
        return None
    print("  [CapSolver] Submitting task …")
    payload = {
        "clientKey": CAPSOLVER_KEY,
        "task": {
            "type": "AntiTurnstileTaskProxyLess",
            "websiteURL": page_url,
            "websiteKey": sitekey,
        },
    }
    r = requests.post("https://api.capsolver.com/createTask", json=payload, timeout=30)
    task_id = r.json().get("taskId")
    if not task_id:
        print(f"  [CapSolver] Error: {r.json()}")
        return None

    for _ in range(60):
        time.sleep(3)
        res = requests.post(
            "https://api.capsolver.com/getTaskResult",
            json={"clientKey": CAPSOLVER_KEY, "taskId": task_id},
            timeout=30,
        ).json()
        if res.get("status") == "ready":
            token = res["solution"]["token"]
            print(f"  [CapSolver] Token: {token[:40]}…")
            return token
        if res.get("status") == "failed":
            print(f"  [CapSolver] Task failed: {res}")
            return None
    return None


# ─── Solver: 2Captcha ────────────────────────────────────────────────────────
def twocaptcha_solve(sitekey: str, page_url: str) -> str | None:
    """Submit task to 2Captcha and poll for result."""
    if not TWOCAPTCHA_KEY:
        return None
    print("  [2Captcha] Submitting task …")
    r = requests.post(
        "https://2captcha.com/in.php",
        data={
            "key": TWOCAPTCHA_KEY,
            "method": "turnstile",
            "sitekey": sitekey,
            "pageurl": page_url,
            "json": 1,
        },
        timeout=30,
    ).json()
    if r.get("status") != 1:
        print(f"  [2Captcha] Submit error: {r}")
        return None
    cap_id = r["request"]

    for _ in range(60):
        time.sleep(3)
        res = requests.get(
            f"https://2captcha.com/res.php?key={TWOCAPTCHA_KEY}&action=get&id={cap_id}&json=1",
            timeout=30,
        ).json()
        if res.get("status") == 1:
            token = res["request"]
            print(f"  [2Captcha] Token: {token[:40]}…")
            return token
        if res.get("request") == "ERROR_CAPTCHA_UNSOLVABLE":
            print("  [2Captcha] Unsolvable.")
            return None
    return None


# ─── Solver: dispatcher ──────────────────────────────────────────────────────
def solve_captcha(sitekey: str, page_url: str) -> str | None:
    token = capsolver_solve(sitekey, page_url) if CAPSOLVER_KEY else None
    if not token:
        token = twocaptcha_solve(sitekey, page_url) if TWOCAPTCHA_KEY else None
    return token


# ─── Inject token + submit ───────────────────────────────────────────────────
async def inject_and_submit(page: Page, token: str) -> bool:
    """
    Inject the solved token into the page and click Submit,
    then verify the success message.
    """
    injected = await page.evaluate("""(token) => {
        // Cloudflare Turnstile exposes window.turnstile; fall back to hidden-input method
        const inp = document.querySelector('[name="cf-turnstile-response"]')
                 || document.querySelector('input[name*="turnstile"]')
                 || document.querySelector('input[name*="token"]');
        if (inp) {
            inp.value = token;
            const nativeInputValueSetter = Object.getOwnPropertyDescriptor(
                window.HTMLInputElement.prototype, 'value').set;
            nativeInputValueSetter.call(inp, token);
            inp.dispatchEvent(new Event('input', { bubbles: true }));
            inp.dispatchEvent(new Event('change', { bubbles: true }));
            return 'input_injected';
        }
        // Also try the callback if turnstile is loaded
        if (window.turnstile && typeof window.turnstile.implicitly_called_callbacks === 'function') {
            return 'callback_called';
        }
        return 'no_target';
    }""", token)
    print(f"  [Inject] method={injected}")

    # Click submit
    submit = page.locator("button[type=submit], input[type=submit], #submit-btn, button:has-text('Submit')")
    await submit.first.click()

    # Wait up to 10 s for success indicator
    try:
        await page.wait_for_selector(
            "text=Success, text=success, text=Verified, text=verified, #success-message",
            timeout=10_000,
        )
        return True
    except Exception:
        # Fallback: check page text
        body = (await page.inner_text("body")).lower()
        return "success" in body or "verified" in body


# ─── Single run ──────────────────────────────────────────────────────────────
async def single_run(run_id: int, headless: bool, browser_ctx) -> dict:
    result = {
        "run": run_id,
        "headless": headless,
        "success": False,
        "token": None,
        "error": None,
        "duration_s": 0,
    }
    t0 = time.time()
    context = page = None
    try:
        context = await browser_ctx.new_context(
            record_video_dir=str(VIDEO_DIR / f"run_{run_id:02d}"),
            record_video_size={"width": 1280, "height": 720},
        )
        page = await context.new_page()
        await page.goto(TARGET_URL, wait_until="networkidle", timeout=30_000)

        sitekey = await get_sitekey(page)
        print(f"  [Run {run_id}] sitekey={sitekey}")

        token = solve_captcha(sitekey, TARGET_URL)
        if not token:
            raise RuntimeError("No solver API key configured or solver failed.")

        result["token"] = token
        success = await inject_and_submit(page, token)
        result["success"] = success
        print(f"  [Run {run_id}] {'✅ SUCCESS' if success else '❌ FAIL'}")

    except Exception as exc:
        result["error"] = str(exc)
        print(f"  [Run {run_id}] ❌ Exception: {exc}")
    finally:
        result["duration_s"] = round(time.time() - t0, 2)
        if page:
            await page.close()
        if context:
            await context.close()

    return result


# ─── Main ────────────────────────────────────────────────────────────────────
async def main(headless: bool = False):
    print(f"\n{'='*60}")
    print(f" Turnstile Solver — {'HEADLESS' if headless else 'HEADED'} mode")
    print(f" Target: {TARGET_URL}")
    print(f" Runs: {TOTAL_RUNS}  |  Min success: {MIN_SUCCESS}/{TOTAL_RUNS}")
    print(f"{'='*60}\n")

    results = []

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=headless,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        for i in range(1, TOTAL_RUNS + 1):
            print(f"\n── Run {i}/{TOTAL_RUNS} ──────────────────────────────")
            res = await single_run(i, headless, browser)
            results.append(res)
            # Brief pause between runs
            await asyncio.sleep(2)

        await browser.close()

    # ── Summary ──────────────────────────────────────────────────────────────
    successes = sum(1 for r in results if r["success"])
    rate = successes / TOTAL_RUNS * 100
    passed = rate >= (MIN_SUCCESS / TOTAL_RUNS * 100)

    print(f"\n{'='*60}")
    print(f" RESULTS SUMMARY")
    print(f"{'='*60}")
    for r in results:
        icon = "✅" if r["success"] else "❌"
        token_short = (r["token"] or "N/A")[:30] + "…" if r["token"] else "N/A"
        print(f"  Run {r['run']:02d}: {icon}  token={token_short}  ({r['duration_s']}s)")
    print(f"\n  Successes : {successes}/{TOTAL_RUNS}")
    print(f"  Rate      : {rate:.1f}%")
    print(f"  Threshold : {passed and '✅ PASSED' or '❌ BELOW TARGET'}")
    print(f"{'='*60}\n")

    # Save JSON report
    report = {
        "timestamp": datetime.utcnow().isoformat(),
        "headless": headless,
        "total_runs": TOTAL_RUNS,
        "successes": successes,
        "success_rate_pct": rate,
        "threshold_passed": passed,
        "runs": results,
    }
    report_path = f"report_{'headless' if headless else 'headed'}.json"
    with open(report_path, "w") as f:
        json.dump(report, f, indent=2)
    print(f"  Report saved → {report_path}")
    return report


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Turnstile Solver")
    parser.add_argument("--headless", action="store_true", help="Run in headless mode")
    parser.add_argument("--both", action="store_true", help="Run both headed and headless")
    args = parser.parse_args()

    if args.both:
        asyncio.run(main(headless=False))
        asyncio.run(main(headless=True))
    else:
        asyncio.run(main(headless=args.headless))
