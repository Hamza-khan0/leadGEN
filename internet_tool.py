"""Read public web pages with Playwright from the command line or Python."""

import argparse
import json
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup
from playwright.sync_api import Error, Page, TimeoutError, sync_playwright


CRAWLER = "leadGEN"
TIMEOUT_MS = 15_000


class InternetError(Exception):
    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class WebPage:
    url: str
    html: str


def web_origin(url: str) -> str:
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"} or not parts.hostname
        or parts.username is not None or parts.password is not None
    ):
        raise ValueError("Enter an HTTP or HTTPS URL without embedded credentials.")
    return f"{parts.scheme}://{parts.netloc}"


class BrowserInternet:
    def __init__(self, page: Page) -> None:
        self.page = page
        self.rules: dict[str, RobotFileParser] = {}
        self.last_visit: dict[str, float] = {}
        self.static_origins: set[str] = set()

    def check_robots(self, url: str, origin: str) -> RobotFileParser:
        if origin not in self.rules:
            endpoint = origin + "/robots.txt"
            response = self.page.request.get(endpoint, timeout=TIMEOUT_MS, max_redirects=0)
            try:
                rules = RobotFileParser(endpoint)
                if response.status in {404, 410}:
                    rules.parse([])
                elif response.ok and "text/html" not in response.headers.get("content-type", ""):
                    rules.parse(response.text().splitlines())
                else:
                    raise InternetError(
                        f"Could not verify crawler access for {origin} (robots.txt HTTP {response.status}).",
                        status=response.status,
                    )
                self.rules[origin] = rules
                self.last_visit[origin] = time.monotonic()
            finally:
                response.dispose()
        rules = self.rules[origin]
        if not rules.can_fetch(CRAWLER, url):
            raise InternetError(f"robots.txt disallows automated access to {url}.")
        return rules

    def read_static(self, url: str) -> WebPage:
        response = self.page.request.get(url, timeout=TIMEOUT_MS, max_redirects=0)
        try:
            if not response.ok:
                raise InternetError(f"HTTP {response.status} opening {url}.", status=response.status)
            return WebPage(response.url, response.text())
        finally:
            response.dispose()

    def open(self, url: str) -> WebPage:
        origin = web_origin(url)
        try:
            rules = self.check_robots(url, origin)
            rate = rules.request_rate(CRAWLER)
            rate_delay = rate.seconds / rate.requests if rate and rate.requests else 0
            delay = max(1, rules.crawl_delay(CRAWLER) or 0, rate_delay)
            remaining = delay - (time.monotonic() - self.last_visit[origin])
            if remaining > 0:
                time.sleep(remaining)
            self.last_visit[origin] = time.monotonic()

            if origin in self.static_origins:
                return self.read_static(url)
            try:
                response = self.page.goto(url, wait_until="domcontentloaded", timeout=TIMEOUT_MS)
            except Error as exc:
                transport_error = ("ERR_CONNECTION_RESET", "ERR_QUIC_PROTOCOL_ERROR", "ERR_HTTP2_PROTOCOL_ERROR")
                if not isinstance(exc, TimeoutError) and not any(code in str(exc) for code in transport_error):
                    raise
                time.sleep(delay)
                self.last_visit[origin] = time.monotonic()
                page = self.read_static(url)
                self.static_origins.add(origin)
                return page
            if response is None:
                raise InternetError("The browser did not receive an HTTP response.")
            if not response.ok:
                raise InternetError(f"HTTP {response.status} opening {url}.", status=response.status)
            current_url = self.page.url
            if current_url != url:
                self.check_robots(current_url, web_origin(current_url))
            return WebPage(current_url, self.page.content())
        except Error as exc:
            raise InternetError(str(exc).splitlines()[0]) from exc


@contextmanager
def open_internet():
    with sync_playwright() as driver:
        channel = os.environ.get("LEADGEN_PLAYWRIGHT_CHANNEL")
        if not channel and sys.platform == "win32":
            edge = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
            if (edge / "Microsoft/Edge/Application/msedge.exe").is_file():
                channel = "msedge"
        try:
            browser = driver.chromium.launch(channel=channel, headless=True, args=["--disable-quic"])
        except Error as exc:
            raise InternetError(str(exc).splitlines()[0]) from exc
        try:
            context = browser.new_context(accept_downloads=False, service_workers="block")
            try:
                yield BrowserInternet(context.new_page())
            finally:
                context.close()
        finally:
            browser.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Public web page to open")
    parser.add_argument("--format", choices=("json", "html"), default="json")
    parser.add_argument("--output", type=Path, help="Save the result to a file")
    args = parser.parse_args()

    try:
        with open_internet() as internet:
            page = internet.open(args.url)
        if args.format == "html":
            result = page.html
        else:
            soup = BeautifulSoup(page.html, "html.parser")
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
            for element in soup.select("script, style, template"):
                element.decompose()
            links = []
            for anchor in soup.select("a[href]"):
                try:
                    link = urljoin(page.url, anchor["href"])
                    web_origin(link)
                except ValueError:
                    continue
                links.append(link)
            result = json.dumps({
                "url": page.url, "title": title,
                "text": (soup.body or soup).get_text(" ", strip=True),
                "links": list(dict.fromkeys(links)),
            }, indent=2)
        if args.output:
            args.output.write_text(result + "\n", encoding="utf-8")
        else:
            print(result)
    except (InternetError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
