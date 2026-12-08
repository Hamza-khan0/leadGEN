import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .api_auth import bearer_dependency
from .api_limits import APIBodyLimit
from .coding.routes import create_coding_router
from .coding.store import CodingStore
from .coding.templates import TemplateRegistry
from .drafting.routes import create_drafting_router
from .drafting.store import DraftingStore
from .json_fit.routes import create_json_fit_router
from .json_fit.store import JsonFitStore
from .leads.routes import create_lead_router
from .leads.store import LeadStore
from .overview import create_overview_router
from .packaging.routes import create_packaging_router
from .packaging.store import PackagingStore
from .planner.routes import create_planner_router
from .planner.store import PlannerStore
from .scheduler.routes import create_scheduler_router
from .scheduler.store import SchedulerStore
from .scraper.routes import create_scraper_router
from .scraper.store import ObservationStore
from .storage import initialize_database
from .summary.routes import create_summary_router
from .summary.store import SummaryStore
from .whatsapp.delivery import OutboundDelivery, WhatsAppWebBridge
from .whatsapp.routes import create_whatsapp_router
from .whatsapp.store import ChatNotAllowed, MessageConflict, MessageNotFound, WhatsAppStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MIGRATION = PROJECT_ROOT / "database" / "migrations" / "001_whatsapp.sql"
JSON_FIT_MIGRATION = PROJECT_ROOT / "database" / "migrations" / "002_json_fit.sql"
JSON_FIT_QUESTIONS_MIGRATION = PROJECT_ROOT / "database" / "migrations" / "003_json_fit_questions.sql"
PLANNER_MIGRATION = PROJECT_ROOT / "database" / "migrations" / "004_planner.sql"
SCHEDULER_MIGRATION = PROJECT_ROOT / "database" / "migrations" / "005_scheduler.sql"
CODING_MIGRATION = PROJECT_ROOT / "database" / "migrations" / "006_coding.sql"


@dataclass(frozen=True)
class WhatsAppSettings:
    api_token: str = field(repr=False)
    allowed_chats: frozenset[str]
    db_path: Path = PROJECT_ROOT / ".runtime" / "leadgen.sqlite3"
    lease_seconds: int = 120
    max_attempts: int = 5
    scheduler_lease_seconds: int = 120
    scheduler_max_attempts: int = 3
    coding_template_directory: Path = PROJECT_ROOT / "backend" / "coding" / "templates"
    coding_lease_seconds: int = 120
    coding_max_attempts: int = 3
    summary_lease_seconds: int = 120
    summary_max_attempts: int = 3
    drafting_lease_seconds: int = 120
    drafting_max_attempts: int = 3
    whatsapp_bridge_url: str | None = None
    whatsapp_bridge_token: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not self.api_token or any(character.isspace() for character in self.api_token):
            raise ValueError("Set LEADGEN_WHATSAPP_TOKEN to a nonempty bearer token")
        if not self.allowed_chats or any(not chat.strip() for chat in self.allowed_chats):
            raise ValueError("Set LEADGEN_WHATSAPP_CHATS to at least one authorized chat ID")

    def make_store(self) -> WhatsAppStore:
        return WhatsAppStore(
            self.db_path,
            self.allowed_chats,
            lease_seconds=self.lease_seconds,
            max_attempts=self.max_attempts,
        )

    def make_scheduler_store(self) -> SchedulerStore:
        return SchedulerStore(
            self.db_path,
            self.allowed_chats,
            lease_seconds=self.scheduler_lease_seconds,
            max_attempts=self.scheduler_max_attempts,
        )

    def make_coding_store(self) -> CodingStore:
        return CodingStore(
            self.db_path,
            self.allowed_chats,
            lease_seconds=self.coding_lease_seconds,
            max_attempts=self.coding_max_attempts,
        )

    def make_summary_store(self) -> SummaryStore:
        return SummaryStore(
            self.db_path, self.allowed_chats,
            lease_seconds=self.summary_lease_seconds, max_attempts=self.summary_max_attempts,
        )

    def make_drafting_store(self) -> DraftingStore:
        return DraftingStore(
            self.db_path, self.allowed_chats,
            lease_seconds=self.drafting_lease_seconds, max_attempts=self.drafting_max_attempts,
        )

    def make_packaging_store(self) -> PackagingStore:
        return PackagingStore(self.make_summary_store(), self.make_drafting_store(), self.make_store())

    def make_whatsapp_delivery(self, store: WhatsAppStore) -> OutboundDelivery:
        transport = None
        if self.whatsapp_bridge_url and self.whatsapp_bridge_token:
            transport = WhatsAppWebBridge(
                self.whatsapp_bridge_url, self.whatsapp_bridge_token, timeout=min(30.0, self.lease_seconds / 2),
            )
        return OutboundDelivery(store, transport)

    @classmethod
    def from_environment(cls, *, include_openai: bool = False) -> "WhatsAppSettings":
        env_file = PROJECT_ROOT / ".env"
        if env_file.is_file():
            for name, value in dotenv_values(env_file, interpolate=False).items():
                if value is not None and (
                    name.startswith("LEADGEN_") or name == "PLAYWRIGHT_BROWSERS_PATH"
                    or (include_openai and name == "OPENAI_API_KEY")
                ):
                    os.environ.setdefault(name, value)
        chats = os.environ.get("LEADGEN_WHATSAPP_CHATS", "")
        return cls(
            api_token=os.environ.get("LEADGEN_WHATSAPP_TOKEN", ""),
            allowed_chats=frozenset(chat.strip() for chat in chats.split(",") if chat.strip()),
            db_path=Path(os.environ.get("LEADGEN_DB_PATH", str(cls.db_path))),
            lease_seconds=int(os.environ.get("LEADGEN_WHATSAPP_LEASE_SECONDS", "120")),
            max_attempts=int(os.environ.get("LEADGEN_WHATSAPP_MAX_ATTEMPTS", "5")),
            scheduler_lease_seconds=int(os.environ.get("LEADGEN_SCHEDULER_LEASE_SECONDS", "120")),
            scheduler_max_attempts=int(os.environ.get("LEADGEN_SCHEDULER_MAX_ATTEMPTS", "3")),
            coding_template_directory=Path(os.environ.get(
                "LEADGEN_CODING_TEMPLATE_DIR", str(cls.coding_template_directory),
            )),
            coding_lease_seconds=int(os.environ.get("LEADGEN_CODING_LEASE_SECONDS", "120")),
            coding_max_attempts=int(os.environ.get("LEADGEN_CODING_MAX_ATTEMPTS", "3")),
            summary_lease_seconds=int(os.environ.get("LEADGEN_SUMMARY_LEASE_SECONDS", "120")),
            summary_max_attempts=int(os.environ.get("LEADGEN_SUMMARY_MAX_ATTEMPTS", "3")),
            drafting_lease_seconds=int(os.environ.get("LEADGEN_DRAFTING_LEASE_SECONDS", "120")),
            drafting_max_attempts=int(os.environ.get("LEADGEN_DRAFTING_MAX_ATTEMPTS", "3")),
            whatsapp_bridge_url=os.environ.get("LEADGEN_WHATSAPP_BRIDGE_URL"),
            whatsapp_bridge_token=os.environ.get("LEADGEN_WHATSAPP_BRIDGE_TOKEN"),
        )


