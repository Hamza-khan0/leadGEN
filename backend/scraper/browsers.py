import os
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urldefrag

from bs4 import BeautifulSoup

from .network import BOT, NetworkPolicy, SourceError, address, browser_proxy, check_status
from .parse import has_explicit_empty, navigation_selectors, next_url, parse_items_from_soup

MAX_PAGES = 10
BROWSER_ARGS = [
    "--proxy-bypass-list=<-loopback>", "--disable-quic", "--disable-background-networking",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
]


def _scroll(height, step):
    last = height()
    for _ in range(3):
        step()
        time.sleep(0.25)
        current = height()
        if current == last:
            break
        last = current


@contextmanager
def _playwright_session(proxy, policy):
    from playwright.sync_api import Error, TimeoutError, sync_playwright

    with sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(
                headless=True, args=BROWSER_ARGS, proxy={"server": proxy, "bypass": "<-loopback>"},
                chromium_sandbox=True, channel=os.getenv("LEADGEN_PLAYWRIGHT_CHANNEL") or None,
                ignore_default_args=["--disable-popup-blocking"],
            )
        except Error:
            raise SourceError("browser_start_failed") from None
        try:
            context = browser.new_context(
                user_agent=BOT, viewport={"width": 1920, "height": 1080}, service_workers="block",
                accept_downloads=False,
            )
            try:
                page = context.new_page()
                try:
                    devtools = context.new_cdp_session(page)
                    frame = devtools.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
                    blocked = None

                    def authorize(event):
                        nonlocal blocked
                        request = event["request"]
                        request_id = {"requestId": event["requestId"]}
                        try:
                            policy.authorize_browser_request(request["url"], request["method"])
                        except SourceError as error:
                            if event.get("frameId") == frame and event.get("resourceType") == "Document":
                                blocked = error
                            devtools.send("Fetch.failRequest", {**request_id, "errorReason": "BlockedByClient"})
                        else:
                            devtools.send("Fetch.continueRequest", request_id)

                    devtools.on("Fetch.requestPaused", authorize)
                    devtools.send("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]})
                except Error:
                    raise SourceError("browser_policy_unavailable") from None

                def load(url, ready):
                    nonlocal blocked
                    blocked = None
                    try:
                        response = page.goto(url, wait_until="domcontentloaded", timeout=12000)
                        if response is not None:
                            check_status(response.status, {"Retry-After": response.headers.get("retry-after")})
                        if ready:
                            try:
                                page.locator(ready).first.wait_for(state="attached", timeout=7500)
                            except TimeoutError:
                                pass
                        _scroll(
                            lambda: page.evaluate("() => document.body?.scrollHeight ?? 0"),
                            lambda: page.evaluate("() => window.scrollBy(0, 800)"),
                        )
                        return page.url, page.content()
                    except TimeoutError:
                        raise SourceError("navigation_timeout", retryable=True) from None
                    except Error:
                        if blocked is not None:
                            raise blocked from None
                        raise SourceError("browser_navigation_failed", retryable=True) from None

                yield load
            finally:
                context.close()
        finally:
            browser.close()


@contextmanager
def _selenium_session(proxy, policy):
    from selenium import webdriver
    from selenium.common.exceptions import InvalidSessionIdException, TimeoutException, WebDriverException
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    driver_path = os.getenv("LEADGEN_SELENIUM_DRIVER")
    if not driver_path or not Path(driver_path).is_file():
        raise SourceError("selenium_driver_missing")
    edge = "msedgedriver" in Path(driver_path).stem.casefold()
    if edge:
        from selenium.webdriver.edge.options import Options
        from selenium.webdriver.edge.service import Service

        browser_class = webdriver.Edge
    else:
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service

        browser_class = webdriver.Chrome

    with TemporaryDirectory(prefix="leadgen-profile-", ignore_cleanup_errors=True) as profile:
        options = Options()
        options.page_load_strategy = "eager"
        for argument in [
            "--headless=new", "--disable-gpu", "--window-size=1920,1080", "--no-first-run", "--no-default-browser-check",
            f"--user-agent={BOT}", f"--proxy-server={proxy}", f"--user-data-dir={profile}", *BROWSER_ARGS,
        ]:
            options.add_argument(argument)
        options.add_experimental_option("excludeSwitches", ["disable-popup-blocking"])
        options.add_experimental_option("prefs", {
            "profile.default_content_setting_values.automatic_downloads": 2,
            "profile.default_content_setting_values.popups": 2,
        })
        binary = os.getenv("LEADGEN_SELENIUM_BROWSER")
        if binary:
            options.binary_location = binary
        service = Service(executable_path=driver_path)
        try:
            browser = browser_class(service=service, options=options)
        except WebDriverException:
            raise SourceError("browser_start_failed") from None
        try:
            try:
                devtools, session = browser.start_devtools()
                frame = session.execute(devtools.page.get_frame_tree()).frame.id_
                blocked = None

                def authorize(event):
                    nonlocal blocked
                    request = event.request
                    try:
                        policy.authorize_browser_request(request.url, request.method)
                    except SourceError as error:
                        if event.frame_id == frame and event.resource_type == devtools.network.ResourceType.DOCUMENT:
                            blocked = error
                        command = devtools.fetch.fail_request(event.request_id, devtools.network.ErrorReason.BLOCKED_BY_CLIENT)
                    else:
                        command = devtools.fetch.continue_request(event.request_id)
                    try:
                        session.execute(command)
                    except WebDriverException:
                        # The browser can cancel a paused request while the callback is running.
                        return

                session.add_callback(devtools.fetch.RequestPaused, authorize)
                session.execute(devtools.network.set_bypass_service_worker(True))
                session.execute(devtools.fetch.enable())
            except (AttributeError, ImportError, WebDriverException):
                raise SourceError("browser_policy_unavailable") from None

            browser.set_page_load_timeout(15)
            browser.implicitly_wait(0)

            def load(url, ready):
                nonlocal blocked
                blocked = None
                try:
                    browser.get(url)
                    status = browser.execute_script(
                        "return performance.getEntriesByType('navigation')[0]?.responseStatus || 0"
                    )
                    if status:
                        check_status(status)
                    if ready:
                        try:
                            WebDriverWait(browser, 7.5).until(EC.presence_of_element_located((By.CSS_SELECTOR, ready)))
                        except TimeoutException:
                            pass
                    _scroll(
                        lambda: browser.execute_script("return document.body?.scrollHeight ?? 0"),
                        lambda: browser.execute_script("window.scrollBy(0, 800)"),
                    )
                    return browser.current_url, browser.page_source
                except TimeoutException:
                    raise SourceError("navigation_timeout", retryable=True) from None
                except InvalidSessionIdException:
                    raise SourceError("browser_session_lost", retryable=True) from None
                except WebDriverException:
                    if blocked is not None:
                        raise blocked from None
                    raise SourceError("browser_navigation_failed", retryable=True) from None

            yield load
        finally:
            try:
                browser.quit()
            except WebDriverException:
                pass


def _source_result(policy, load, config, index, remaining):
    source = config["sources"][index]["url"]
    observations = []
    pages = 0
    if remaining <= 0:
        return {
            "source_index": index, "status": "skipped", "pages": 0,
            "error_code": "lead_cap_reached", "retryable": False, "observations": [],
        }
    try:
        seed_host = policy.start_seed(source)
        visited = set()
        url = source
        while url and pages < MAX_PAGES and len(observations) < remaining:
            target = urldefrag(policy.prepare_page(url, seed_host)).url
            if target in visited:
                break
            for attempt in range(2):
                try:
                    current, html = load(target, navigation_selectors(config["profile"]))
                    break
                except SourceError as error:
                    if not error.retryable or attempt:
                        raise
                    target = urldefrag(policy.prepare_page(target, seed_host)).url
            if address(current, policy.hosts)[1] != seed_host:
                raise SourceError("source_redirect_out_of_scope")
            policy.check_robots(current)
            current = urldefrag(current).url
            if current in visited:
                break
            visited.update((target, current))
            if len(html) > 8 * 1024 * 1024:
                raise SourceError("source_response_too_large")
            soup = BeautifulSoup(html, "html.parser")
            found = parse_items_from_soup(soup, current, config, remaining - len(observations))
            pages += 1
            if not found and not has_explicit_empty(soup):
                raise SourceError("unsupported_layout")
            observations.extend(found)
            url = next_url(soup, current)
    except SourceError as error:
        return {
            "source_index": index, "status": "partial" if observations else "failed", "pages": pages,
            "error_code": error.code, "retryable": error.retryable, "observations": observations,
        }
    return {
        "source_index": index, "status": "ok", "pages": pages,
        "error_code": None, "retryable": False, "observations": observations,
    }


def scrape_with_browser(config, engine):
    policy = NetworkPolicy(config["allowed_hosts"])
    session = _playwright_session if engine == "playwright" else _selenium_session
    results = []
    remaining = config["max_leads_per_run"]
    with browser_proxy(policy) as proxy, ExitStack() as contexts:
        browser_load = None

        def load(url, ready):
            nonlocal browser_load
            if browser_load is None:
                browser_load = contexts.enter_context(session(proxy, policy))
            try:
                return browser_load(url, ready)
            except SourceError as error:
                if error.code == "browser_session_lost":
                    browser_load = None
                    contexts.close()
                raise

        for index, _ in enumerate(config["sources"]):
            try:
                result = _source_result(policy, load, config, index, remaining)
            finally:
                policy.seed_host = None
            results.append(result)
            remaining -= len(result["observations"])
    return {"sources": results}
