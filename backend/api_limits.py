from fastapi import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

MAX_API_BODY = 256 * 1024


class APIBodyLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return

        lengths = [value for name, value in scope["headers"] if name.lower() == b"content-length"]
        if lengths:
            if len(lengths) != 1 or not lengths[0].isdigit() or len(lengths[0]) > 20:
                await JSONResponse({"detail": "Invalid content length"}, status_code=400)(scope, receive, send)
                return
            if int(lengths[0]) > MAX_API_BODY:
                await JSONResponse({"detail": "API body is too large"}, status_code=413)(scope, receive, send)
                return

        size = 0

        async def limited_receive():
            nonlocal size
            message = await receive()
            if message["type"] == "http.request":
                size += len(message.get("body", b""))
                if size > MAX_API_BODY:
                    raise HTTPException(status_code=413, detail="API body is too large")
            return message

        await self.app(scope, limited_receive, send)
