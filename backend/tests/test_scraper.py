import socket
import unittest
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup

from backend.scraper.browsers import scrape_with_browser
from backend.scraper.network import NetworkPolicy, SourceError, public_connection
from backend.scraper.parse import next_url, parse_items_from_soup
from backend.scraper.runtime import ScraperRuntime
from backend.scraper.service import ScraperService
from backend.scraper.store import ObservationStore
from backend.tests import test_scheduler
from backend.tests.coding_fixture import FIXTURE_SCRIPT, publish_fixture


class PublicSourceTests(unittest.TestCase):
    def test_robots_wildcard_and_unapproved_redirect_are_blocked_before_navigation(self):
        policy = NetworkPolicy(["example.com"], minimum_delay=0)
        with patch.object(policy, "fetch", return_value=(
            200, [], b"User-agent: *\nDisallow: /private/*\n",
        )) as fetch:
            with self.assertRaisesRegex(SourceError, "robots_disallowed"):
                policy.prepare_page("https://example.com/private/top", "example.com")
            self.assertEqual(fetch.call_count, 1)
        with patch.object(policy, "fetch", return_value=(
            302, [("Location", "https://other.example/path")], b"",
        )) as fetch:
            with self.assertRaisesRegex(SourceError, "source_out_of_scope"):
                policy.prepare_page("https://example.com/shops", "example.com")
            fetch.assert_called_once()

    def test_browser_requests_require_an_active_seed_read_method_and_robots_permission(self):
        policy = NetworkPolicy(["example.com", "second.example.com"])
        with patch.object(policy, "fetch", return_value=(
            200, [], b"User-agent: *\nDisallow: /account/\n",
        )) as fetch:
            with self.assertRaisesRegex(SourceError, "source_out_of_scope"):
                policy.authorize_browser_request("https://example.com/catalog", "GET")
            policy.start_seed("https://example.com/catalog")
            policy.authorize_browser_request("https://example.com/catalog", "GET")
            with self.assertRaisesRegex(SourceError, "robots_disallowed"):
                policy.authorize_browser_request("https://example.com/account/contact", "GET")
            with self.assertRaisesRegex(SourceError, "source_access_method"):
                policy.authorize_browser_request("https://example.com/catalog", "POST")
            with self.assertRaisesRegex(SourceError, "source_out_of_scope"):
                policy.authorize_browser_request("https://second.example.com/catalog", "GET")
            fetch.assert_called_once_with("https://example.com/robots.txt", "GET", limit=524288)

    def test_private_resolution_is_rejected_before_opening_a_socket(self):
        with patch("backend.scraper.network.socket.getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443)),
        ]), patch("backend.scraper.network.socket.socket") as dial:
            with self.assertRaisesRegex(SourceError, "source_out_of_scope"):
                public_connection("example.com", 443, 1)
            dial.assert_not_called()

    def test_directory_parser_and_pagination(self):
        soup = BeautifulSoup(
            """
            <article class="item-card" data-id="1"><h2>Books &amp; Co</h2>
            <span class="location">Lahore</span><a href="mailto:info@example.com">Email</a></article>
            <a rel="next" href="?page=2">Next</a>
            """,
            "html.parser",
        )
        url = "https://example.com/shops"
        results = parse_items_from_soup(soup, url, {
            "profile": "default", "extraction_fields": ["business_email", "location"],
        }, 1)
        self.assertEqual(results[0]["name"], "Books & Co")
        self.assertEqual(results[0]["business_email"], "info@example.com")
        self.assertEqual(results[0]["source_record_id"], "1")
        self.assertEqual(next_url(soup, url), "https://example.com/shops?page=2")


    def test_selenium_reopens_a_disconnected_browser_and_resumes_pagination(self):
        url = "https://example.com/shops"
        opened = []

        @contextmanager
        def session(_proxy, _policy):
            index = len(opened)
            opened.append(index)

            def load(target, _ready):
                if target == url:
                    return target, '<article class="item-card"><h2>First</h2></article><a rel="next" href="?page=2">Next</a>'
                if index == 0:
                    raise SourceError("browser_session_lost", retryable=True)
                return target, '<article class="item-card"><h2>Second</h2></article>'

            yield load

        config = {
            "sources": [{"url": url}], "allowed_hosts": ["example.com"], "profile": "default",
            "extraction_fields": [], "max_leads_per_run": 5,
        }
        with patch("backend.scraper.browsers._selenium_session", side_effect=session), patch.object(
            NetworkPolicy, "prepare_page", side_effect=lambda target, _host: target,
        ), patch.object(NetworkPolicy, "check_robots"):
            source = scrape_with_browser(config, "selenium")["sources"][0]
        self.assertEqual(source["status"], "ok")
        self.assertEqual([item["name"] for item in source["observations"]], ["First", "Second"])
        self.assertEqual(opened, [0, 1])


class ScraperPipelineTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_scheduler.SchedulerTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.campaign = self.fixture.create_plan()
        self.fixture.service.reconcile()

    def _prepare(self, script=FIXTURE_SCRIPT):
        publish_fixture(self.fixture.settings, self.fixture.planner, self.campaign, script=script)
        self.fixture.set_clock(9)
        self.fixture.service.reconcile()
        row = self.fixture.store.list_runs(0, 25, self.campaign).runs[0]
        self.assertEqual(row.status, "queued")
        return row.id

    def test_scheduled_subprocess_persists_observations_and_result(self):
        script = FIXTURE_SCRIPT.replace("    return []", """
    import os
    assert "OPENAI_API_KEY" not in os.environ
    assert "LEADGEN_WHATSAPP_TOKEN" not in os.environ
    row = leadgen_smoke(config)[0]
    return {"sources": [{
        "source_index": 0, "status": "ok", "pages": 1,
        "observations": [row, row, {**row, "source_url": "https://outside.example/"}],
    }]}
""".rstrip())
        run_id = self._prepare(script)
        settings = self.fixture.settings
        service = ScraperService(
            self.fixture.store, settings.make_coding_store(),
            ObservationStore(settings.db_path, settings.allowed_chats), ScraperRuntime(timeout=15),
        )
        self.assertTrue(service.process_next())
        base = "/api/scraper"
        result = self.fixture.store.run(run_id)
        self.assertEqual(result.status, "partially_succeeded")
        self.assertEqual(result.counts.model_dump(), {"discovered": 3, "added": 1, "matched": 1})
        sources = self.fixture.client.get(f"{base}/runs/{run_id}/sources").json()
        self.assertEqual(sources[0]["error_code"], "invalid_observations")
        page = self.fixture.client.get(f"{base}/observations", params={"run_id": run_id}).json()
        self.assertEqual(page["observations"][0]["observation"]["name"], "Offline fixture")
        self.assertEqual(page["observations"][0]["campaign_id"], self.campaign)
        more = self.fixture.client.get(f"{base}/observations", params={"after": page["next_cursor"]}).json()
        self.assertEqual(more["observations"], [])
        self.assertFalse(service.process_next())

    def test_lost_run_lease_rolls_back_observation_and_source_rows(self):
        run_id = self._prepare()
        settings = self.fixture.settings

        def expire(artifact, _heartbeat):
            self.fixture.set_clock(9, 0, 11)
            return [{
                "source_url": artifact.config.sources[0].url,
                "observed_at": (self.fixture.base + timedelta(hours=9)).isoformat(), "name": "Late result",
            }]

        runtime = Mock()
        runtime.execute.side_effect = expire
        service = ScraperService(
            self.fixture.store, settings.make_coding_store(),
            ObservationStore(settings.db_path, settings.allowed_chats), runtime,
        )
        self.assertTrue(service.process_next())
        self.assertEqual(self.fixture.client.get("/api/scraper/observations").json()["observations"], [])
        self.assertEqual(self.fixture.client.get(f"/api/scraper/runs/{run_id}/sources").json(), [])
        self.fixture.store.sweep()
        self.assertEqual(self.fixture.store.run(run_id).error_code, "run_lease_expired")


if __name__ == "__main__":
    unittest.main()
