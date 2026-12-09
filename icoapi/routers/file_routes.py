"""Routes for measurement data"""

import json
import logging
import os
import threading
from collections import OrderedDict
from collections.abc import AsyncGenerator
from datetime import datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.params import Depends
from fastapi.responses import FileResponse, StreamingResponse
from icoremote.sync import SyncStatus
from starlette.responses import PlainTextResponse
from tables import HDF5ExtError, NoSuchNodeError

from icoapi.models.globals import TridentHandler, get_trident_client
from icoapi.models.models import (
    Dataset,
    EmbeddedFileDeleteResponse,
    EmbeddedFileUploadResponse,
    FileCloudDetails,
    FileCloudStatus,
    FileListResponseModel,
    MeasuredSensor,
    MeasurementFileDetails,
    Metadata,
    MetadataPrefix,
    ParsedHDF5FileContent,
    ParsedMeasurement,
    ParsedMetadata,
)
from icoapi.models.remote import RemoteHandler
from icoapi.models.trident import RemoteObjectDetails, StorageClient
from icoapi.scripts.bundle import is_bundle_file, list_sources
from icoapi.scripts.cloud_scripts import get_cloud_details
from icoapi.scripts.data_handling import (
    AccelerationDataNotFoundError,
    downsample_min_max,
    get_file_data,
)
from icoapi.scripts.errors import (
    HTTP_404_FILE_NOT_FOUND_EXCEPTION,
    HTTP_404_FILE_NOT_FOUND_SPEC,
    HTTP_422_INVALID_HDF5_FILE_EXCEPTION,
    HTTP_422_INVALID_HDF5_FILE_SPEC,
)
from icoapi.scripts.file_handling import (
    append_embedded_file_to_hdf5,
    delete_embedded_file_from_hdf5,
    get_disk_space_in_gib,
    get_drive_or_root_path,
    get_embedded_file_from_hdf5,
    get_measurement_dir,
    get_suffixed_filename,
    is_dangerous_filename,
)
from icoapi.scripts.measurement import (
    clear_metadata,
    open_metadata_storage,
    write_metadata,
)
from icoapi.scripts.remote import file_statuses

router = APIRouter(prefix="/files", tags=["File Handling"])

logger = logging.getLogger(__name__)


def _source_names(file_path: str) -> list[str] | None:
    """Get the names of the sources of a file (if it has any)"""

    try:
        if not is_bundle_file(file_path):
            return None
        return [source.name for source in list_sources(file_path)]
    except Exception:
        # E.g. a file that is written at the moment
        return None


async def _s3_statuses(
    measurement_dir: str,
) -> dict[str, tuple[SyncStatus, str | None]] | None:
    """Status of every file against an S3 target (``None``: no S3 target)

    A target that does not answer gives every file the status ``error``, so
    the list of files itself keeps working.
    """

    store = RemoteHandler.store
    if store is None or not TridentHandler.feature.healthy:
        return None
    try:
        return await run_in_threadpool(file_statuses, store, measurement_dir)
    except Exception as error:
        logger.error(
            "Cannot get the status of the files on the target: %s", error
        )
        return {
            name: (SyncStatus.ERROR, None)
            for name in os.listdir(measurement_dir)
        }


def _s3_details(
    status: tuple[SyncStatus, str | None] | None,
) -> FileCloudDetails:
    """The cloud details of a file for an S3 target (no numeric ID there)"""

    if status is None:
        return FileCloudDetails(
            status=FileCloudStatus.NOT_UPLOADED, upload_timestamp=None, id=None
        )
    value, modified = status
    return FileCloudDetails(
        status=FileCloudStatus(value.value),
        upload_timestamp=modified,
        id=None,
    )


