import ast
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import ValidationError

from ..planner.contracts import CampaignPlan
from ..planner.policy import ClarificationNeeded, to_source
from .contracts import Engine, ScraperSource, TemplateManifest, TemplateStatus

ENGINES: tuple[Engine, ...] = ("playwright", "selenium")
CONFIG_SLOT = "LEADGEN_CONFIG = None  # leadGEN:campaign-config"


class PreparationError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Template:
    engine: Engine
    revision: str
    source: str
    manifest: TemplateManifest


@dataclass(frozen=True)
class Candidate:
    template: Template
    sources: list[ScraperSource]


@dataclass(frozen=True)
class RegistrySnapshot:
    templates: list[Template]
    statuses: list[TemplateStatus]
    fingerprint: str

    def candidates(self, plan: CampaignPlan) -> dict[Engine, Candidate]:
        candidates = {}
        for template in self.templates:
            aliases = {name.casefold(): url for name, url in template.manifest.source_aliases.items()}
            allowed = set(template.manifest.allowed_hosts)
            sources = []
            for source in plan.sources:
                url = source.reference if source.kind == "url" else aliases.get(source.reference.casefold())
                if url is None:
                    break
                try:
                    host = source_host(url)
                except PreparationError:
                    break
                if allowed and host not in allowed:
                    break
                sources.append(ScraperSource(reference=source.reference, url=url))
            if sources and len(sources) == len(plan.sources):
                candidates[template.engine] = Candidate(template, sources)
        return candidates


def source_host(url: str) -> str:
    try:
        source = to_source(url, "user", "")
    except ClarificationNeeded:
        raise PreparationError("invalid_source_url") from None
    if source.kind != "url":
        raise PreparationError("invalid_source_url")
    host = urlsplit(source.reference).hostname
    if host is None:
        raise PreparationError("invalid_source_url")
    return host.rstrip(".").casefold()


def config_line(source: str) -> int:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        raise PreparationError("template_syntax") from None
    bindings = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id == "LEADGEN_CONFIG" and isinstance(node.ctx, ast.Store)
    ]
    if len(bindings) != 1:
        raise PreparationError("template_config_slot")
    line = bindings[0].lineno
    if (
        source.splitlines()[line - 1] != CONFIG_SLOT
        or not any(isinstance(node, ast.Assign) and node.lineno == line for node in tree.body)
    ):
        raise PreparationError("template_config_slot")
    functions = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if not {"scrape", "leadgen_smoke"} <= functions:
        raise PreparationError("template_entry_points")
    return line - 1


class TemplateRegistry:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def scan(self) -> RegistrySnapshot:
        templates = []
        statuses = []
        for engine in ENGINES:
            try:
                template = self._load(engine)
            except FileNotFoundError:
                statuses.append(TemplateStatus(engine=engine, status="missing", error_code="template_files_missing"))
            except PreparationError as error:
                statuses.append(TemplateStatus(engine=engine, status="invalid", error_code=error.code))
            else:
                templates.append(template)
                statuses.append(TemplateStatus(
                    engine=engine, status="available", revision=template.revision, profiles=template.manifest.profiles,
                ))

        fingerprint = sha256("|".join(status.model_dump_json() for status in statuses).encode()).hexdigest()
        return RegistrySnapshot(templates, statuses, fingerprint)

    def _load(self, engine: Engine) -> Template:
        directory = self.root / engine
        try:
            raw_source = self._read(directory / "template.py", 262144)
            raw_manifest = self._read(directory / "template.json", 65536)
            source = raw_source.decode("utf-8-sig")
            manifest = TemplateManifest.model_validate_json(raw_manifest.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValidationError, OSError) as error:
            if isinstance(error, FileNotFoundError):
                raise
            raise PreparationError("invalid_template_files") from None

        config_line(source)
        aliases = manifest.source_aliases
        if len({name.casefold() for name in aliases}) != len(aliases):
            raise PreparationError("ambiguous_source_alias")
        for url in aliases.values():
            source_host(url)
        if any(host != host.strip().rstrip(".").casefold() or any(char in host for char in " /:*") for host in manifest.allowed_hosts):
            raise PreparationError("invalid_template_hosts")

        revision = sha256(raw_source + b"\x00" + raw_manifest).hexdigest()
        return Template(engine, revision, source, manifest)

    def _read(self, path: Path, limit: int) -> bytes:
        resolved = path.resolve()
        if not resolved.is_relative_to(self.root):
            raise PreparationError("template_path")
        with resolved.open("rb") as stream:
            content = stream.read(limit + 1)
        if len(content) > limit:
            raise PreparationError("template_file_size")
        return content
