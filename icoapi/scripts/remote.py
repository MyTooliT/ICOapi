"""Remote targets: S3-compatible storage next to Trident

The connection settings are in ``dataspace.yaml`` (``connector: s3``, schema
version 2.0.0; Trident keeps schema 1.0.0 and its own code in
:mod:`icoapi.routers.cloud_routes`). The credentials of an S3 target are not
in that file: they are in the credential store (``<data dir>/secrets``), so
the configuration and its backups never hold a secret.
"""

# -- Imports ------------------------------------------------------------------

import hmac
import logging
import os
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

import icoschema
import yaml
from fastapi import Header, HTTPException
from icoremote.config import s3_from_connection
from icoremote.errors import RemoteError
from icoremote.s3.store import S3Store
from icoremote.secrets import CredentialStore
from icoremote.sync import SyncRecord, SyncStatus, compare
from starlette.concurrency import run_in_threadpool

from icoapi.models.globals import (
    TridentHandler,
    get_messenger,
    setup_trident,
)
from icoapi.models.models import Feature
from icoapi.models.remote import RemoteHandler
from icoapi.scripts.file_handling import (
    get_application_dir,
    get_dataspace_file_path,
)

logger = logging.getLogger(__name__)

TOKEN_VARIABLE = "ICOAPI_REMOTE_TOKEN"
TOKEN_HEADER = "X-ICO-Remote-Token"

# -- Files and secrets --------------------------------------------------------


def credential_store() -> CredentialStore:
    """Credentials of the target (folder ``secrets`` of the data directory)"""

    return CredentialStore(Path(get_application_dir()) / "secrets")


@lru_cache(maxsize=4)
def _sync_record(path: str) -> SyncRecord:
    return SyncRecord(path)


def sync_record() -> SyncRecord:
    """What is known about the files and their remote objects"""

    return _sync_record(
        str(Path(get_application_dir()) / "remote" / "sync.json")
    )


def read_connection() -> dict[str, Any] | None:
    """The ``connection`` section of ``dataspace.yaml`` (``None`` if the file
    is missing or not usable)"""

    try:
        with open(get_dataspace_file_path(), encoding="utf-8") as file:
            payload = yaml.safe_load(file)
    except (OSError, yaml.YAMLError):
        return None
    connection = (
        payload.get("connection") if isinstance(payload, dict) else None
    )
    return connection if isinstance(connection, dict) else None


def connector_of(connection: dict[str, Any] | None) -> str | None:
    """Kind of target a ``connection`` section describes"""

    if connection is None:
        return None
    connector = connection.get("connector")
    return str(connector).strip().lower() if connector else None


# -- Token guard --------------------------------------------------------------


async def require_remote_token(
    x_ico_remote_token: Annotated[str | None, Header()] = None,
) -> None:
    """Dependency of the routes that change the target or the credentials

    If ``ICOAPI_REMOTE_TOKEN`` is set (read on every request, like the
    other access settings), the header ``X-ICO-Remote-Token`` must carry it.
    Without the variable the routes are open, as the configuration upload
    has always been.
    """

    expected = os.getenv(TOKEN_VARIABLE, "").strip()
    if not expected:
        return
    if x_ico_remote_token is None or not hmac.compare_digest(
        x_ico_remote_token.encode(), expected.encode()
    ):
        raise HTTPException(
            status_code=403,
            detail=f"This needs the token in the header {TOKEN_HEADER}.",
        )


def token_required() -> bool:
    """``True`` if the routes that change the target ask for the token"""

    return bool(os.getenv(TOKEN_VARIABLE, "").strip())


# -- Setup --------------------------------------------------------------------


async def setup_remote() -> None:
    """Set up the target of ``dataspace.yaml``, whatever kind it is

    A Trident target is set up exactly as before (:func:`setup_trident`).
    """

    connection = read_connection()
    if connector_of(connection) != "s3":
        RemoteHandler.clear()
        await setup_trident()
        return
    assert connection is not None
    await _setup_s3(connection)


