"""Trident storage client

The code is in :mod:`icoremote.trident`; this module keeps the names that
ICOapi imports.
"""

from icoremote.trident import (
    AuthorizationError,
    HostNotFoundError,
    PresignError,
)
from icoremote.trident.client import (
    FileUploadDetails,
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
