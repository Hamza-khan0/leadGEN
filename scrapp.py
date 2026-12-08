import argparse
import csv
import json
import os
import re
import sys
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup

from internet_tool import BrowserInternet, InternetError, open_internet


OUTPUT_CSV = Path("pk_businesses_no_website.csv")
TARGET_LEADS = 200
CITIES = ("Karachi", "Lahore", "Islamabad", "Rawalpindi", "Faisalabad")
DIRECTORY_HOME = "https://www.businesslist.pk"
DIRECTORY_INDEXES = tuple(
    f"{DIRECTORY_HOME}/location/{city.lower()}" + (f"/{page}" if page > 1 else "")
    for page in range(1, 6) for city in CITIES
)
DIRECTORY_PATH_RE = re.compile(r"/company/([0-9]+)/[a-z0-9-]+/?", re.ASCII)
INSTAGRAM_HOSTS = {"instagram.com", "www.instagram.com"}
GOOGLE_HOSTS = {"www.google.com", "google.com", "www.google.com.pk", "google.com.pk"}
NON_PROFILE_PATHS = {"about", "accounts", "challenge", "developer", "direct", "explore",
                     "legal", "p", "reel", "reels", "stories", "web"}
SOCIAL_DOMAINS = ("instagram.com", "facebook.com", "fb.com", "tiktok.com", "wa.me", "whatsapp.com")
USERNAME_RE = re.compile(r"[a-z0-9_.]{1,30}", re.ASCII | re.IGNORECASE)
PHONE_RE = re.compile(r"(?<![\w+])(?:\+92|0092|0)[ \t-]*3[0-9]{2}(?:[ \t-]*[0-9]){7}\b")
MOBILE_RE = re.compile(r"923[0-9]{9}")
BIO_LINK_RE = re.compile(
    r"""(?<![\w./@-])(?:(?:https?://|www\.)[^\s<>"']+|"""
    r"""(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:com|pk|net|org|shop|store|site|co|me)\b"""
    r"""(?:/[^\s<>"']*)?)""",
    re.IGNORECASE,
)
BUSINESS_BIO_RE = re.compile(
    r"\b(?:dm|message|whatsapp|call)\s+(?:us\s+)?(?:to|for)\s+orders?\b"
    r"|\b(?:orders?|bookings?)\s+(?:via|on|through|open)\b",
    re.IGNORECASE,
)
FIELDNAMES = [
    "username", "full_name", "is_business_account", "category", "followers",
    "phone_numbers", "whatsapp_links", "bio", "profile_url",
]


class SourceError(Exception):
    """A search or profile could not be verified."""


class ProfileAccessBlocked(SourceError):
    """A source stopped serving public profile pages."""


def profile_url(link: str) -> str | None:
    try:
        url = urlsplit(link.strip())
        if url.path == "/url" and (url.hostname in GOOGLE_HOSTS or not url.netloc):
            params = parse_qs(url.query)
            url = urlsplit((params.get("q") or params.get("url") or [""])[0])
        if url.scheme != "https" or url.username or url.password or url.port not in (None, 443):
            return None
    except ValueError:
        return None
    if url.hostname in {"businesslist.pk", "www.businesslist.pk"} and DIRECTORY_PATH_RE.fullmatch(url.path):
        return DIRECTORY_HOME + url.path.rstrip("/")
    if url.hostname not in INSTAGRAM_HOSTS:
        return None
    username = url.path.strip("/").casefold()
    if USERNAME_RE.fullmatch(username) and username not in NON_PROFILE_PATHS:
        return f"https://www.instagram.com/{username}/"
    return None


def profile_key(url: str) -> str:
    path = urlsplit(url).path
    if directory := DIRECTORY_PATH_RE.fullmatch(path):
        return "businesslist:" + directory[1]
    return "instagram:" + path.strip("/").casefold()


def load_links(path: Path) -> list[str]:
    contents = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() in {".html", ".htm"}:
        links = [anchor["href"] for anchor in BeautifulSoup(contents, "html.parser").select("a[href]")]
    else:
        links = contents.splitlines()
    urls = list(dict.fromkeys(url for link in links if (url := profile_url(link))))
    if not urls:
        raise ValueError(f"{path} contains no Instagram or BusinessList.pk profile links.")
    return urls


