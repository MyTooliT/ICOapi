"""Trident storage client

The code is in :mod:`icoremote.trident`; this module keeps the names that
ICOapi imports.
"""

from icoremote.trident.client import (
    AuthorizationError,
    FileUploadDetails,
    HostNotFoundError,
    PresignError,
    RemoteObjectDetails,
    RemoteObjectListDetails,
    StorageClient,
    validate_presign_url,
)

__all__ = [
    "AuthorizationError",
    "FileUploadDetails",
    "HostNotFoundError",
    "PresignError",
    "RemoteObjectDetails",
    "RemoteObjectListDetails",
    "StorageClient",
    "validate_presign_url",
]