@router.get("")
async def list_files_and_capacity(
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
    storage: Annotated[StorageClient, Depends(get_trident_client)],
) -> FileListResponseModel:
    """Get file list and storage capacity information"""

    try:
        capacity = get_disk_space_in_gib(get_drive_or_root_path())
        files_info: list[MeasurementFileDetails] = []
        cloud_files: list[RemoteObjectDetails] = []
        s3_status = await _s3_statuses(measurement_dir)
        if storage is not None:
            try:
                cloud_files = (
                    await run_in_threadpool(storage.get_remote_objects)
                ).files
            except HTTPException:
                logger.error("Error listing cloud files")
            except Exception as e:
                logger.error(
                    "General exception when comparing files to cloud: %s", e
                )
        # Iterate over files in the directory
        for filename in os.listdir(measurement_dir):
            file_path = os.path.join(measurement_dir, filename)
            if os.path.isfile(file_path):
                # Get file creation time and size
                creation_time = datetime.fromtimestamp(
                    os.path.getctime(file_path)
                ).isoformat()
                file_size = os.path.getsize(file_path)
                try:
                    cloud_details = get_cloud_details(
                        file_path, filename, cloud_files
                    )
                except ValueError:
                    cloud_details = FileCloudDetails(
                        status=FileCloudStatus.ERROR,
                        upload_timestamp=None,
                        id=None,
                    )
                if s3_status is not None:
                    cloud_details = _s3_details(s3_status.get(filename))
                cloud_details = (
                    cloud_details
                    if storage is not None or s3_status is not None
                    else FileCloudDetails(
                        status=FileCloudStatus.NOT_UPLOADED,
                        upload_timestamp=None,
                        id=None,
                    )
                )

                details = MeasurementFileDetails(
                    name=filename,
                    size=file_size,
                    created=creation_time,
                    cloud=cloud_details,
                    sources=_source_names(file_path),
                )
                files_info.append(details)
        return FileListResponseModel(capacity, files_info, measurement_dir)
    except FileNotFoundError as error:
        raise HTTPException(
            status_code=404, detail="Directory not found"
        ) from error
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/{name}")
async def download_file(
    name: str, measurement_dir: Annotated[str, Depends(get_measurement_dir)]
):
    """Download measurement files"""

    # Sanitization
    danger, cause = is_dangerous_filename(name)
    if danger:
        raise HTTPException(
            status_code=405, detail=f"Method not allowed: {cause}"
        )

    full_path = os.path.join(measurement_dir, name)
    if not os.path.isfile(full_path):
        raise HTTPException(status_code=404, detail="File not found")

    return FileResponse(path=full_path, filename=name)


@router.delete("/{name}")
async def delete_file(
    name: str, measurement_dir: Annotated[str, Depends(get_measurement_dir)]
):
    """Delete measurement file"""

    # Sanitization
    danger, cause = is_dangerous_filename(name)
    if danger:
        raise HTTPException(
            status_code=405, detail=f"Method not allowed: {cause}"
        )

    full_path = os.path.join(measurement_dir, name)
    if os.path.isfile(full_path):
        try:
            os.remove(full_path)
            return {"detail": f"File '{name}' deleted successfully"}
        except Exception as e:
            raise HTTPException(
                status_code=500, detail=f"Failed to delete file: {e!s}"
            ) from e
    else:
        raise HTTPException(status_code=404, detail="File not found")


SourceQuery = Annotated[
    str | None,
    Query(
        description=(
            "Name of the source (STU/STH combination) of the data. A file "
            "with more than one source needs it (see `sources` of the "
            "metadata), a file with a single source does not."
        )
    ),
]


DEFAULT_ANALYZE_ROWS = 100_000
"""Number of rows per source that are sent to display a measurement"""

_ANALYZE_CACHE_SIZE = 8

_analyze_lock = threading.Lock()

_analyze_cache: OrderedDict[tuple, ParsedHDF5FileContent] = OrderedDict()
"""The downsampled content of the files that were analyzed last

Reading and reducing a file with millions of rows takes a while, but
switching between the sources of a file is something a user does all the time.
"""