def directory_page(internet: BrowserInternet, url: str) -> BeautifulSoup:
    try:
        page = internet.open(url)
    except InternetError as exc:
        if exc.status in {401, 429}:
            raise ProfileAccessBlocked(str(exc)) from exc
        raise SourceError(str(exc)) from exc
    if urlsplit(page.url).hostname != urlsplit(url).hostname:
        raise SourceError("BusinessList.pk redirected to a different host.")
    return BeautifulSoup(page.html, "html.parser")


def directory_index(internet: BrowserInternet, url: str) -> list[str]:
    soup = directory_page(internet, url)
    links = (
        profile_url(urljoin(DIRECTORY_HOME, anchor["href"]))
        for anchor in soup.select('a[href*="/company/"]')
    )
    candidates = list(dict.fromkeys(link for link in links if link and link.startswith(DIRECTORY_HOME + "/")))
    if not candidates:
        raise SourceError("BusinessList.pk did not expose any company profile links.")
    return candidates


def profile_data(value: object, username: str):
    if isinstance(value, dict):
        user = value.get("xig_user_by_username")
        if isinstance(user, dict) and str(user.get("username", "")).casefold() == username:
            yield user
        for child in value.values():
            yield from profile_data(child, username)
    elif isinstance(value, list):
        for child in value:
            yield from profile_data(child, username)


def parse_profile(html: str, username: str) -> dict:
    profile = {}
    soup = BeautifulSoup(html, "html.parser")
    for script in soup.find_all("script", type="application/json"):
        try:
            payload = json.loads(script.string or "")
        except ValueError:
            continue
        for data in profile_data(payload, username):
            profile.update({key: value for key, value in data.items() if value is not None or key not in profile})
    if not profile:
        raise SourceError("No public profile data was available.")
    return profile


def public_profile(internet: BrowserInternet, username: str) -> dict:
    url = f"https://www.instagram.com/{username}/"
    try:
        page = internet.open(url)
    except InternetError as exc:
        if exc.status in {302, 401, 403, 429}:
            raise ProfileAccessBlocked(str(exc)) from exc
        raise SourceError(str(exc)) from exc
    destination = urlsplit(page.url)
    if destination.path.startswith(("/accounts/login", "/challenge")):
        raise ProfileAccessBlocked("Instagram redirected the profile to a login or challenge page.")
    if profile_url(page.url) != url:
        raise SourceError("The public profile redirected to a different page.")
    return parse_profile(page.html, username)


def contact_url(link: str):
    try:
        text = link.strip().rstrip(".,;!)]}")
        url = urlsplit(text if text.lower().startswith(("http://", "https://", "//")) else "//" + text)
        if url.hostname == "l.instagram.com":
            target = parse_qs(url.query).get("u", [""])[0]
            return urlsplit(target) if target else url
        return url
    except ValueError:
        return None


def is_website(link: str) -> bool:
    url = contact_url(link)
    host = (url.hostname or "").rstrip(".") if url else ""
    return not any(host == domain or host.endswith("." + domain) for domain in SOCIAL_DOMAINS)


def listed_links(profile: dict) -> list[str]:
    links = []
    external = profile.get("external_url")
    if isinstance(external, str) and external.strip():
        links.append(external)
    bio_links = profile.get("bio_links")
    if isinstance(bio_links, list):
        for item in bio_links:
            if not isinstance(item, dict):
                raise SourceError("A profile link was unavailable.")
            link = item.get("url") or item.get("lynx_url")
            if not isinstance(link, str) or not link.strip():
                raise SourceError("A profile link was unavailable.")
            links.append(link)
    elif "bio_links" in profile or "external_url" not in profile or (
        external is not None and not isinstance(external, str)
    ):
        raise SourceError("The public profile did not expose its website links.")
    return links


def extract_contacts(bio: str, links: list[str]) -> tuple[list[str], list[str]]:
    phone_numbers = {
        "+92" + re.sub(r"\D", "", match)[-10:] for match in PHONE_RE.findall(bio)
    }
    whatsapp_links = set()
    for link in links:
        url = contact_url(link)
        if url is None:
            continue
        host = (url.hostname or "").rstrip(".")
        if host in {"wa.me", "www.wa.me"}:
            number = url.path.strip("/")
        elif (
            host in {"api.whatsapp.com", "web.whatsapp.com", "whatsapp.com", "www.whatsapp.com"}
            and url.path.rstrip("/") == "/send"
        ):
            number = parse_qs(url.query).get("phone", [""])[0].strip()
        else:
            continue
        number = number.removeprefix("+")
        if MOBILE_RE.fullmatch(number):
            whatsapp_links.add(f"https://wa.me/{number}")
    return sorted(phone_numbers), sorted(whatsapp_links)


