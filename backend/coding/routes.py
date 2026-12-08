from collections.abc import Callable

from fastapi import APIRouter, Depends

from .contracts import CodingJob, ScraperArtifact, TemplateStatus
from .store import CodingStore
from .templates import TemplateRegistry


def create_coding_router(
    store: CodingStore, registry: TemplateRegistry, authorize: Callable[..., None],
) -> APIRouter:
    router = APIRouter(prefix="/api/coding", tags=["Coding"], dependencies=[Depends(authorize)])

    @router.get("/templates")
    def template_status() -> list[TemplateStatus]:
        return registry.scan().statuses

    @router.get("/campaigns/{campaign_id}")
    def campaign_status(campaign_id: str) -> CodingJob:
        return store.job(campaign_id)

    @router.post("/campaigns/{campaign_id}/retry")
    def retry_campaign(campaign_id: str) -> CodingJob:
        return store.retry(campaign_id)

    @router.get("/artifacts/{reference}")
    def get_artifact(reference: str) -> ScraperArtifact:
        return store.artifact(reference)

    return router
