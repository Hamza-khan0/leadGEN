from backend.scraper.browsers import scrape_with_browser
from backend.scraper.parse import fixture_observations

LEADGEN_CONFIG = None  # leadGEN:campaign-config


def scrape(config):
    return scrape_with_browser(config, "playwright")


def leadgen_smoke(config):
    return fixture_observations(config)