def create_app(settings: WhatsAppSettings | None = None) -> FastAPI:
    settings = settings if settings is not None else WhatsAppSettings.from_environment()
    store = settings.make_store()
    json_fit = JsonFitStore(settings.db_path, settings.allowed_chats)
    planner = PlannerStore(
        settings.db_path, settings.allowed_chats,
        lease_seconds=settings.lease_seconds, max_attempts=settings.max_attempts,
    )

    schedules = settings.make_scheduler_store()
    coding = settings.make_coding_store()
    observations = ObservationStore(settings.db_path, settings.allowed_chats)
    summary = settings.make_summary_store()
    drafting = settings.make_drafting_store()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        initialize_database(settings.db_path)
        yield

    app = FastAPI(title="leadGEN backend", lifespan=lifespan)
    app.add_middleware(APIBodyLimit)
    app.include_router(create_whatsapp_router(store, settings.api_token, settings.make_whatsapp_delivery(store)))
    authorize = bearer_dependency(settings.api_token, dashboard_chats=settings.allowed_chats)
    app.include_router(create_json_fit_router(json_fit, authorize))
    app.include_router(create_planner_router(planner, authorize))
    app.include_router(create_scheduler_router(schedules, authorize))
    app.include_router(create_scraper_router(observations, authorize))
    app.include_router(create_summary_router(summary, authorize))
    app.include_router(create_drafting_router(drafting, authorize))
    packaging = PackagingStore(summary, drafting, store)
    app.include_router(create_packaging_router(packaging, authorize))
    app.include_router(create_lead_router(LeadStore(packaging), authorize))
    app.include_router(create_overview_router(planner, schedules, summary, drafting, authorize))
    app.include_router(create_coding_router(
        coding, TemplateRegistry(settings.coding_template_directory), authorize,
    ))

    async def handle_message_error(request: Request, error: Exception) -> JSONResponse:
        codes = {ChatNotAllowed: 403, MessageNotFound: 404, MessageConflict: 409}
        return JSONResponse(status_code=codes[type(error)], content={"detail": str(error)})

    for error_class in (ChatNotAllowed, MessageNotFound, MessageConflict):
        app.add_exception_handler(error_class, handle_message_error)
    return app