def _analysis_data(
    file_path: str, source: str | None, max_rows: int
) -> ParsedHDF5FileContent:
    """Get the (downsampled) content of a file for display"""

    stat = os.stat(file_path)
    key = (file_path, stat.st_mtime_ns, stat.st_size, source, max_rows)
    with _analyze_lock:
        cached = _analyze_cache.get(key)
        if cached is not None:
            _analyze_cache.move_to_end(key)
            return cached

    content = get_file_data(file_path, source)
    content.acceleration_df = downsample_min_max(
        content.acceleration_df, max_rows
    )
    with _analyze_lock:
        _analyze_cache[key] = content
        while len(_analyze_cache) > _ANALYZE_CACHE_SIZE:
            _analyze_cache.popitem(last=False)
    return content


@router.get("/analyze/{name}", response_model=ParsedMeasurement)
async def get_analyzed_file(
    name: str,
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
    source: SourceQuery = None,
    max_rows: Annotated[
        int,
        Query(
            ge=1000,
            description=(
                "Approximate maximum number of rows to send (per source). "
                "Larger data is reduced, but keeps the peaks (minimum and "
                "maximum of every part of the data)"
            ),
        ),
    ] = DEFAULT_ANALYZE_ROWS,
) -> StreamingResponse:
    """Analyze measurement file"""

    danger, cause = is_dangerous_filename(name)
    if danger:
        raise HTTPException(
            status_code=405, detail=f"Method not allowed: {cause}"
        )

    file_path = os.path.join(measurement_dir, name)
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="File not found")

    parsed_file_content = await run_in_threadpool(
        _analysis_data, file_path, source, max_rows
    )

    # Total number of rows for progress tracking
    total_rows = len(parsed_file_content.acceleration_df)

    # Streaming generator function
    # We approach this as a StreamingResponse because reading, parsing and
    # sending the complete dataset takes forever
    async def data_generator() -> AsyncGenerator[str]:
        # First: yield metadata
        sensors_raw = parsed_file_content.sensor_df.to_dict(orient="records")
        for sensor_raw in sensors_raw:
            if "dimension" not in sensor_raw:
                sensor_raw["dimension"] = ""
        sensors: list[MeasuredSensor] = [
            MeasuredSensor(**sensor) for sensor in sensors_raw
        ]
        embedded_files = [
            embedded_file.model_copy(
                update={
                    "download_path": (
                        f"files/{name}/embedded/{embedded_file.dataset_name}"
                    )
                }
            )
            for embedded_file in parsed_file_content.embedded_files
        ]
        yield (
            ParsedMetadata(
                acceleration=parsed_file_content.acceleration_meta,
                pictures=parsed_file_content.pictures,
                sensors=sensors,
                embedded_files=embedded_files,
                sources=parsed_file_content.sources,
            ).model_dump_json()
            + "\n"
        )

        # Then: yield measurement data
        batch_size = 1000
        parsed_rows = 0

        for start in range(0, total_rows, batch_size):
            end = min(start + batch_size, total_rows)
            batch = parsed_file_content.acceleration_df.iloc[start:end]
            batch_counter = batch["counter"].tolist()
            batch_timestamp = batch["timestamp"].tolist()
            datasets = batch.drop(columns=["counter", "timestamp"])

            batch_dict = ParsedMeasurement(
                name=name,
                counter=batch_counter,
                timestamp=batch_timestamp,
                datasets=[
                    Dataset(name=column, data=batch[column].tolist())
                    for column in datasets.columns
                ],
            )

            # Serialize the batch as JSON and yield it
            yield batch_dict.model_dump_json() + "\n"

            # Update progress
            parsed_rows += len(batch)
            progress = parsed_rows / total_rows
            yield json.dumps({"progress": progress}) + "\n"

        # Final completion progress
        yield json.dumps({"progress": 1.0}) + "\n"

    return StreamingResponse(data_generator(), media_type="application/json")


@router.post("/analyze")
async def post_analyzed_file(
    file: UploadFile,
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
) -> PlainTextResponse:
    """Upload file for analysis"""

    assert file.filename is not None
    filename = get_suffixed_filename(file.filename, measurement_dir)

    file_path = os.path.join(measurement_dir, filename)

    with open(file_path, "wb") as f:
        f.write(file.file.read())

    return PlainTextResponse(filename)


