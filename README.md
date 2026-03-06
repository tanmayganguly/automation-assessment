# Python Developer Assessment — Automation & Crawling

> **Candidate Assessment** · ABM Egypt · Submitted within 72-hour deadline

---

## Repository Structure

```
.
├── task1/
│   └── solve_turnstile.py        # Turnstile CAPTCHA solver (headless & headed, 10 retries)
├── task2/
│   └── intercept_inject.py       # Network interception + token injection
├── task3/
│   └── scrape_dom.py             # DOM scraping: all images, visible images, visible text
├── task4/
│   └── architecture_diagram.html # Interactive system architecture diagram
├── docs/
│   └── architecture_explanation.md
├── requirements.txt
├── .env.example
└── README.md                     ← you are here
```

---

## Setup

### 1. Clone & install dependencies

```bash
git clone <repo-url>
cd automation-assessment
pip install -r requirements.txt
playwright install chromium
```

### 2. Configure API keys

Copy `.env.example` to `.env` and fill in at least one solver key:

```bash
cp .env.example .env
```

```env
# .env
CAPSOLVER_API_KEY=your_capsolver_key_here
TWOCAPTCHA_API_KEY=your_2captcha_key_here   # fallback if CapSolver fails
```

> **Why an API key?**  
> Cloudflare Turnstile is a proof-of-work CAPTCHA that cannot be solved
> client-side without valid Cloudflare interaction. Third-party solver
> services (CapSolver, 2Captcha) operate browser farms that solve the
> challenge and return a valid signed token.

---

## Task 1 — Turnstile CAPTCHA Automation

**File:** `task1/solve_turnstile.py`

### Approach

1. Open `https://cd.captchaaiplus.com/turnstile.html` via Playwright.
2. Extract the Turnstile `sitekey` from the DOM (`[data-sitekey]` attribute or script scan).
3. Submit the sitekey + page URL to **CapSolver** (or 2Captcha as fallback) and poll for a solved token.
4. Inject the returned token into the `cf-turnstile-response` hidden input.
5. Click the Submit button and verify the success message appears.
6. Repeat **10 times**, targeting **≥ 60 % success rate**.

### Run

```bash
# Headed mode (default)
python task1/solve_turnstile.py

# Headless mode
python task1/solve_turnstile.py --headless

# Both modes sequentially
python task1/solve_turnstile.py --both
```

### Output

| File | Description |
|------|-------------|
| `report_headed.json`   | Per-run results, tokens, durations — headed mode   |
| `report_headless.json` | Per-run results, tokens, durations — headless mode |
| `videos/run_NN/`       | Screen recordings of each attempt (Playwright video) |

### Sample Output

```
══════════════════════════════════════════════════════════════
 RESULTS SUMMARY
══════════════════════════════════════════════════════════════
  Run 01: ✅  token=0.abc123…  (8.4s)
  Run 02: ✅  token=0.def456…  (7.9s)
  Run 03: ❌  token=N/A         (timeout)
  ...
  Successes : 7/10
  Rate      : 70.0%
  Threshold : ✅ PASSED
══════════════════════════════════════════════════════════════
```

---

## Task 2 — Network Interception

**File:** `task2/intercept_inject.py`

### Approach

1. Register Playwright route interceptors **before** navigation to block all Cloudflare Turnstile CDN URLs (`challenges.cloudflare.com/**`, `turnstile.min.js`, etc.).
2. Respond to blocked requests with a `200 OK` empty JS body so the page doesn't throw errors.
3. While intercepting, parse request URLs/query-strings to capture:
   - `sitekey`
   - `pageaction`
   - `cdata`
   - `pagedata`
4. Fall back to DOM extraction for `sitekey` if not caught in network.
5. Accept a **pre-solved token** from Task 1 (or auto-solve via API).
6. Inject the token directly into the DOM hidden input (`cf-turnstile-response`).
7. Click Submit → verify "Success! Verified".

> **Key insight:** Since the widget never loads, no fresh challenge is created —
> so we **must not** press Submit on the same page instance that generated the
> token (tokens are single-use). We inject a token obtained from a _separate_
> Task 1 run.

### Run

