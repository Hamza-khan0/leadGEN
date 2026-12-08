import re
from sqlite3 import Connection

from pydantic import ValidationError

from ..whatsapp.contracts import Claim, InboundResult, OutboundMessage
from ..whatsapp.store import MessageConflict, WhatsAppStore
from .contracts import LeadRequest, ParseDecision
from .extractor import ExtractorConfigurationError, RequestExtractor, RetryExtraction
from .store import INVALID_REFERENCE, MAX_CLARIFICATION_MESSAGES, JsonFitStore

REFERENCE_PREFIX = re.compile(r"\AFIT-([0-9a-f]{32})(?=\s|:|$)\s*:?\s*", re.IGNORECASE)
MAX_CLARIFICATION_CHARS = 48_000


class JsonFitService:
    def __init__(self, inbox: WhatsAppStore, results: JsonFitStore, extractor: RequestExtractor) -> None:
        self.inbox = inbox
        self.results = results
        self.extractor = extractor

    def process_next(self) -> bool:
        claim = self.inbox.claim("inbound")
        if claim is None:
            return False

        try:
            self._process(claim)
        except MessageConflict:
            # An expired claim can be picked up again without a partial handoff.
            pass
        return True

    def _process(self, claim: Claim) -> None:
        inbound_id = claim.message.id
        try:
            decision, reference = self._interpret(claim)
        except (RetryExtraction, ValidationError) as error:
            code = error.code if isinstance(error, RetryExtraction) else "invalid_model_output"
            self.inbox.report_inbound(inbound_id, InboundResult(
                claim_token=claim.claim_token, outcome="retry", error_code=code,
            ))
            return
        except ExtractorConfigurationError:
            self.inbox.report_inbound(inbound_id, InboundResult(
                claim_token=claim.claim_token, outcome="retry", error_code="extractor_configuration",
            ))
            raise

        def save_and_reply(connection: Connection) -> OutboundMessage | None:
            result = self.results.save(connection, claim, decision, reference)
            text = result.user_message
            if text is None:
                return None
            if result.status == "needs_clarification":
                text += f"\n\nStart your reply with FIT-{inbound_id}, then add your answer."
            return OutboundMessage(
                inbound_id=inbound_id,
                idempotency_key=f"json-fit-{inbound_id}",
                kind="clarification",
                text=text,
            )

        self.inbox.complete_inbound(claim, save_and_reply)

    def _interpret(self, claim: Claim) -> tuple[ParseDecision, str | None]:
        text = claim.text
        prefix = REFERENCE_PREFIX.match(text.lstrip())
        reference = prefix.group(1).lower() if prefix else None
        previous_messages: list[str] = []
        question = None
        if prefix is not None and reference is not None:
            text = text.lstrip()[prefix.end():]
            history = self.results.clarification_history(claim.message.chat_id, reference)
            if history is None or not text.strip():
                return ParseDecision(status="invalid_reference", user_message=INVALID_REFERENCE), None
            messages, question = history
            if len(messages) >= MAX_CLARIFICATION_MESSAGES or len(text) + sum(map(len, messages)) > MAX_CLARIFICATION_CHARS:
                return ParseDecision(
                    status="invalid_reference",
                    user_message="This clarification has reached its context limit. Send the complete lead request again.",
                ), None
            previous_messages = [REFERENCE_PREFIX.sub("", message.lstrip(), count=1) for message in messages]

        extraction = self.extractor.extract([*previous_messages, text], question)
        if extraction.request is not None:
            problem = extraction.request.consistency_question()
            if problem:
                return ParseDecision(status="needs_clarification", user_message=problem), reference
            request = LeadRequest.model_validate(extraction.request.model_dump())
            return ParseDecision(status="ready", request=request), reference

        reply = extraction.question or question
        if reply:
            return ParseDecision(status="needs_clarification", user_message=reply.strip()), reference
        return ParseDecision(status="ignored"), reference
