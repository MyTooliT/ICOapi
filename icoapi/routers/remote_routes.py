"""Remote target routes (S3-compatible storage; Trident stays in ``/cloud``)

Routes that change the target or the credentials need the token of
``ICOAPI_REMOTE_TOKEN`` (if it is set), see :func:`require_remote_token`.
"""

# -- Imports ------------------------------------------------------------------

import dataclasses
import logging
import os
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import yaml
from fastapi import APIRouter, Body, Depends, HTTPException
from icoremote.config import validate_s3_connection
from icoremote.errors import (
    AuthorizationError,
    ConflictError,
    HostNotFoundError,
    ObjectNotFoundError,
    RemoteError,
)
from icoremote.s3.client import S3Credentials
from icoremote.s3.store import S3Store
from starlette.concurrency import run_in_threadpool

from icoapi.models.globals import MeasurementSingleton, TridentHandler
from icoapi.models.remote import RemoteHandler, get_remote_store
from icoapi.scripts.config_helper import store_config_file
from icoapi.scripts.errors import HTTP_409_MEASUREMENT_RUNNING_EXCEPTION
from icoapi.scripts.file_handling import (
    get_config_dir,
    get_dataspace_file_path,
    get_measurement_dir,
)
from icoapi.scripts.remote import (
    build_index,
    compare_local,
    connector_of,
    credential_store,
    file_statuses,
    read_connection,
    require_remote_token,
    schema_header,
    setup_remote,
    sync_record,
    token_required,
    update_feature,
)

router = APIRouter(prefix="/remote", tags=["Remote Target"])

logger = logging.getLogger(__name__)

GUARD = [Depends(require_remote_token)]

# -- Helpers ------------------------------------------------------------------


def _store(store: S3Store | None) -> S3Store:
    if store is None:
        raise HTTPException(
            status_code=409, detail="There is no S3 target set up."
        )
    return store


def _local_path(measurement_dir: str, filename: str) -> str:
    """Path of a file in the measurement folder (not outside of it)"""

    if filename != os.path.basename(filename) or filename.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid file name.")
    path = os.path.join(measurement_dir, filename)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="File not found.")
    return path


def _error(error: RemoteError) -> HTTPException:
    """The HTTP answer for an error of the remote target"""

    if isinstance(error, HostNotFoundError | AuthorizationError):
        return HTTPException(status_code=502, detail=str(error))
    if isinstance(error, ConflictError):
        return HTTPException(status_code=409, detail=str(error))
    if isinstance(error, ObjectNotFoundError):
        return HTTPException(status_code=404, detail=str(error))
    return HTTPException(status_code=502, detail=str(error))


def _not_while_recording() -> None:
    if MeasurementSingleton.get_instance().running:
        raise HTTP_409_MEASUREMENT_RUNNING_EXCEPTION


# -- Routes -------------------------------------------------------------------


@router.get("/target")
async def get_target() -> dict[str, Any]:
    """What the target is, whether it works, and what the credentials are
    (never the secret)"""

    connection = read_connection()
    feature = TridentHandler.feature
    shown = {
        key: value
        for key, value in (connection or {}).items()
        if key
        not in {
            "access_key_id",
            "secret_access_key",
            "session_token",
            "password",
        }
    }
    return {
        "connector": connector_of(connection),
        "connection": shown,
        "enabled": feature.enabled,
        "healthy": feature.healthy,
        "error": RemoteHandler.error,
        "credentials": credential_store().describe(),
        "token_required": token_required(),
    }


@router.put("/target", dependencies=GUARD)
async def put_target(
    connection: Annotated[dict[str, Any], Body()],
) -> dict[str, Any]:
    """Set the S3 target (writes ``dataspace.yaml``, schema 2.0.0)

    Keys in the body are not accepted here: they go to ``/remote/credentials``.
    """

    _not_while_recording()
    section = {**connection, "connector": "s3"}
    if {
        "access_key_id",
        "secret_access_key",
        "session_token",
    } & section.keys():
        raise HTTPException(
            status_code=422,
            detail="Credentials are set with PUT /remote/credentials.",
        )
    section.setdefault("enabled", True)
    errors = validate_s3_connection(section)
    if errors:
        raise HTTPException(status_code=422, detail="; ".join(errors))
    content = yaml.safe_dump(
        {"info": schema_header("S3 target"), "connection": section},
        sort_keys=False,
    )
    store_config_file(
        content.encode("utf-8"),
        get_config_dir(),
        os.path.basename(get_dataspace_file_path()),
    )
    await setup_remote()
    return await get_target()


@router.put("/credentials", dependencies=GUARD)
async def put_credentials(
    access_key_id: Annotated[str, Body()],
    secret_access_key: Annotated[str, Body()],
    session_token: Annotated[str | None, Body()] = None,
) -> dict[str, Any]:
    """Save the keys of the S3 target and connect with them"""

    if not access_key_id.strip() or not secret_access_key.strip():
        raise HTTPException(status_code=422, detail="Both keys are required.")
    credential_store().save_s3(
        S3Credentials(
            access_key_id.strip(),
            secret_access_key.strip(),
            session_token or None,
        )
    )
    await setup_remote()
    return await get_target()


