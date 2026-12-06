"""Optional access control: bearer token, ``Host`` and ``Origin`` checks

Everything is off by default, so existing setups (a lab network, ICOweb in a
browser on another machine) keep working unchanged. It is switched on by
environment variables, read on every request:

``ICOAPI_TOKEN``
    Every request, WebSocket included, must carry the token: either
    ``Authorization: Bearer <token>`` or, for WebSockets and links that a
    browser opens without headers, the query parameter ``access_token``.
    ``GET /api/v1/health`` and CORS preflights stay open.
``ICOAPI_ALLOWED_HOSTS``
    Comma separated ``Host`` names (``127.0.0.1,localhost``, a name without
    port matches on any port; ``name:port`` matches exactly, ``*`` any). A
    request for another host is refused (protection against DNS rebinding).
``ICOAPI_CHECK_ORIGIN``
    ``1``: a changing request (and a WebSocket handshake) that carries an
    ``Origin`` header is refused unless the origin is one of ``VITE_API_ORIGINS``
    (the CORS list) or the host the request is for. Requests without an
    ``Origin`` (scripts, ``curl``) are not affected.
"""

import os
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import parse_qs

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

HEALTH_PATH = "/api/v1/health"
MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
DEFAULT_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173,"
_TRUE = {"1", "true", "yes", "on"}


def cors_origins() -> list[str]:
    """Origins that may talk to the API (``VITE_API_ORIGINS``)"""

    return os.getenv("VITE_API_ORIGINS", DEFAULT_ORIGINS).split(",")


@dataclass(frozen=True)
class AccessSettings:
    """What the environment asks for"""

    token: str | None
    hosts: tuple[str, ...]
    check_origin: bool

    @property
    def active(self) -> bool:
        """Whether any check is switched on"""

        return bool(self.token or self.hosts or self.check_origin)

    @classmethod
    def from_environment(cls) -> "AccessSettings":
        """Read the settings from the environment"""

        hosts = tuple(
            h.strip().lower()
            for h in os.getenv("ICOAPI_ALLOWED_HOSTS", "").split(",")
            if h.strip()
        )
        return cls(
            token=os.getenv("ICOAPI_TOKEN", "").strip() or None,
            hosts=hosts,
            check_origin=os.getenv("ICOAPI_CHECK_ORIGIN", "").strip().lower()
            in _TRUE,
        )


def _split_host(host: str) -> tuple[str, str]:
    """Name and port of a ``Host`` header (port ``""`` if none)"""

    match = re.fullmatch(
        r"(\[[^\]]*\]|[^:]*)(?::(\d+))?", host.strip().lower()
    )
    if match is None:
        return host.strip().lower(), ""
    return match.group(1), match.group(2) or ""


def host_allowed(host: str, allowed: Iterable[str]) -> bool:
    """Whether a ``Host`` header is one of the allowed names"""

    listed = list(allowed)
    if "*" in listed:
        return True
    name, _port = _split_host(host)
    return host.strip().lower() in listed or name in {
        entry for entry in listed if not _split_host(entry)[1]
    }


def origin_allowed(origin: str, host: str, allowed: Iterable[str]) -> bool:
    """Whether an ``Origin`` is a CORS origin or the host of the request"""

    value = origin.rstrip("/").lower()
    known = {o.strip().rstrip("/").lower() for o in allowed if o.strip()}
    return value in known or value in (f"http://{host}", f"https://{host}")


def _token_given(scope: Scope, headers: Headers) -> str | None:
    header = headers.get("authorization")
    if header is not None:
        scheme, _, given = header.partition(" ")
        return given.strip() if scheme.lower() == "bearer" else ""
    # Links and WebSockets cannot set headers in a browser
    if scope["type"] == "websocket" or scope["method"] == "GET":
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        values = query.get("access_token")
        if values:
            return values[0]
    return None


def _token_refusal(
    scope: Scope, headers: Headers, token: str
) -> tuple[int, str, dict[str, str]] | None:
    if scope["type"] == "http" and (
        scope["method"] == "OPTIONS"
        or (scope["method"] == "GET" and scope["path"] == HEALTH_PATH)
    ):
        return None
    given = _token_given(scope, headers)
    bearer = {"WWW-Authenticate": "Bearer"}
    if given is None:
        return 401, "A bearer token is required", bearer
    if not secrets.compare_digest(given.encode(), token.encode()):
        return 401, "The access token is invalid", bearer
    return None


def refusal(
    scope: Scope, settings: AccessSettings
) -> tuple[int, str, dict[str, str]] | None:
    """Status, message and headers of the refusal of a request, or ``None``"""

    headers = Headers(scope=scope)
    host = headers.get("host", "").lower()
    if settings.hosts and not host_allowed(host, settings.hosts):
        return 400, "This Host is not allowed", {}
    origin = headers.get("origin")
    changing = scope["type"] == "websocket" or scope["method"] in MUTATING
    if (
        settings.check_origin
        and origin is not None
        and changing
        and not origin_allowed(origin, host, cors_origins())
    ):
        return 403, "This Origin is not allowed", {}
    if settings.token is None:
        return None
    return _token_refusal(scope, headers, settings.token)


class AccessGuard:
    """ASGI middleware that applies :class:`AccessSettings` to every request"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        settings = AccessSettings.from_environment()
        reason = refusal(scope, settings) if settings.active else None
        if reason is None:
            await self.app(scope, receive, send)
            return
        status, message, headers = reason
        if scope["type"] == "websocket":
            # Closing before accepting answers the handshake with HTTP 403
            await send({"type": "websocket.close", "code": 1008})
            return
        response = JSONResponse(
            {"detail": message}, status_code=status, headers=headers
        )
        await response(scope, receive, send)
