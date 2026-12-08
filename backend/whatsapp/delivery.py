import http.client
import json
from typing import Literal, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from .contracts import Claim, ErrorCode, Identifier, MessageStatus, OutboundResult, Reconciliation
from .store import MessageConflict, WhatsAppStore

MAX_BRIDGE_RESPONSE = 65536


class DeliveryUnavailable(Exception):
    pass


class _BridgeConnectionError(Exception):
    pass


class _BridgeResponseError(Exception):
    pass


class BridgeOutcome(BaseModel):
    outcome: Literal["sent", "retry", "failed", "uncertain"]
    provider_message_id: Identifier | None = None
    error_code: ErrorCode | None = None


class Transport(Protocol):
    def ready(self) -> bool: ...
    def send(self, claim: Claim) -> BridgeOutcome: ...
    def receipt(self, message: MessageStatus) -> str | None: ...


class WhatsAppWebBridge:
    def __init__(self, url: str, token: str, *, timeout: float) -> None:
        endpoint = urlsplit(url)
        if (
            endpoint.scheme != "http" or endpoint.hostname != "127.0.0.1"
            or endpoint.path not in {"", "/"} or endpoint.query or endpoint.fragment
            or endpoint.username is not None or endpoint.password is not None or endpoint.port is None
        ):
            raise ValueError("The WhatsApp bridge URL must be http://127.0.0.1:<port>")
        if not token or any(not 33 <= ord(character) <= 126 for character in token):
            raise ValueError("The WhatsApp bridge requires an ASCII bearer token without whitespace")
        self.port = endpoint.port
        self.token = token
        self.timeout = timeout

    def _request(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        try:
            try:
                connection.connect()
            except OSError:
                raise _BridgeConnectionError from None
            try:
                connection.request(method, path, body=body, headers=headers)
                response = connection.getresponse()
                data = response.read(MAX_BRIDGE_RESPONSE + 1)
                if len(data) > MAX_BRIDGE_RESPONSE:
                    raise _BridgeResponseError
                result = json.loads(data)
                if not isinstance(result, dict):
                    raise _BridgeResponseError
                return response.status, result
            except (OSError, http.client.HTTPException, ValueError, RecursionError):
                raise _BridgeResponseError from None
        finally:
            connection.close()

    def ready(self) -> bool:
        try:
            status, body = self._request("GET", "/health")
        except (_BridgeConnectionError, _BridgeResponseError):
            return False
        return status == 200 and body.get("ready") is True

    def send(self, claim: Claim) -> BridgeOutcome:
        try:
            _, body = self._request("POST", "/send", {
                "message_id": claim.message.id,
                "attempt_id": claim.claim_token,
                "chat_id": claim.message.chat_id,
                "text": claim.text,
            })
            result = BridgeOutcome.model_validate(body)
            if result.outcome == "sent" and result.provider_message_id:
                return result
            if result.outcome != "sent" and result.provider_message_id is None and result.error_code:
                return result
        except _BridgeConnectionError:
            return BridgeOutcome(outcome="retry", error_code="bridge_connection_failed")
        except (_BridgeResponseError, ValidationError):
            pass
        return BridgeOutcome(outcome="uncertain", error_code="bridge_response_uncertain")

    def receipt(self, message: MessageStatus) -> str | None:
        try:
            status, body = self._request("GET", f"/receipt/{message.id}")
            if status == 200 and body.get("chat_id") == message.chat_id:
                result = BridgeOutcome.model_validate(body)
                if result.outcome == "sent":
                    return result.provider_message_id
        except (_BridgeConnectionError, _BridgeResponseError, ValidationError):
            pass
        return None


class OutboundDelivery:
    def __init__(self, store: WhatsAppStore, transport: Transport | None) -> None:
        self.store = store
        self.transport = transport

    def dispatch(self, message_id: str) -> MessageStatus:
        current = self.store.get("outbound", message_id)
        if current.status in {"completed", "failed"}:
            return current
        if current.status == "uncertain":
            return self._reconcile(current)
        if self.transport is None or not self.transport.ready():
            if current.status == "processing":
                return current
            raise DeliveryUnavailable("The WhatsApp bridge is not configured or connected")

        claim = self.store.claim("outbound", message_id=message_id)
        if claim is not None:
            return self._send(claim, self.transport)
        current = self.store.get("outbound", message_id)
        return self._reconcile(current) if current.status == "uncertain" else current

    def process_next(self) -> bool:
        if self.transport is None:
            return False
        uncertain = self.store.reserve_receipt_check()
        recovered = uncertain is not None and self._reconcile(uncertain).status == "completed"
        if not self.transport.ready():
            return recovered
        claim = self.store.claim("outbound")
        if claim is None:
            return recovered
        self._send(claim, self.transport)
        return True

    def _send(self, claim: Claim, transport: Transport) -> MessageStatus:
        outcome = transport.send(claim)
        try:
            return self.store.report_outbound(claim.message.id, OutboundResult(
                claim_token=claim.claim_token, **outcome.model_dump(),
            ))
        except MessageConflict:
            return self.store.get("outbound", claim.message.id)

    def _reconcile(self, message: MessageStatus) -> MessageStatus:
        receipt = self.transport.receipt(message) if self.transport is not None else None
        if receipt is None:
            return message
        try:
            return self.store.reconcile(message.id, Reconciliation(outcome="sent", provider_message_id=receipt))
        except MessageConflict:
            return self.store.get("outbound", message.id)
