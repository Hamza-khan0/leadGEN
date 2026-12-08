import json
from datetime import datetime, timezone
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

CARDS = "article.item-card, div.product-card, li.result-item, .business-card, [data-business-name]"
EMPTY = "[data-empty-results], .no-results, .empty-results"
SCHEMA = "script[type='application/ld+json']"
NEXT = "a[rel~=next][href], a.next-page[href], .pagination .next a[href], button[data-next-url]"
BUSINESS_TYPES = {
    "LocalBusiness", "Organization", "Store", "Restaurant", "CafeOrCoffeeShop",
    "BookStore", "Hotel", "Dentist", "ProfessionalService", "MedicalBusiness", "AutoRepair",
}
FIXTURE = """
<main><article class="item-card" data-id="fixture"><h2>Fixture Bookshop</h2>
  <p class="location">Market Road</p><p class="description">Independent bookseller.</p>
  <a class="website" href="https://example.org/">Website</a>
  <a href="mailto:contact@example.org">Email</a>
</article></main>
"""


def clean(value) -> str | None:
    if not isinstance(value, str):
        return None
    return " ".join(value.split())[:2048] or None


def element_text(element, selector: str) -> str | None:
    match = element.select_one(selector)
    return clean(match.get_text(" ", strip=True)) if match else None


def public_link(base: str, value) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        url = urljoin(base, value.strip())
        parts = urlsplit(url)
        if parts.scheme in {"http", "https"} and parts.hostname and parts.username is None and parts.password is None:
            return url if len(url) <= 2048 else None
    except ValueError:
        pass
    return None


def _entities(value):
    if isinstance(value, list):
        for item in value:
            yield from _entities(item)
    elif isinstance(value, dict):
        kind = value.get("@type", [])
        types = [kind] if isinstance(kind, str) else kind
        if isinstance(types, list) and any(isinstance(item, str) and item.rsplit("/", 1)[-1] in BUSINESS_TYPES for item in types):
            yield value
        for key in ("@graph", "itemListElement", "item", "mainEntity"):
            yield from _entities(value.get(key))


def _card_observations(soup, url):
    for card in soup.select(CARDS):
        name = clean(card.get("data-business-name")) or element_text(card, "h2, h3, .business-name, .title, a.item-title")
        if not name:
            continue
        detail = card.select_one("h2 a[href], h3 a[href], a.item-title[href]")
        website = card.select_one("a.website[href], a[itemprop=url][href], a[data-website][href]")
        email = card.select_one("a[href^='mailto:']")
        phone = card.select_one("a[href^='tel:']")
        evidence = element_text(card, ".summary, .description, [itemprop=description]")
        yield {
            "name": name,
            "source_record_id": clean(card.get("data-id")) or public_link(url, detail.get("href") if detail else None),
            "location": element_text(card, ".location, .address, [itemprop=address]"),
            "website": public_link(url, website.get("href") if website else None),
            "business_email": clean(unquote(email["href"][7:].split("?", 1)[0])) if email else None,
            "business_phone": clean(unquote(phone["href"][4:])) if phone else None,
            "evidence": [evidence] if evidence else [],
        }


def _schema_observations(soup, url):
    for tag in soup.select(SCHEMA):
        payload = tag.string or tag.get_text()
        if len(payload) > 262144:
            continue
        try:
            objects = json.loads(payload)
            for entity in _entities(objects):
                name = clean(entity.get("name"))
                if not name:
                    continue
                address = entity.get("address")
                if isinstance(address, dict):
                    address = ", ".join(
                        value for key in ("streetAddress", "addressLocality", "addressRegion", "postalCode")
                        if (value := clean(address.get(key)))
                    )
                description = clean(entity.get("description"))
                yield {
                    "name": name, "source_record_id": clean(entity.get("@id")),
                    "location": clean(address), "website": public_link(url, entity.get("url")),
                    "business_email": clean(entity.get("email")), "business_phone": clean(entity.get("telephone")),
                    "evidence": [description] if description else [],
                }
        except (ValueError, RecursionError):
            continue


def parse_items_from_soup(soup, url, config, cap):
    observed_at = datetime.now(timezone.utc).isoformat()
    selected = set(config["extraction_fields"])
    observations = []
    candidates = _card_observations(soup, url)
    if config["profile"] == "structured_data":
        candidates = _schema_observations(soup, url)
    for row in candidates:
        reserved = {"name", "source_record_id"}
        observation = {key: value for key, value in row.items() if key in selected | reserved and value is not None}
        observations.append({"source_url": url, "observed_at": observed_at, **observation})
        if len(observations) >= cap:
            break
    return observations


def navigation_selectors(profile: str) -> str:
    if profile == "structured_data":
        return f"{SCHEMA}, {EMPTY}"
    return f"{CARDS}, {EMPTY}"


def has_explicit_empty(soup) -> bool:
    return soup.select_one(EMPTY) is not None


def next_url(soup, current_url: str) -> str | None:
    match = soup.select_one(NEXT)
    if match is None or str(match.get("aria-disabled", "")).lower() == "true":
        return None
    return public_link(current_url, match.get("href") or match.get("data-next-url"))


def fixture_observations(config):
    html = FIXTURE
    if config["profile"] == "structured_data":
        html = '<script type="application/ld+json">{"@type":"BookStore","name":"Fixture Bookshop"}</script>'
    return parse_items_from_soup(BeautifulSoup(html, "html.parser"), config["sources"][0]["url"], config, 1)