@router.post(
    "/{name}/embedded",
    response_model=list[EmbeddedFileUploadResponse],
    responses={
        404: HTTP_404_FILE_NOT_FOUND_SPEC,
        422: HTTP_422_INVALID_HDF5_FILE_SPEC,
    },
)
async def upload_embedded_file(
    name: str,
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
    files: list[UploadFile] = File(..., description="Files to store in HDF5"),
) -> list[EmbeddedFileUploadResponse]:
    """Append uploaded files below the embedded_files group"""

    danger, cause = is_dangerous_filename(name)
    if danger:
        raise HTTPException(
            status_code=405, detail=f"Method not allowed: {cause}"
        )

    file_path = os.path.join(measurement_dir, name)
    if not os.path.isfile(file_path):
        raise HTTP_404_FILE_NOT_FOUND_EXCEPTION

    try:
        responses: list[EmbeddedFileUploadResponse] = []
        for file in files:
            payload = await file.read()
            responses.append(
                append_embedded_file_to_hdf5(
                    file_path,
                    file.filename,
                    payload,
                    file.content_type,
                )
            )
        return responses
    except HDF5ExtError as exc:
        raise HTTP_422_INVALID_HDF5_FILE_EXCEPTION from exc


@router.get(
    "/{name}/embedded/{dataset_name}",
    responses={
        404: HTTP_404_FILE_NOT_FOUND_SPEC,
        422: HTTP_422_INVALID_HDF5_FILE_SPEC,
    },
)
async def download_embedded_file(
    name: str,
    dataset_name: str,
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
) -> StreamingResponse:
    """Download an embedded file from an HDF5 file"""

    danger, cause = is_dangerous_filename(name)
    if danger:
        raise HTTPException(
            status_code=405, detail=f"Method not allowed: {cause}"
        )

    file_path = os.path.join(measurement_dir, name)
    if not os.path.isfile(file_path):
        raise HTTP_404_FILE_NOT_FOUND_EXCEPTION

    try:
        embedded_file = get_embedded_file_from_hdf5(file_path, dataset_name)
    except NoSuchNodeError as exc:
        raise HTTP_404_FILE_NOT_FOUND_EXCEPTION from exc
    except HDF5ExtError as exc:
        raise HTTP_422_INVALID_HDF5_FILE_EXCEPTION from exc

    quoted_name = quote(embedded_file.original_name)
    return StreamingResponse(
        iter([embedded_file.content]),
        media_type=embedded_file.mime,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{embedded_file.original_name}"; '
                f"filename*=UTF-8''{quoted_name}"
            )
        },
    )


@router.delete(
    "/{name}/embedded/{dataset_name}",
    responses={
        200: {"description": "Embedded file deleted successfully."},
        404: HTTP_404_FILE_NOT_FOUND_SPEC,
        422: HTTP_422_INVALID_HDF5_FILE_SPEC,
    },
)
async def delete_embedded_file(
    name: str,
    dataset_name: str,
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
) -> EmbeddedFileDeleteResponse:
    """Delete an embedded file from an HDF5 file"""

    danger, cause = is_dangerous_filename(name)
    if danger:
        raise HTTPException(
            status_code=405, detail=f"Method not allowed: {cause}"
        )

    file_path = os.path.join(measurement_dir, name)
    if not os.path.isfile(file_path):
        raise HTTP_404_FILE_NOT_FOUND_EXCEPTION

    try:
        delete_embedded_file_from_hdf5(file_path, dataset_name)
    except NoSuchNodeError as exc:
        raise HTTP_404_FILE_NOT_FOUND_EXCEPTION from exc
    except HDF5ExtError as exc:
        raise HTTP_422_INVALID_HDF5_FILE_EXCEPTION from exc

    return EmbeddedFileDeleteResponse(
        dataset_name=dataset_name, file_name=name
    )


