"""Support for uploading data to cloud storage"""

import logging
import os
from http.client import HTTPException as ClientHTTPException

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.params import Annotated, Body, Depends
from starlette.status import HTTP_502_BAD_GATEWAY

from icoapi.models.globals import (
    get_dataspace_config,
    get_trident_client,
    setup_trident,
)
from icoapi.models.models import CloudConfig, FileCloudDetails, FileCloudStatus
from icoapi.models.remote import RemoteHandler
from icoapi.models.trident import (
    AuthorizationError,
    FileUploadDetails,
    HostNotFoundError,
    PresignError,
    RemoteObjectDetails,
    StorageClient,
)
from icoapi.scripts.bundle import is_bundle_file, list_sources
from icoapi.scripts.data_handling import get_file_data
from icoapi.scripts.errors import (
    HTTP_500_CLOUD_UPLOAD_PRESIGN_EXCEPTION,
    HTTP_500_CLOUD_UPLOAD_PRESIGN_SPEC,
)
from icoapi.scripts.file_handling import get_measurement_dir
from icoapi.scripts.remote import setup_remote

router = APIRouter(prefix="/cloud", tags=["Cloud Connection"])


def check_put(response, what: str) -> None:
    """502 if the PUT of the file to the presigned URL was not accepted"""

    status_code = getattr(response, "status_code", 200)
    if status_code // 100 != 2:
        logger.error("The %s of the file failed: HTTP %s", what, status_code)
        raise HTTPException(
            status_code=HTTP_502_BAD_GATEWAY,
            detail=f"The {what} of the file failed (HTTP {status_code}).",
        )


def get_config_unless_s3() -> CloudConfig | None:
    """The Trident configuration; ``None`` with an S3 target (it has none)"""

    return None if RemoteHandler.is_s3() else get_dataspace_config()


logger = logging.getLogger(__name__)


@router.post(
    "/upload",
    responses={
        500: HTTP_500_CLOUD_UPLOAD_PRESIGN_SPEC,
    },
)
async def upload_file(
    filename: Annotated[str, Body(embed=True)],
    client: Annotated[StorageClient, Depends(get_trident_client)],
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
    config: Annotated[CloudConfig | None, Depends(get_config_unless_s3)],
):
    """Upload file to cloud storage"""

    if RemoteHandler.is_s3():
        # Same behavior as /remote/upload (the Files screen has one button)
        from icoapi.routers import remote_routes  # noqa: PLC0415

        await remote_routes.upload(
            filename, RemoteHandler.store, measurement_dir
        )
        return
    assert config is not None

    if client is None:
        logger.warning(
            "Tried to upload file to cloud, but no cloud connection is"
            " available."
        )
        raise HTTPException(
            status_code=503, detail="There is no connection to the cloud."
        )
    else:
        full_path = os.path.join(measurement_dir, filename)
        # The whole file is uploaded. Pre and post metadata are the same for
        # every source of a file, so the metadata of the first source
        # describes the file.
        sources = (
            await run_in_threadpool(list_sources, full_path)
            if is_bundle_file(full_path)
            else []
        )
        file_data = await run_in_threadpool(
            get_file_data, full_path, sources[0].name if sources else None
        )
        metadata = file_data.acceleration_meta

        for key, item in metadata.attributes["pre_metadata"][
            "parameters"
        ].items():
            if key.endswith("_pictures"):
                metadata.attributes["pre_metadata"]["parameters"][key] = len(
                    item
                )

        for key, item in metadata.attributes["post_metadata"][
            "parameters"
        ].items():
            if key.endswith("_pictures"):
                metadata.attributes["post_metadata"]["parameters"][key] = len(
                    item
                )

        upload_details = FileUploadDetails(
            key=filename,
            name=filename,
            metadata=metadata.__dict__,
        )

        root = config.virtual_group_root
        profile = metadata.attributes["pre_metadata"]["profile"]

        if config.virtual_group_root is not None:
            vg = root

            if profile is not None:
                vg = f"{root}/{profile}"

            upload_details.virtual_group = vg

        try:
            response = await run_in_threadpool(
                client.upload_file,
                os.path.join(measurement_dir, filename),
                upload_details,
            )
            check_put(response, "upload")
            logger.info("Successfully uploaded file <%s>", filename)
        except PresignError as e:
            raise HTTP_500_CLOUD_UPLOAD_PRESIGN_EXCEPTION from e


@router.post("/update")
async def update_file(
    file_id: Annotated[int | None, Body(embed=True)],
    filename: Annotated[str, Body(embed=True)],
    client: Annotated[StorageClient, Depends(get_trident_client)],
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
) -> FileCloudDetails:
    """Update file in cloud storage"""
    if RemoteHandler.is_s3():
        from icoapi.routers import remote_routes  # noqa: PLC0415

        await remote_routes.update(
            filename, RemoteHandler.store, measurement_dir
        )
        return FileCloudDetails(
            id=None, status=FileCloudStatus.UP_TO_DATE, upload_timestamp=None
        )
    if file_id is None:
        raise HTTPException(status_code=400, detail="File ID is required")

    try:
        response = await run_in_threadpool(
            client.update_file,
            file_id,
            os.path.join(measurement_dir, filename),
        )
    except PresignError as e:
        raise HTTPException(
            status_code=500, detail="Error getting presigned URL"
        ) from e
    except (HostNotFoundError, AuthorizationError) as e:
        raise HTTPException(
            status_code=HTTP_502_BAD_GATEWAY, detail=str(e) or type(e).__name__
        ) from e
    except ClientHTTPException as e:
        logger.error("Error updating file: %s", e)
        raise HTTPException(
            status_code=500, detail="Error updating file"
        ) from e

    check_put(response, "update")
    logger.info(
        "Successfully updated file <%s> with id <%i>", filename, file_id
    )
    return FileCloudDetails(
        id=file_id, status=FileCloudStatus.UP_TO_DATE, upload_timestamp=None
    )


@router.post("/authenticate")
async def authenticate(
    storage: Annotated[StorageClient, Depends(get_trident_client)],
):
    """Authenticate to cloud storage"""

    if RemoteHandler.is_s3():
        await setup_remote()
        return
    if storage is None:
        logger.warning(
            "Tried to authenticate to cloud, but no cloud connection is"
            " available."
        )
        await setup_trident()
    else:
        await run_in_threadpool(storage.revoke_auth)
        await setup_trident()
        try:
            await run_in_threadpool(storage.authenticate)
        except HTTPException as e:
            logger.error(e)
        except HostNotFoundError as e:
            raise HTTPException(
                status_code=HTTP_502_BAD_GATEWAY, detail=str(e)
            ) from e
        except AuthorizationError as e:
            raise HTTPException(
                status_code=HTTP_502_BAD_GATEWAY, detail=str(e)
            ) from e


@router.get("")
async def get_cloud_files(
    storage: Annotated[StorageClient, Depends(get_trident_client)],
) -> list[RemoteObjectDetails]:
    """Get files from cloud"""

    if storage is None:
        logger.warning(
            "Tried to authenticate to cloud, but no cloud connection is"
            " available."
        )
        await setup_trident()
        return []

    try:
        objects = await run_in_threadpool(storage.get_remote_objects)
        return objects.files
    except Exception as e:
        logger.error("Error getting cloud files.")
        logger.error(e)
        raise HTTPException(status_code=HTTP_502_BAD_GATEWAY) from e
