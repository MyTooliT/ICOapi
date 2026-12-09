"""Module containing logic for cloud connections

The code is in :mod:`icoremote.trident.connection`; this module keeps the
names that ICOapi imports.
"""

from icoremote.trident.connection import (
    METHODS,
    AuthorizationError,
    BearerAuthConnection,
    BearerAuthRoutes,
    CloudConnection,
    HostNotFoundError,
    PresignError,
    RouteDescription,
)

__all__ = [
    "METHODS",
    "AuthorizationError",
    "BearerAuthConnection",
    "BearerAuthRoutes",
    "CloudConnection",
    "HostNotFoundError",
    "PresignError",
    "RouteDescription",
]
