from unittest.mock import Mock

from backend.coding.agent import CodingAgent
from backend.coding.contracts import Adaptation
from backend.coding.service import CodingService
from backend.coding.templates import TemplateRegistry

FIXTURE_SCRIPT = """LEADGEN_CONFIG = None  # leadGEN:campaign-config

def scrape(config):
    return []

def leadgen_smoke(config):
    return [{
        "name": "Offline fixture",
        "source_url": config["sources"][0]["url"],
        "observed_at": "2026-11-30T09:00:00Z",
    }]
"""


def publish_fixture(settings, planner, campaign_id, *, script=FIXTURE_SCRIPT):
    directory = settings.coding_template_directory / "playwright"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "template.py").write_text(script, encoding="utf-8")
    (directory / "template.json").write_text("{}", encoding="utf-8")
    advisor = Mock()
    advisor.propose.return_value = Adaptation(
        engine="playwright", profile="default", search_terms=[], extraction_fields=[],
    )
    store = settings.make_coding_store()
    service = CodingService(
        planner, store, TemplateRegistry(settings.coding_template_directory), CodingAgent(advisor),
    )
    if not service.process_next():
        raise AssertionError("No coding handoff was claimed")
    job = store.job(campaign_id)
    if job.status != "ready" or not job.artifact_reference:
        raise AssertionError(f"Fixture was not published: {job}")
    return job.artifact_reference
