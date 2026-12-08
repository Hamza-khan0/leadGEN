from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints, ValidationInfo, field_validator


def require_nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("Message text cannot be blank")
    return value


Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
MessageText = Annotated[str, StringConstraints(min_length=1, max_length=16000), AfterValidator(require_nonblank)]
ErrorCode = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
MessageKind = Literal["clarification", "confirmation", "lead", "status"]
Direction = Literal["inbound", "outbound"]
Status = Literal["queued", "processing", "completed", "failed", "uncertain"]


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InboundEvent(InputModel):
    chat_id: Identifier
    provider_message_id: Identifier
    origin: Literal["user", "leadgen", "system"]
    text: MessageText


class OutboundMessage(InputModel):
    inbound_id: Identifier
    idempotency_key: Identifier
    kind: MessageKind
    text: MessageText


class InboundResult(InputModel):
    claim_token: Identifier
    outcome: Literal["processed", "retry", "failed"]
    error_code: ErrorCode | None = None


class SendReceipt(InputModel):
    @field_validator("provider_message_id", check_fields=False)
    @classmethod
    def validate_receipt(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None and info.data.get("outcome") != "sent":
            raise ValueError("A provider message ID requires a confirmed send")
        return value


class OutboundResult(SendReceipt):
    claim_token: Identifier
    outcome: Literal["sent", "retry", "failed", "uncertain"]
    provider_message_id: Identifier | None = None
    error_code: ErrorCode | None = None


class Reconciliation(SendReceipt):
    outcome: Literal["sent", "not_sent", "failed"]
    provider_message_id: Identifier | None = None
    error_code: ErrorCode | None = None


class MessageStatus(BaseModel):
    id: str
    direction: Direction
    chat_id: str
    status: Status
    kind: MessageKind | None
    inbound_id: str | None
    provider_message_id: str | None
    attempts: int
    created_at: datetime
    updated_at: datetime
    error_code: str | None


class Submission(BaseModel):
    disposition: Literal["accepted", "duplicate", "ignored"]
    message: MessageStatus | None = None


class Claim(BaseModel):
    message: MessageStatus
    text: str
    claim_token: str
    lease_expires_at: datetime
