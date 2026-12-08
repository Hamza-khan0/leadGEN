from urllib.parse import urlsplit

from ..drafting.contracts import DraftingJob
from ..summary.contracts import SummaryJob

MAX_PACKAGE_CHARS = 6000


def _single_line(value: str, limit: int) -> str:
    line = " ".join("".join(character if character.isprintable() else " " for character in value).split())
    if len(line) <= limit:
        return line
    return line[:limit - 1].rstrip() + "…"


def _public_link(value: str, limit: int = 2048) -> str | None:
    if len(value) > limit or any(character.isspace() or not character.isprintable() for character in value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme in {"https", "http"} and url.hostname and url.username is None and url.password is None:
            return value
    except ValueError:
        pass
    return None


def format_package(summary: SummaryJob, drafting: DraftingJob) -> str:
    lead = summary.lead
    lines = ["Lead", _single_line(lead.name, 240) or "Business lead"]
    for label, value, limit in (
        ("Location", lead.location, 240),
        ("Email", lead.business_email, 254),
        ("Phone", lead.business_phone, 100),
    ):
        if value and (text := _single_line(value, limit)):
            lines.append(f"{label} · {text}")
    if lead.website and (website := _public_link(lead.website, 800)):
        lines.append(f"Website · {website}")

    cited = []
    if summary.summary is not None:
        result = summary.summary
        lines.extend(("", "Summary", result.summary, f"Match · {result.match_status.title()}", result.match_reason))
        cited.extend(result.citations)
    elif summary.status == "failed":
        lines.extend(("", "Summary unavailable"))

    if drafting.draft is not None:
        lines.extend(("", "Draft for review", drafting.draft.message))
        cited.extend(drafting.draft.citations)
    elif drafting.status == "failed":
        lines.extend(("", "Draft unavailable"))

    sources = list(dict.fromkeys(
        url for item in [*cited, *summary.evidence] if (url := _public_link(item.source_url))
    ))
    text = "\n".join(lines)
    if not sources:
        return text
    text += "\n\nSources"
    for index, url in enumerate(sources):
        remaining = len(sources) - index - 1
        suffix = f"\n+ {remaining} more" if remaining else ""
        if len(text) + len(url) + len(suffix) + 3 > MAX_PACKAGE_CHARS:
            text += f"\n+ {remaining + 1} more"
            break
        text += f"\n- {url}"
    return text