@router.delete("/credentials", dependencies=GUARD)
async def delete_credentials() -> dict[str, Any]:
    """Remove the saved keys"""

    credential_store().clear()
    await setup_remote()
    return await get_target()


@router.post("/authenticate")
async def authenticate() -> dict[str, Any]:
    """Connect again (after a change at the server, or an error)"""

    await setup_remote()
    return await get_target()


@router.post("/test")
async def test_connection(
    store: Annotated[S3Store | None, Depends(get_remote_store)],
) -> dict[str, Any]:
    """Find out what the credentials may do (list, read, write, delete)"""

    result = await run_in_threadpool(_store(store).test)
    update_feature(can_read=result.can_read, can_write=result.can_write)
    return dataclasses.asdict(result)


@router.get("/files")
async def list_remote_files(
    store: Annotated[S3Store | None, Depends(get_remote_store)],
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
) -> dict[str, Any]:
    """The objects of the target and the status of every local file"""

    target = _store(store)
    try:
        objects = await run_in_threadpool(target.list_with_index)
        statuses = await run_in_threadpool(
            file_statuses, target, measurement_dir
        )
    except RemoteError as error:
        raise _error(error) from error
    return {
        "objects": [dataclasses.asdict(item) for item in objects],
        "local": {
            name: {"status": status.value, "remote_modified": modified}
            for name, (status, modified) in statuses.items()
        },
    }


@router.post("/upload")
async def upload(
    filename: Annotated[str, Body(embed=True)],
    store: Annotated[S3Store | None, Depends(get_remote_store)],
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
) -> dict[str, Any]:
    """Upload a file that is not on the target yet"""

    _not_while_recording()
    target = _store(store)
    path = _local_path(measurement_dir, filename)
    try:
        index = await run_in_threadpool(build_index, path)
        remote = await run_in_threadpool(
            lambda: target.upload(path, filename, index)
        )
    except RemoteError as error:
        raise _error(error) from error
    sync_record().record(filename, path, remote)
    logger.info("Uploaded <%s> to the remote target", filename)
    return {"status": "up_to_date", "remote": dataclasses.asdict(remote)}


@router.post("/update")
async def update(
    filename: Annotated[str, Body(embed=True)],
    store: Annotated[S3Store | None, Depends(get_remote_store)],
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
) -> dict[str, Any]:
    """Replace the object with the changed local file

    The object must be unchanged since the last upload or download (the
    ETag in the sync record): otherwise 409, and the user decides.
    """

    _not_while_recording()
    target = _store(store)
    path = _local_path(measurement_dir, filename)
    entry = sync_record().entry(filename)
    try:
        index = await run_in_threadpool(build_index, path)
        remote = await run_in_threadpool(
            lambda: target.replace(
                filename,
                path,
                index,
                expected_etag=entry.etag if entry else None,
            )
        )
    except RemoteError as error:
        raise _error(error) from error
    sync_record().record(filename, path, remote)
    logger.info("Updated <%s> on the remote target", filename)
    return {"status": "up_to_date", "remote": dataclasses.asdict(remote)}


def _local_version(path: str) -> dict[str, Any]:
    """Size and modification time of a local file"""

    stat = os.stat(path)
    return {
        "size": stat.st_size,
        "modified": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(
            timespec="seconds"
        ),
    }


@router.post("/download")
async def download(
    filename: Annotated[str, Body()],
    store: Annotated[S3Store | None, Depends(get_remote_store)],
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
    resolution: Annotated[
        Literal["overwrite", "discard"] | None, Body()
    ] = None,
) -> dict[str, Any]:
    """Download an object into the measurement folder

    If a different local file of that name exists the answer is 409 with
    ``detail.code == "exists"`` and size and modification time of both
    versions. The caller asks the user and repeats the request with
    ``resolution`` ``"overwrite"`` or ``"discard"`` (nothing is written).
    An identical file is left alone (``"identical"``), without a question.
    """

    _not_while_recording()
    target = _store(store)
    if filename != os.path.basename(filename) or filename.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid file name.")
    path = os.path.join(measurement_dir, filename)
    try:
        objects = await run_in_threadpool(target.list_with_index)
        remote = next((o for o in objects if o.name == filename), None)
        if remote is None:
            raise HTTPException(status_code=404, detail="Object not found.")

        if os.path.isfile(path):
            if await run_in_threadpool(compare_local, filename, path, remote):
                return {"status": "identical"}
            if resolution == "discard":
                return {"status": "discarded"}
            if resolution != "overwrite":
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "exists",
                        "local": _local_version(path),
                        "remote": {
                            "size": remote.size,
                            "modified": remote.last_modified,
                        },
                    },
                )
        os.makedirs(measurement_dir, exist_ok=True)
        await run_in_threadpool(target.download, filename, path)
    except RemoteError as error:
        raise _error(error) from error
    sync_record().record(filename, path, remote)
    logger.info("Downloaded <%s> from the remote target", filename)
    return {"status": "downloaded", "local": _local_version(path)}
