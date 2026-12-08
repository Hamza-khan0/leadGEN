from fastapi import APIRouter, Depends, HTTPException, Response
from ..api_auth import bearer_dependency

from .contracts import (
    Claim,
    InboundEvent,
    InboundResult,
    MessageStatus,
    OutboundMessage,
    OutboundResult,
    Reconciliation,
    Submission,
)
from .delivery import DeliveryUnavailable, OutboundDelivery
from .store import WhatsAppStore

def create_whatsapp_router(
    store: WhatsAppStore, api_token: str, delivery: OutboundDelivery | None = None,
) -> APIRouter:
    delivery = delivery if delivery is not None else OutboundDelivery(store, None)
    authorize = bearer_dependency(api_token)
    router = APIRouter(
        prefix="/api/whatsapp", tags=["WhatsApp"], dependencies=[Depends(authorize)]
    )

    @router.post("/inbound", status_code=202, responses={200: {"model": Submission}})
    def receive_message(event: InboundEvent, response: Response) -> Submission:
        result = store.receive(event)
        if result.disposition != "accepted":
            response.status_code = 200
        return result

    @router.get("/inbound/{message_id}")
    def get_inbound(message_id: str) -> MessageStatus:
        return store.get("inbound", message_id)

    @router.post("/inbound/claim", response_model=Claim, responses={204: {"description": "Inbox empty"}})
    def claim_inbound() -> Claim | Response:
        return store.claim("inbound") or Response(status_code=204)

    @router.post("/inbound/{message_id}/result")
    def report_inbound(message_id: str, result: InboundResult) -> MessageStatus:
        return store.report_inbound(message_id, result)

    @router.post("/outbound", status_code=202, responses={200: {"model": Submission}})
    def queue_message(message: OutboundMessage, response: Response) -> Submission:
        result = store.enqueue(message)
        if result.disposition != "accepted":
            response.status_code = 200
        return result

    @router.get("/outbound/{message_id}")
    def get_outbound(message_id: str) -> MessageStatus:
        return store.get("outbound", message_id)

    @router.post("/outbound/claim", response_model=Claim, responses={204: {"description": "Outbox empty"}})
    def claim_outbound() -> Claim | Response:
        return store.claim("outbound") or Response(status_code=204)

    @router.post("/outbound/{message_id}/result")
    def report_outbound(message_id: str, result: OutboundResult) -> MessageStatus:
        return store.report_outbound(message_id, result)

    @router.post("/outbound/{message_id}/reconcile")
    def reconcile_outbound(message_id: str, result: Reconciliation) -> MessageStatus:
        return store.reconcile(message_id, result)

    @router.post("/output/{message_id}")
    def deliver_output(message_id: str) -> MessageStatus:
        try:
            return delivery.dispatch(message_id)
        except DeliveryUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from None

    return router
