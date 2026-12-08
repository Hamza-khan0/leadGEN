import json
from hashlib import sha256
from secrets import compare_digest
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

bearer = HTTPBearer(auto_error=False)


def bearer_dependency(api_token: str, *, dashboard_chats: frozenset[str] | None = None):
    expected_scope = None if dashboard_chats is None else sha256(
        json.dumps(sorted(dashboard_chats), separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
    ).hexdigest()

    def authorize(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        if credentials is None or not compare_digest(
            credentials.credentials.encode("utf-8"), api_token.encode("utf-8")
        ):
            raise HTTPException(
                status_code=401,
                detail="A valid WhatsApp module bearer token is required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        dashboard_scope = request.headers.get("x-leadgen-dashboard-scope")
        if dashboard_scope is not None and (
            expected_scope is None or not compare_digest(dashboard_scope.encode(), expected_scope.encode())
        ):
            raise HTTPException(status_code=403, detail="Dashboard chat scope differs from the backend")

    return authorize