def csv_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.splitlines()).strip()
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text


def lead_from_profile(username: str, profile: dict) -> dict | None:
    if profile.get("is_private") is True:
        return None
    bio = profile.get("biography")
    if not isinstance(bio, str):
        raise SourceError("The public profile did not expose its biography.")
    links = [*listed_links(profile), *BIO_LINK_RE.findall(bio)]
    if any(is_website(link) for link in links):
        return None
    phones, whatsapp = extract_contacts(bio, links)
    if not phones and not whatsapp:
        return None
    business = profile.get("is_business_account", profile.get("is_business"))
    category = profile.get("business_category_name") or profile.get("category")
    if business is not True and not category and not BUSINESS_BIO_RE.search(bio):
        return None
    followers = profile.get("follower_count")
    return {
        "username": username,
        "full_name": csv_text(profile.get("full_name")),
        "is_business_account": business if isinstance(business, bool) else "",
        "category": csv_text(category),
        "followers": followers if type(followers) is int else "",
        "phone_numbers": ", ".join(phones),
        "whatsapp_links": ", ".join(whatsapp),
        "bio": csv_text(bio),
        "profile_url": f"https://www.instagram.com/{username}/",
    }


def lead_from_directory(url: str, soup: BeautifulSoup) -> dict | None:
    details = soup.select_one("#company_item")
    if details is None:
        raise SourceError("BusinessList.pk did not expose the listing details.")
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            business = json.loads(script.string or "")
        except ValueError:
            continue
        if isinstance(business, dict) and business.get("@type") == "LocalBusiness":
            break
    else:
        raise SourceError("BusinessList.pk did not expose the business metadata.")

    address = business.get("address")
    name = business.get("name")
    if not isinstance(address, dict) or address.get("addressCountry") != "PK":
        return None
    if not isinstance(name, str) or not name.strip():
        raise SourceError("BusinessList.pk did not expose the business name.")

    website = business.get("url")
    if website and (not isinstance(website, str) or is_website(unescape(website))):
        return None
    for website_link in details.select(".weblinks a[href]"):
        if is_website(website_link.get_text(" ", strip=True) or website_link["href"]):
            return None
    description_tag = details.select_one(".desc")
    description = description_tag.get_text(" ", strip=True) if description_tag else ""
    links = BIO_LINK_RE.findall(description)
    if any(is_website(link) for link in links):
        return None
    links.extend(a["href"] for a in details.select("a[href]"))
    if isinstance(website, str):
        links.append(unescape(website))
    business_numbers = [a["href"][4:].strip() for a in details.select('a[href^="tel:"]')]
    if isinstance(business.get("telephone"), str):
        business_numbers.extend(number.strip() for number in business["telephone"].split(","))
    phones, whatsapp = extract_contacts(
        ", ".join("+" + number if number.startswith("92") else number for number in business_numbers),
        links,
    )
    if not phones and not whatsapp:
        return None
    categories = soup.select('li[itemprop="itemListElement"] a[href*="/category/"]')
    category = categories[-1].get_text(" ", strip=True) if categories else ""
    return {
        "username": "",
        "full_name": csv_text(unescape(name)),
        "is_business_account": "",
        "category": csv_text(category),
        "followers": "",
        "phone_numbers": ", ".join(phones),
        "whatsapp_links": ", ".join(whatsapp),
        "bio": csv_text(description),
        "profile_url": url,
    }


def saved_profiles(output: Path) -> set[str]:
    if not output.exists() or output.stat().st_size == 0:
        return set()
    with output.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != FIELDNAMES:
            raise ValueError(f"{output} does not have the expected CSV columns.")
        saved = set()
        for row in reader:
            if row.get("profile_url") and (url := profile_url(row["profile_url"])):
                saved.add(profile_key(url))
            elif row.get("username"):
                saved.add("instagram:" + row["username"].strip().casefold())
        return saved


def load_checkpoint(path: Path) -> dict:
    if path.exists():
        with path.open(encoding="utf-8") as stream:
            state = json.load(stream)
        if state.get("version") == 3:
            return state
        if state.get("version") not in (1, 2):
            raise ValueError(f"Unsupported checkpoint version in {path}.")
        # Recheck legacy candidates under the public-data filters. The CSV preserves saved leads.
        discovered = [
            f"https://www.instagram.com/{name.casefold()}/"
            for name in state["discovered_usernames"] if USERNAME_RE.fullmatch(name)
        ]
    else:
        discovered = []
    return {"version": 3, "completed_sources": [], "discovered_urls": discovered, "processed_profiles": []}


