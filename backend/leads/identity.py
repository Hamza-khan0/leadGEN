import re
import unicodedata
from hashlib import sha256
from urllib.parse import urlsplit, urlunsplit

from ..coding.contracts import LeadObservation
from ..lead_agents.contracts import LeadSnapshot

LEGAL_SUFFIXES = {"limited", "ltd", "llc", "inc", "corporation", "corp", "plc", "pvt"}


def words(value: str | None) -> list[str]:
    text = unicodedata.normalize("NFKC", value or "").casefold()
    return re.findall(r"[^\W_]+", text)


def digest(kind: str, *parts: str) -> str:
    return kind + ":" + sha256("\0".join(parts).encode()).hexdigest()


def url_identity(value: str | None, *, keep_query: bool = False) -> str:
    try:
        parsed = urlsplit(value or "")
        if parsed.scheme in {"https", "http"} and parsed.hostname and not parsed.username and not parsed.password:
            host = parsed.hostname.casefold().rstrip(".").removeprefix("www.")
            port = parsed.port
            if port is not None and port != (443 if parsed.scheme == "https" else 80):
                host += f":{port}"
            return urlunsplit(("", host, parsed.path.rstrip("/"), parsed.query if keep_query else "", ""))
    except ValueError:
        pass
    return ""


def match_keys(seed_url: str, row: LeadObservation) -> tuple[set[str], set[str]]:
    name_parts = words(row.name)
    name = " ".join(name_parts)
    location = " ".join(words(row.location))
    exact = set()
    review = set()
    if row.source_record_id:
        exact.add(digest("exact", "source", url_identity(seed_url, keep_query=True) or seed_url, row.source_record_id))

    email = (row.business_email or "").strip().casefold()
    phone = "".join(character for character in row.business_phone or "" if character.isascii() and character.isdigit())
    website = url_identity(row.website, keep_query=True)
    contacts = [
        (kind, value) for kind, value in (("email", email if "@" in email else ""),
                                         ("phone", phone if len(phone) >= 7 else ""),
                                         ("website", website)) if value
    ]
    if name and location:
        exact.add(digest("exact", "business", name, location))
    elif name:
        for kind, value in contacts:
            exact.add(digest("exact", kind, name, value))

    while name_parts and name_parts[-1] in LEGAL_SUFFIXES:
        name_parts.pop()
    if name_parts and location:
        for kind, value in contacts:
            review.add(digest("review", kind, " ".join(name_parts), location, value))
    if not exact:
        exact.add(digest("exact", "listing", url_identity(row.source_url, keep_query=True) or row.source_url, name))
    return exact, review


def snapshot(row: LeadObservation) -> LeadSnapshot:
    return LeadSnapshot.model_validate(row.model_dump(include=set(LeadSnapshot.model_fields)))


def combine(preferred: LeadSnapshot, secondary: LeadSnapshot) -> LeadSnapshot:
    return LeadSnapshot(**{
        field: getattr(preferred, field) or getattr(secondary, field) for field in LeadSnapshot.model_fields
    })
