"""Serves the dashboard, once it has been built into the page folder."""

from pathlib import Path

from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

FOLDER = Path(__file__).parent / "page"
RULES = {
    # Only files from here, and it talks to nobody but this API. A second lock, in case text from
    # an event ever gets treated as code: the API key is in the page's memory.
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self';"
    " img-src 'self'; font-src 'self'; connect-src 'self'; base-uri 'none';"
    " form-action 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    # A page from before an update would ask for files that are gone.
    "Cache-Control": "no-cache",
}


class Page(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers.update(RULES)
        return response


class NotStored:
    """Tells browsers and proxies not to keep the API's answers. Some have secrets in them."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def marked(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], (b"cache-control", b"no-store")]
            await send(message)

        api = scope["type"] == "http" and scope["path"].startswith("/v1/")
        await self.app(scope, receive, marked if api else send)