@router.get("/analyze/meta/{name}")
async def get_file_meta(
    name: str,
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
    source: SourceQuery = None,
) -> ParsedMetadata:
    """Get measurement file metadata"""

    data = get_file_data(os.path.join(measurement_dir, name), source)
    embedded_files = [
        embedded_file.model_copy(
            update={
                "download_path": (
                    f"/api/v1/files/{name}/embedded/"
                    f"{embedded_file.dataset_name}"
                )
            }
        )
        for embedded_file in data.embedded_files
    ]
    return ParsedMetadata(
        acceleration=data.acceleration_meta,
        pictures=data.pictures,
        sensors=[
            MeasuredSensor(**sensor)
            for sensor in data.sensor_df.to_dict(orient="records")
        ],
        embedded_files=embedded_files,
        sources=data.sources,
    )


@router.post(
    "/post_meta/{name}",
    responses={
        200: {"description": "Metadata successfully saved"},
        404: HTTP_404_FILE_NOT_FOUND_SPEC,
    },
)
async def overwrite_post_meta(
    name: str,
    metadata: Metadata,
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
):
    """Add or overwrite post metadata in measurement file

    This also works for files that do not have any post metadata yet, and
    for a `metadata.profile` that differs from whatever profile the file
    previously had (any picture arrays belonging to the old metadata are
    removed first).
    """

    file_path = os.path.join(measurement_dir, name)
    if not os.path.isfile(file_path):
        raise HTTP_404_FILE_NOT_FOUND_EXCEPTION

    try:
        with open_metadata_storage(Path(file_path)) as storage:
            clear_metadata(MetadataPrefix.POST, storage)
            write_metadata(MetadataPrefix.POST, metadata, storage)
    except NoSuchNodeError as error:
        raise AccelerationDataNotFoundError from error


@router.post(
    "/pre_meta/{name}",
    responses={
        200: {"description": "Metadata successfully saved"},
        404: HTTP_404_FILE_NOT_FOUND_SPEC,
    },
)
async def overwrite_pre_meta(
    name: str,
    metadata: Metadata,
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
):
    """Add or overwrite pre metadata in measurement file

    This also works for files that do not have any pre metadata yet, and
    for a `metadata.profile` that differs from whatever profile the file
    previously had (any picture arrays belonging to the old metadata are
    removed first).
    """

    file_path = os.path.join(measurement_dir, name)
    if not os.path.isfile(file_path):
        raise HTTP_404_FILE_NOT_FOUND_EXCEPTION

    try:
        with open_metadata_storage(Path(file_path)) as storage:
            clear_metadata(MetadataPrefix.PRE, storage)
            write_metadata(MetadataPrefix.PRE, metadata, storage)
    except NoSuchNodeError as error:
        raise AccelerationDataNotFoundError from error


@router.delete(
    "/post_meta/{name}",
    responses={
        200: {"description": "Metadata deleted successfully"},
        404: HTTP_404_FILE_NOT_FOUND_SPEC,
    },
)
async def delete_post_meta(
    name: str,
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
):
    """Delete post metadata from measurement file, if any exists"""

    file_path = os.path.join(measurement_dir, name)
    if not os.path.isfile(file_path):
        raise HTTP_404_FILE_NOT_FOUND_EXCEPTION

    try:
        with open_metadata_storage(Path(file_path)) as storage:
            clear_metadata(MetadataPrefix.POST, storage)
    except NoSuchNodeError as error:
        raise AccelerationDataNotFoundError from error


@router.delete(
    "/pre_meta/{name}",
    responses={
        200: {"description": "Metadata deleted successfully"},
        404: HTTP_404_FILE_NOT_FOUND_SPEC,
    },
)
async def delete_pre_meta(
    name: str,
    measurement_dir: Annotated[str, Depends(get_measurement_dir)],
):
    """Delete pre metadata from measurement file, if any exists"""

    file_path = os.path.join(measurement_dir, name)
    if not os.path.isfile(file_path):
        raise HTTP_404_FILE_NOT_FOUND_EXCEPTION

    try:
        with open_metadata_storage(Path(file_path)) as storage:
            clear_metadata(MetadataPrefix.PRE, storage)
    except NoSuchNodeError as error:
        raise AccelerationDataNotFoundError from error
