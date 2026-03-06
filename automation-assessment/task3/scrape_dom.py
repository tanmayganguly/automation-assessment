"""
Task 3: DOM Scraping Assessment
================================
Opens a target URL and:
  1. Scrapes ALL images (100+) as base64 → allimages.json
  2. Scrapes only the 9 VISIBLE images (human-visible viewport)  → visible_images_only.json
  3. Scrapes only the VISIBLE text instructions → visible_text.txt

What "visible" means:
  - Element is in the DOM and rendered
  - Not hidden via display:none, visibility:hidden, opacity:0
  - Has non-zero bounding box (offsetWidth/Height > 0)
  - (For viewport-visible: additionally intersects the current viewport)

Usage:
    python scrape_dom.py --url "https://example.com"
    python scrape_dom.py  # uses TARGET_URL constant

Requirements:
    pip install playwright
    playwright install chromium
"""

import asyncio
import base64
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urljoin, urlparse
import httpx
from playwright.async_api import async_playwright, Page, ElementHandle

# ─── CONFIG ──────────────────────────────────────────────────────────────────
# Replace with the actual URL from the assessment ("Click Here" link)
TARGET_URL = os.getenv(
    "SCRAPE_URL",
    "https://cd.captchaaiplus.com/"   # placeholder – override via --url or env
)

OUTPUT_ALL_IMAGES     = "allimages.json"
OUTPUT_VISIBLE_IMAGES = "visible_images_only.json"
OUTPUT_VISIBLE_TEXT   = "visible_text.txt"


# ─── Utility: fetch image as base64 ──────────────────────────────────────────
async def url_to_base64(url: str, client: httpx.AsyncClient) -> str | None:
    """Download an image URL and return base64-encoded data URI."""
    try:
        r = await client.get(url, follow_redirects=True, timeout=15)
        if r.status_code == 200:
            ct = r.headers.get("content-type", "image/jpeg")
            b64 = base64.b64encode(r.content).decode()
            return f"data:{ct};base64,{b64}"
    except Exception as exc:
        print(f"  [WARN] Could not fetch {url[:60]}: {exc}")
    return None


# ─── Utility: page-evaluate a JS visibility check ────────────────────────────
VISIBILITY_JS = """
(el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none')      return false;
    if (style.visibility !== 'visible') return false;
    if (parseFloat(style.opacity) === 0) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return false;
    return true;
}
"""

VIEWPORT_VISIBLE_JS = """
(el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none')       return false;
    if (style.visibility !== 'visible') return false;
    if (parseFloat(style.opacity) === 0) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return false;
    const vw = window.innerWidth  || document.documentElement.clientWidth;
    const vh = window.innerHeight || document.documentElement.clientHeight;
    return rect.top < vh && rect.bottom > 0 && rect.left < vw && rect.right > 0;
}
"""


# ─── Scrape all images ────────────────────────────────────────────────────────
async def scrape_all_images(page: Page, base_url: str, client: httpx.AsyncClient) -> list[dict]:
    """
    Find every <img> and CSS background-image on the page, convert to base64.
    """
    print("[Task 3.1] Scraping ALL images …")

    # 1. <img> tags
    img_srcs: list[str] = await page.evaluate("""() => {
        const imgs = Array.from(document.querySelectorAll('img'));
        return imgs.map(img => img.currentSrc || img.src || img.getAttribute('src') || '').filter(Boolean);
    }""")

    # 2. CSS background-image URLs
    bg_srcs: list[str] = await page.evaluate("""() => {
        const urls = [];
        const all = Array.from(document.querySelectorAll('*'));
        for (const el of all) {
            const bg = window.getComputedStyle(el).backgroundImage;
            const match = bg && bg.match(/url\(["']?([^"')]+)["']?\)/);
            if (match) urls.push(match[1]);
        }
        return urls;
    }""")

    # 3. <picture> / <source> srcset
    srcset_srcs: list[str] = await page.evaluate("""() => {
        const srcs = [];
        document.querySelectorAll('source[srcset], img[srcset]').forEach(el => {
            const set = el.getAttribute('srcset') || '';
            set.split(',').forEach(entry => {
                const url = entry.trim().split(/\s+/)[0];
                if (url) srcs.push(url);
            });
        });
        return srcs;
    }""")

    all_srcs = list(dict.fromkeys(img_srcs + bg_srcs + srcset_srcs))  # unique
    print(f"  Found {len(all_srcs)} unique image references.")

    results = []
    for i, src in enumerate(all_srcs, 1):
        abs_url = urljoin(base_url, src)
        print(f"  [{i:03d}/{len(all_srcs)}] {abs_url[:70]} …", end=" ", flush=True)

        # For data URIs already in base64, keep as-is
        if src.startswith("data:"):
            b64 = src
            print("(data URI)")
        else:
            b64 = await url_to_base64(abs_url, client)
            print("✓" if b64 else "✗")

        results.append({
            "index": i,
            "original_src": src,
            "absolute_url": abs_url,
            "base64": b64,
        })

    return results


