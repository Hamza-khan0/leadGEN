# Scraper worker

The scraper consumes due runs from APScheduler. It retrieves the coding agent's saved script for the exact campaign and plan version, verifies its checksum, and runs it in a temporary working directory. It renews the scheduler lease during execution. Validated observations, source outcomes, and the final run result commit in one SQLite transaction. If a claim expires before the commit, the writes roll back.

## Playwright and Selenium templates

The registered templates are adapted from the two scripts supplied for leadGEN. They retain browser-specific readiness waits, bounded scrolling and navigation retries, BeautifulSoup extraction, and bounded pagination. The Playwright template uses a fresh browser context. The Selenium template uses an isolated Chromium driver session. Both use the same extraction profiles and observation schema.

| Profile | Ready and extraction behavior |
| --- | --- |
| `default` | Business listing cards such as `.item-card`, `.business-card`, and `.result-item`, including visible contact links and matching address fields. |
| `structured_data` | Schema.org JSON-LD business entities. Use this for sites that publish recognized business records. |

An explicit empty-results element is a successful zero-result page. A page with neither matching records nor an empty-results marker is reported as `unsupported_layout`. The parser follows links such as `rel=next` and `?page=2` when the site exposes the destination, up to ten pages per source and the campaign lead cap. For a site with a different DOM or button-only navigation, add a compatible profile based on the site's permitted public interface. The generic profiles read the planned listing URLs. A source-specific search can be supplied as a planned URL with its search query, or implemented by a registered template that uses the campaign search terms.

Use exact source URLs in the request or register approved named source aliases in each engine's `template.json`. The two default manifests are in `backend/coding/templates`.

## Source boundaries

The worker assigns each approved seed an exact hostname. A local browser proxy allows only the approved hosts and rejects local, private, and nonpublic DNS answers before connecting. The local proxy keeps traffic on the active source hostname and rejects redirects to other hosts. Browser request guards check HTTP methods and `robots.txt` before letting the controlled page transmit its requests. The preflight also checks redirect destinations and paces top-level visits using the site's crawl-delay and request-rate rules. The worker uses operator-registered templates. Runs use a temporary working directory and a restricted environment. Registered Python code runs with the worker account's filesystem permissions.

Use sources that permit the intended collection. Authentication gates, blocked pages, and rate limits are recorded as source outcomes. Timeouts and temporary transport errors can use the scheduler's bounded retry policy. A run with some usable data or successful sources reports partial success when another source fails. The worker never claims expired queued runs and stops its child process if the lease is lost.

## Template output

The built-in templates return a dictionary with a sources list. The list contains one item for each zero-based source_index in the injected config. Each item carries status (ok, partial, failed, or skipped), pages, error_code, retryable, and observations. Use a null error code for ok and an error code for every other status. The worker also accepts a flat list of observations from earlier templates.

## Output and downstream connection

| Route | Response |
| --- | --- |
| `GET /api/scraper/observations?after=0&limit=25` | Authorized source observations in ingestion order and their next cursor. Optionally filter by `run_id`. |
| `GET /api/scraper/runs/{run_id}/sources` | One outcome per planned seed, with page counts and a failure reason when applicable. |
| `GET /api/scheduler/runs/{run_id}` | Run status, attempts, and discovered, added, and matched counts. |

Use the shared internal bearer token. Each saved observation includes its run, campaign, seed URL, observed URL, timestamp, and any extracted public business fields. The scraper suppresses repeated observations within a run. The cursor feed provides the durable input for the separate cross-run deduplication step, including the planned 50-entry pass.

## Setup

Use Python 3.11.5 or newer and install `backend/requirements.txt`. Run the scheduler and coding workers against the same database. For Playwright, use the bundled Chromium or a supported local browser channel. Run these commands from the project root in PowerShell.

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path (Get-Location) '.runtime/browsers'
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m backend.scraper.worker
```

Set `LEADGEN_PLAYWRIGHT_CHANNEL` to a supported installed channel such as `msedge` to use a local browser. For Selenium, set `LEADGEN_SELENIUM_DRIVER` to a matching local ChromeDriver or Edge WebDriver executable in both the coding and scraper worker environments. Set `LEADGEN_SELENIUM_BROWSER` if the browser binary needs an explicit path. The coding worker enables Selenium when its driver is available and uses Playwright as the default provisioned engine.

The worker starts with the shared SQLite migrations. `LEADGEN_SCRAPER_TIMEOUT_SECONDS` defaults to `180`. Pass `--once` to process one due run. The scraper worker uses the backend database settings and requires no OpenAI key.

- Browser setup and waits. [Playwright browsers](https://playwright.dev/python/docs/browsers) · [Selenium WebDriver options](https://www.selenium.dev/documentation/webdriver/drivers/options/)
- Crawling rules. [Protego robots.txt parser](https://github.com/scrapy/protego)

The packaging worker consumes these committed observations for canonical lead deduplication and forwarding. [Packaging worker](../packaging/README.md#run-locally)
