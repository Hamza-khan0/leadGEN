import json
from typing import TypeVar

from openai import APIConnectionError, APIStatusError, ContentFilterFinishReasonError, LengthFinishReasonError
from pydantic import BaseModel

StructuredModel = TypeVar("StructuredModel", bound=BaseModel)


class RetryExtraction(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ExtractorConfigurationError(Exception):
    pass


def invoke_structured(chat, instructions: str, payload: dict, schema: type[StructuredModel]) -> StructuredModel:
    try:
        result = chat.invoke([
            ("system", instructions),
            ("human", json.dumps(payload, ensure_ascii=False)),
        ])
    except APIConnectionError:
        raise RetryExtraction("model_connection") from None
    except APIStatusError as error:
        if error.status_code in {408, 409, 429} or error.status_code >= 500:
            raise RetryExtraction("model_unavailable") from None
        raise ExtractorConfigurationError() from None
    except (ContentFilterFinishReasonError, LengthFinishReasonError):
        raise RetryExtraction("incomplete_model_output") from None

    if result["parsed"] is None:
        raise RetryExtraction("invalid_model_output")
    return schema.model_validate(result["parsed"])