def save_checkpoint(path: Path, state: dict, processed: set[str]) -> None:
    state["processed_profiles"] = sorted(processed)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(state, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def run(output: Path, target: int, inputs: list[str], indexes: tuple[str, ...] = ()) -> int:
    saved = saved_profiles(output)
    if len(saved) >= target:
        print(f"Target met: {len(saved)} leads in {output}.")
        return 0

    checkpoint = output.with_suffix(".checkpoint.json")
    state = load_checkpoint(checkpoint)
    processed = set(state["processed_profiles"]) | saved
    seen_this_run = set()
    blocked_hosts = set()
    pending = dict.fromkeys([*inputs, *state["discovered_urls"]])
    state["discovered_urls"] = list(pending)
    output.parent.mkdir(parents=True, exist_ok=True)
    failures = 0
    status = 0
    print(f"Starting with {len(saved)}/{target} saved leads.")
    with open_internet() as internet, output.open("a", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDNAMES)
        if stream.tell() == 0:
            writer.writeheader()

        def save_progress() -> None:
            stream.flush()
            os.fsync(stream.fileno())
            save_checkpoint(checkpoint, state, processed)

        def process(urls) -> None:
            nonlocal failures
            for url in urls:
                if len(saved) >= target:
                    return
                candidate = profile_key(url)
                profile = urlsplit(url)
                host = profile.hostname
                if candidate in processed or candidate in seen_this_run or host in blocked_hosts:
                    continue
                seen_this_run.add(candidate)
                try:
                    if host in INSTAGRAM_HOSTS:
                        username = profile.path.strip("/")
                        lead = lead_from_profile(username, public_profile(internet, username))
                    else:
                        lead = lead_from_directory(url, directory_page(internet, url))
                except ProfileAccessBlocked as exc:
                    blocked_hosts.add(host)
                    failures += 1
                    print(f"Paused {host}: {exc}", file=sys.stderr)
                except SourceError as exc:
                    failures += 1
                    print(f"Could not verify {url}: {exc}", file=sys.stderr)
                else:
                    if lead:
                        writer.writerow(lead)
                        saved.add(candidate)
                        print(f"Saved {len(saved)}/{target}: {url}")
                    processed.add(candidate)
                if len(seen_this_run) % 10 == 0:
                    save_progress()

        def record_discovery(source: str, urls: list[str]) -> None:
            new_urls = [url for url in urls if url not in pending]
            pending.update(dict.fromkeys(new_urls))
            state["discovered_urls"].extend(new_urls)
            state["completed_sources"].append(source)
            save_progress()
            print(f"Found {len(new_urls)} new profile links from {source}")
            process(urls)

        try:
            process(pending)
            for index in indexes:
                if len(saved) >= target or urlsplit(index).hostname in blocked_hosts:
                    break
                if index in state["completed_sources"]:
                    continue
                try:
                    urls = directory_index(internet, index)
                except ProfileAccessBlocked as exc:
                    failures += 1
                    print(f"Paused directory discovery: {exc}", file=sys.stderr)
                    break
                except SourceError as exc:
                    failures += 1
                    print(f"Could not search {index}: {exc}", file=sys.stderr)
                    continue
                record_discovery(index, urls)
        except KeyboardInterrupt:
            print("Interrupted. Saving progress.", file=sys.stderr)
            status = 130
        save_progress()

    print(f"Saved {len(saved)}/{target} leads to {output}.")
    unverified = len({profile_key(url) for url in pending}.difference(processed))
    if unverified:
        print(f"{unverified} discovered profiles are still pending.")
    if not status and failures and len(saved) < target:
        return 1
    return status


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Find Pakistani businesses with a public mobile contact and no website listed on their profile.",
        epilog="Playwright discovers public BusinessList.pk listings. Use --links to supply results from another search.",
    )
    parser.add_argument("--links", type=Path, help="Text file of Instagram or BusinessList.pk links, or saved Google results HTML.")
    parser.add_argument("--target", type=int, default=TARGET_LEADS, help="Total number of leads to aim for.")
    parser.add_argument("--output", type=Path, default=OUTPUT_CSV, help="Output CSV path. The checkpoint is saved beside it.")
    args = parser.parse_args()
    if args.target < 1:
        parser.error("--target must be at least 1.")

    indexes = () if args.links else DIRECTORY_INDEXES
    try:
        urls = load_links(args.links) if args.links else []
        return run(args.output, args.target, urls, indexes)
    except (InternetError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