async def _setup_s3(connection: dict[str, Any]) -> None:
    TridentHandler.client = None
    await TridentHandler.reset()
    RemoteHandler.clear()
    if not connection.get("enabled"):
        logger.info("Remote target disabled")
        return

    feature = Feature(enabled=True, healthy=False, backend="s3")
    TridentHandler.feature = feature
    try:
        target, in_file = s3_from_connection(connection)
    except ValueError as error:
        RemoteHandler.error = f"The configuration is not valid: {error}"
        logger.error(RemoteHandler.error)
        await get_messenger().push_messenger_update()
        return
    credentials = credential_store().load_s3() or in_file
    if credentials is None:
        RemoteHandler.error = "There are no credentials for the target."
        logger.warning(RemoteHandler.error)
        await get_messenger().push_messenger_update()
        return

    store = S3Store(target, credentials)
    RemoteHandler.store = store
    try:
        await run_in_threadpool(store.authenticate)
        feature.healthy = True
    except RemoteError as error:
        RemoteHandler.error = str(error)
        logger.error("Cannot connect to the remote target: %s", error)
    await get_messenger().push_messenger_update()


def update_feature(*, can_read: bool, can_write: bool) -> None:
    """Remember what the credentials may do (after a connection test)"""

    TridentHandler.feature.can_read = can_read
    TridentHandler.feature.can_write = can_write


# -- Index and status ---------------------------------------------------------


def build_index(path: str | os.PathLike[str]) -> dict[str, Any]:
    """The index of a recording (ICOschema); a file ICOschema cannot read
    (for example one that is not complete) gets a short index that says why"""

    try:
        return icoschema.extract_index(path)
    except (ValueError, OSError) as error:
        logger.warning("No index for %s: %s", path, error)
        return {
            "index_schema_version": icoschema.INDEX_SCHEMA_VERSION,
            "file": {"size": Path(path).stat().st_size},
            "sources": [],
            "unavailable": str(error),
        }


def file_statuses(
    store: S3Store, measurement_dir: str
) -> dict[str, tuple[SyncStatus, str | None]]:
    """Status and modification time of the object for every file of the
    folder (blocking: run it in a thread)"""

    record = sync_record()
    objects = {item.name: item for item in store.list_with_index()}
    result: dict[str, tuple[SyncStatus, str | None]] = {}
    for filename in os.listdir(measurement_dir):
        path = os.path.join(measurement_dir, filename)
        if not os.path.isfile(path):
            continue
        remote = objects.get(filename)
        try:
            status = compare(filename, path, remote, record)
        except OSError:
            status = SyncStatus.ERROR
        result[filename] = (status, remote.last_modified if remote else None)
    return result


def now() -> str:
    """Current time as ISO text"""

    return datetime.now(UTC).isoformat(timespec="seconds")


def schema_header(name: str) -> dict[str, str]:
    """The ``info`` header of a configuration file of schema version 2.0.0"""

    return {
        "schema_name": "dataspace_schema",
        "schema_version": "2.0.0",
        "config_name": name,
        "config_date": datetime.now()
        .astimezone()
        .strftime("%Y-%m-%dT%H:%M:%S%z"),
        "config_version": "1.0.0",
    }


def store_s3_secret(parsed: Any, raw: bytes) -> bytes:
    """Move the keys of an uploaded S3 configuration into the credential
    store and return the file content without them

    Configuration files are kept as backups and can be downloaded again, so
    a secret does not stay in them. Files of other connectors are returned
    unchanged.
    """

    connection = parsed.get("connection") if isinstance(parsed, dict) else None
    if (
        not isinstance(connection, dict)
        or connector_of(connection) != "s3"
        or not connection.get("access_key_id")
    ):
        return raw
    _, credentials = s3_from_connection(connection)
    if credentials is not None:
        credential_store().save_s3(credentials)
    for key in ("access_key_id", "secret_access_key", "session_token"):
        connection.pop(key, None)
    return yaml.safe_dump(parsed, sort_keys=False).encode("utf-8")


def compare_local(name: str, path: str, remote: Any) -> bool:
    """Whether the local file is the object (nothing to download)"""

    return compare(name, path, remote, sync_record()) == SyncStatus.UP_TO_DATE