# ─── Scrape visible images (human sees in viewport) ───────────────────────────
async def scrape_visible_images(page: Page, base_url: str, client: httpx.AsyncClient) -> list[dict]:
    """
    Return only the images a human can actually see in the current viewport.
    The assessment says 9 images — we capture the first 9 viewport-visible images.
    """
    print("[Task 3.2] Scraping VISIBLE images (viewport) …")

    visible_srcs: list[str] = await page.evaluate("""() => {
        const vw = window.innerWidth  || document.documentElement.clientWidth;
        const vh = window.innerHeight || document.documentElement.clientHeight;

        function isViewportVisible(el) {
            const s = window.getComputedStyle(el);
            if (s.display === 'none' || s.visibility !== 'visible') return false;
            if (parseFloat(s.opacity) === 0) return false;
            const r = el.getBoundingClientRect();
            if (r.width === 0 || r.height === 0) return false;
            return r.top < vh && r.bottom > 0 && r.left < vw && r.right > 0;
        }

        const imgs = Array.from(document.querySelectorAll('img'));
        return imgs
            .filter(isViewportVisible)
            .map(img => img.currentSrc || img.src || '');
    }""")

    print(f"  Found {len(visible_srcs)} viewport-visible images.")
    results = []
    for i, src in enumerate(visible_srcs, 1):
        abs_url = urljoin(base_url, src)
        b64 = src if src.startswith("data:") else await url_to_base64(abs_url, client)
        results.append({
            "index": i,
            "original_src": src,
            "absolute_url": abs_url,
            "base64": b64,
        })
    return results


# ─── Scrape visible text ──────────────────────────────────────────────────────
async def scrape_visible_text(page: Page) -> list[str]:
    """
    Extract text nodes that are visible to a human (rendered, not hidden).
    Filters out whitespace-only and deduplicates.
    """
    print("[Task 3.3] Scraping VISIBLE text instructions …")

    texts: list[str] = await page.evaluate("""() => {
        const results = [];

        function isVisible(el) {
            const s = window.getComputedStyle(el);
            if (s.display === 'none' || s.visibility !== 'visible') return false;
            if (parseFloat(s.opacity) === 0) return false;
            const r = el.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        }

        // Walk all text-bearing elements
        const candidates = document.querySelectorAll(
            'p, li, h1, h2, h3, h4, h5, h6, span, div, td, th, label, a, button'
        );

        const seen = new Set();
        for (const el of candidates) {
            if (!isVisible(el)) continue;
            // Only leaf-ish elements (avoid duplicating parent container text)
            const directText = Array.from(el.childNodes)
                .filter(n => n.nodeType === Node.TEXT_NODE)
                .map(n => n.textContent.trim())
                .filter(Boolean)
                .join(' ');
            if (directText && !seen.has(directText)) {
                seen.add(directText);
                results.push(directText);
            }
        }
        return results;
    }""")

    print(f"  Found {len(texts)} visible text nodes.")
    return texts


# ─── Main ────────────────────────────────────────────────────────────────────
async def main(url: str):
    print(f"\n{'='*60}")
    print(f" Task 3 – DOM Scraping")
    print(f" URL: {url}")
    print(f"{'='*60}\n")

    base_url = f"{urlparse(url).scheme}://{urlparse(url).netloc}"

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = await browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        )
        page = await context.new_page()

        print(f"[Nav] Opening {url} …")
        await page.goto(url, wait_until="networkidle", timeout=60_000)
        await page.wait_for_timeout(2000)   # extra settle time

        # Scroll to trigger lazy-loaded images
        await page.evaluate("""async () => {
            await new Promise(resolve => {
                let total = document.body.scrollHeight;
                let current = 0;
                const step = 300;
                const timer = setInterval(() => {
                    window.scrollBy(0, step);
                    current += step;
                    if (current >= total) { clearInterval(timer); resolve(); }
                }, 120);
            });
        }""")
        await page.evaluate("window.scrollTo(0, 0)")  # back to top for viewport check
        await page.wait_for_timeout(1000)

        async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0"}) as client:
            # ── All images ────────────────────────────────────────────────────
            all_images = await scrape_all_images(page, base_url, client)
            with open(OUTPUT_ALL_IMAGES, "w", encoding="utf-8") as f:
                json.dump(all_images, f, ensure_ascii=False, indent=2)
            print(f"\n  ✅ Saved {len(all_images)} images → {OUTPUT_ALL_IMAGES}")

            # ── Visible images ────────────────────────────────────────────────
            visible_images = await scrape_visible_images(page, base_url, client)
            with open(OUTPUT_VISIBLE_IMAGES, "w", encoding="utf-8") as f:
                json.dump(visible_images, f, ensure_ascii=False, indent=2)
            print(f"  ✅ Saved {len(visible_images)} visible images → {OUTPUT_VISIBLE_IMAGES}")

            # ── Visible text ──────────────────────────────────────────────────
            visible_texts = await scrape_visible_text(page)
            with open(OUTPUT_VISIBLE_TEXT, "w", encoding="utf-8") as f:
                f.write("\n".join(visible_texts))
            print(f"  ✅ Saved {len(visible_texts)} text nodes → {OUTPUT_VISIBLE_TEXT}")

        # Screenshot
        await page.screenshot(path="task3_screenshot.png", full_page=False)
        print("  Screenshot → task3_screenshot.png\n")

        await browser.close()

    print(f"{'='*60}")
    print(" Summary")
    print(f"{'='*60}")
    print(f"  All images        : {len(all_images):>4}  → {OUTPUT_ALL_IMAGES}")
    print(f"  Visible images    : {len(visible_images):>4}  → {OUTPUT_VISIBLE_IMAGES}")
    print(f"  Visible text nodes: {len(visible_texts):>4}  → {OUTPUT_VISIBLE_TEXT}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Task 3 – DOM Scraper")
    parser.add_argument("--url", default=TARGET_URL,
                        help="Target URL to scrape")
    args = parser.parse_args()

    asyncio.run(main(args.url))