```bash
# Inject a pre-solved token
python task2/intercept_inject.py --token "0.XXXXXXXX..."

# Auto-solve using configured API key
python task2/intercept_inject.py --auto-solve

# Headless
python task2/intercept_inject.py --auto-solve --headless
```

### Output

| File | Description |
|------|-------------|
| `task2_report.json`  | Captured Turnstile details + success flag |
| `task2_result.png`   | Screenshot of final page state           |
| `videos_task2/`      | Screen recording                         |

---

## Task 3 — DOM Scraping

**File:** `task3/scrape_dom.py`

### Approach

#### All Images (100+)
- Queries `<img>` tags, CSS `background-image` values, and `<source srcset>` attributes.
- Resolves relative URLs to absolute.
- Downloads each image via `httpx` and base64-encodes it.
- Preserves data URIs as-is.

#### Visible Images (9)
- After scrolling to top, uses `getBoundingClientRect()` + computed style checks (`display`, `visibility`, `opacity`) to identify images intersecting the current viewport.
- Captures only those visible without scrolling.

#### Visible Text Instructions
- Walks all text-bearing elements (`p`, `li`, `h1–h6`, `span`, `div`, etc.).
- Applies the same visibility heuristic.
- Extracts direct text node content to avoid duplicating parent-container text.

### Run

```bash
# Use default URL constant
python task3/scrape_dom.py

# Custom URL
python task3/scrape_dom.py --url "https://target-site.com/page"
```

### Output

| File | Description |
|------|-------------|
| `allimages.json`          | All images as base64 data URIs |
| `visible_images_only.json`| Only viewport-visible images   |
| `visible_text.txt`        | Human-visible text instructions |
| `task3_screenshot.png`    | Screenshot at time of scrape   |

---

## Task 4 — System Architecture Diagram

**File:** `task4/architecture_diagram.html`  
**Explanation:** `docs/architecture_explanation.md`

Open the HTML file in any browser for the interactive diagram.

### Architecture Highlights

| Component | Technology | Purpose |
|-----------|-----------|---------|
| API Gateway | FastAPI + nginx | Ingestion, auth, rate-limiting |
| Message Queue | RabbitMQ Cluster (Quorum Queues) | Task distribution, priority lanes |
| Workers | Playwright + Celery | Crawler, scraper, parser — all horizontally scaled |
| Auto-Scaler | KEDA + Kubernetes HPA | Scale worker pods based on queue depth |
| SQL Database | PostgreSQL (Primary + Read Replica) | Jobs, results, metadata |
| Cache | Redis Sentinel | Session state, dedup, rate counters |
| Object Store | MinIO (S3-compat) | Raw HTML, screenshots, blobs |
| Health Monitor | Prometheus + Blackbox Exporter | Liveness & readiness probes |
| Load Monitor | Prometheus + Grafana | CPU/mem/queue depth dashboards |
| Error Logger | Sentry + ELK Stack | Structured logs, stack traces, alerts |
| Tracing | Jaeger + OpenTelemetry | Distributed trace across microservices |
| Alerting | Alertmanager → Slack / PagerDuty | On-call routing |

---

## AI / LLM Prompts Used

As required by the assessment instructions, below are the prompts used during development:

### Architecture Design Prompt
```
Design a distributed web crawler architecture with:
- RabbitMQ message queue with HA (quorum queues, DLX, priority lanes)
- Horizontally-scaling Playwright worker nodes (K8s + KEDA)
- PostgreSQL primary + read replica with Redis cache
- Full observability: health checks, load monitoring, error logging, tracing
- Failover mechanisms for every tier
List every component, the technology choice, and how it connects to adjacent tiers.
```

### Turnstile Injection Strategy Prompt
```
In Playwright Python, what is the correct sequence to:
1. Intercept all Cloudflare Turnstile network requests before they fire
2. Extract sitekey from blocked request URLs or DOM attributes
3. Inject a pre-solved token into cf-turnstile-response hidden input
4. Dispatch synthetic input/change events so the form accepts the value
Provide working code with error handling.
```

---

## Requirements

See `requirements.txt`. Key dependencies:

```
playwright>=1.40
python-dotenv
requests
httpx
```

---

## Notes

- All Playwright browser contexts record video automatically to the `videos/` directory.
- The `.env` file is git-ignored; never commit API keys.
- Task 1 reports are saved as JSON with full per-run token data for auditing.
