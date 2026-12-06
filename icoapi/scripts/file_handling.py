"""File handling code"""

import logging
import os
import platform
import re
import shutil
import sys
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pathvalidate
import tables
from dotenv import load_dotenv
from platformdirs import user_data_dir

from icoapi.models.models import (
    DiskCapacity,
    EmbeddedFileContent,
    EmbeddedFileUploadResponse,
)
from icoapi.scripts import bundle
from icoapi.scripts.bundle import is_bundle_file
from icoapi.scripts.config_helper import CONFIG_FILE_DEFINITIONS

logger = logging.getLogger(__name__)

# Prefix of all routes of the API
API_PREFIX = "/api/v1"


def get_file_download_route(file_name: str) -> str:
    """Get the route (without host) to download a measurement file"""

    return f"{API_PREFIX}/files/{quote(file_name, safe='')}"


def load_env_file():
    """Load environment configuration"""

    # First try: local development
    env_loaded = load_dotenv(
        os.path.join(
            os.path.abspath(os.path.join(os.getcwd())),
            ".env",
        ),
        verbose=True,
        override=True,
    )
    if not env_loaded and not is_bundled():
        # Second try: project root (source checkout), independent of the
        # working directory, e.g. when started from an IDE or ICOdaq
        env_loaded = load_dotenv(
            os.path.join(
                os.path.dirname(
                    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                ),
                ".env",
            ),
            override=True,
        )
    if not env_loaded:
        # Third try: configs directory
        logger.warning(
            "Environment variables not found in local directory. Trying to"
            " load from app data: %s",
            get_config_dir(),
        )
        env_loaded = load_dotenv(
            os.path.join(get_config_dir(), ".env"), verbose=True
        )
    if not env_loaded and is_bundled():
        # Fourth try: we should be in the bundled state
        bundle_dir = sys._MEIPASS
        logger.warning(
            "Environment variables not found in local directory. Trying to"
            " load from app data: %s",
            bundle_dir,
        )
        env_loaded = load_dotenv(
            os.path.join(bundle_dir, "config", ".env"), verbose=True
        )
    if not env_loaded:
        logger.info("Environment variables not found - using builtins.")


def is_bundled():
    """Check if in bundled state"""

    return getattr(sys, "frozen", False)


def get_application_dir() -> str:
    """Get application directory

    ``ICOAPI_DATA_DIR`` names the folder itself (any absolute or relative
    path, for example the data folder of a desktop app that starts the API).
    Without it the folder is called ``VITE_APPLICATION_FOLDER`` (default
    ``ICOdaq``) and lies in the user data directory of the operating system.
    """

    configured = os.getenv("ICOAPI_DATA_DIR", "").strip()
    if configured:
        return str(Path(configured).expanduser().absolute())
    name = os.getenv("VITE_APPLICATION_FOLDER", "ICOdaq")
    return user_data_dir(name, appauthor=False)


def get_measurement_dir() -> str:
    """Get measurement directory"""

    measurement_dir = os.path.join(get_application_dir(), "measurements")
    logger.info("Measurement directory: %s", measurement_dir)
    return measurement_dir


def get_config_dir() -> str:
    """Get configuration directory"""

    config_dir = os.path.join(get_application_dir(), "config")
    logger.info("Config directory: %s", config_dir)
    return config_dir


def get_dataspace_file_path() -> str:
    """Get dataspace configuration path"""

    return os.path.join(
        get_config_dir(), CONFIG_FILE_DEFINITIONS.DATASPACE.filename
    )


def get_sensors_file_path() -> str:
    """Get path to sensor configuration file"""

    return os.path.join(
        get_config_dir(), CONFIG_FILE_DEFINITIONS.SENSORS.filename
    )


def get_metadata_file_path() -> str:
    """Get path of metadata configuration"""

    return os.path.join(
        get_config_dir(), CONFIG_FILE_DEFINITIONS.METADATA.filename
    )


def copy_config_files_if_not_exists(src_path: str, dest_path: str):
    """Copy configuration file, if it does not exist yet"""

    for f in os.listdir(src_path):
        if os.path.isfile(os.path.join(dest_path, f)):
            logger.info("Config file %s already exists in %s", f, dest_path)
        else:
            shutil.copy(os.path.join(src_path, f), os.path.join(dest_path, f))
            logger.info("Copied config file %s to %s", f, dest_path)


def tries_to_traverse_directory(received_filename: str | os.PathLike) -> bool:
    """Check if a received filename tries to traverse the dir hierarchy"""

    directory_traversal_linux_chars = ["/", "%2F"]
    directory_traversal_windows_chars = ["\\", "%5C"]
    forbidden_substrings = [
        "..",
        *directory_traversal_linux_chars,
        *directory_traversal_windows_chars,
    ]
    filename = str(received_filename)

    return any(substring in filename for substring in forbidden_substrings)


def is_dangerous_filename(filename: str) -> tuple[bool, str | None]:
    """
    Tries to determine if a filename is dangerous.
    Mainly by focussing on two aspects:
    - Is there an attempt to traverse directories
    - Is the *.hdf5 ending present in the filename
    """

    if tries_to_traverse_directory(filename):
        return True, "Tried to traverse directories"

    if not filename.endswith(".hdf5"):
        return True, "Tried to download non-HDF5-file"

    return False, None


def get_disk_space_in_gib(
    path_or_drive: str | os.PathLike = "/",
) -> DiskCapacity:
    """Get disk space in gibibyte"""

    try:
        total, _, free = shutil.disk_usage(path_or_drive)

        total_gb = round(total / (2**30), 2)
        available_gb = round(free / (2**30), 2)

        return DiskCapacity(total_gb, available_gb)
    except Exception as e:
        logger.error("Error retrieving disk space: %s", e)
        return DiskCapacity(None, None)


def get_drive_or_root_path() -> str:
    """Get root of filesystem"""

    os_type = platform.system()
    return "C:\\" if os_type == "Windows" else "/"


def get_suffixed_filename(base_name: str, directory: str) -> str:
    """Get suffixed filename"""

    return get_suffixed_name(base_name, os.listdir(directory))


def get_suffixed_name(base_name: str, existing_names: Iterable[str]) -> str:
    """Get suffixed name for a collection of existing names"""

    existing_name_set = set(existing_names)
    possible_name = base_name
    suffix: int = 0

    while possible_name in existing_name_set:
        suffix += 1
        tokens = possible_name.rsplit(".", maxsplit=1)
        if len(tokens) == 2:
            name, extension = tokens
            has_suffix = bool(re.search(r"__\d+$", name))
            if has_suffix:
                name = "__".join(name.split("__")[:-1])
            possible_name = f"{name}__{suffix}.{extension}"
        else:
            name = possible_name
            has_suffix = bool(re.search(r"__\d+$", name))
            if has_suffix:
                name = "__".join(name.split("__")[:-1])
            possible_name = f"{name}__{suffix}"

    return possible_name


def append_embedded_file_to_hdf5(
    hdf5_path: str,
    file_name: str | None,
    content: bytes,
    mime_type: str | None,
) -> EmbeddedFileUploadResponse:
    """Store an uploaded file as uint8 dataset below /embedded_files

    Files in the bundle format store embedded files in their own way (see
    :mod:`icoapi.scripts.bundle`).
    """

    original_name = file_name or "file"
    sanitized_name = pathvalidate.sanitize_filename(
        original_name, replacement_text="_"
    )
    sanitized_name = re.sub(r"\W+", "_", sanitized_name).strip("_") or "file"
    if sanitized_name[0].isdigit():
        sanitized_name = f"file__{sanitized_name}"
    stored_mime_type = mime_type or "application/octet-stream"
    byte_array = np.frombuffer(content, dtype=np.uint8)

    if is_bundle_file(hdf5_path):
        dataset_name = get_suffixed_name(
            sanitized_name, bundle.embedded_file_names(hdf5_path)
        )
        bundle.add_embedded_file(
            hdf5_path,
            dataset_name,
            content,
            stored_mime_type,
            original_name,
        )
        return EmbeddedFileUploadResponse(
            dataset_name=dataset_name,
            original_name=original_name,
            mime=stored_mime_type,
            size=len(content),
        )

    with tables.open_file(hdf5_path, mode="a") as hdf5_file:
        try:
            group = hdf5_file.get_node("/embedded_files")
        except tables.NoSuchNodeError:
            group = hdf5_file.create_group("/", "embedded_files")

        existing_names = [node.name for node in hdf5_file.list_nodes(group)]
        dataset_name = get_suffixed_name(sanitized_name, existing_names)
        dataset = hdf5_file.create_array(group, dataset_name, byte_array)
        dataset.attrs["size"] = len(content)
        dataset.attrs["mime"] = stored_mime_type
        dataset.attrs["original_name"] = original_name

    return EmbeddedFileUploadResponse(
        dataset_name=dataset_name,
        original_name=original_name,
        mime=stored_mime_type,
        size=len(content),
    )


def get_embedded_file_from_hdf5(
    hdf5_path: str, dataset_name: str
) -> EmbeddedFileContent:
    """Retrieve an embedded file from an HDF5 dataset"""

    if is_bundle_file(hdf5_path):
        stored = bundle.get_embedded_file(hdf5_path, dataset_name)
        return EmbeddedFileContent(
            content=stored.content,
            original_name=stored.original_name or dataset_name,
            mime=stored.mime,
        )

    with tables.open_file(hdf5_path, mode="r") as hdf5_file:
        dataset = hdf5_file.get_node(f"/embedded_files/{dataset_name}")
        raw_content = dataset.read()
        content = (
            raw_content
            if isinstance(raw_content, bytes)
            else raw_content.tobytes()
        )
        original_name = getattr(dataset.attrs, "original_name", dataset_name)
        mime = getattr(dataset.attrs, "mime", "application/octet-stream")

    return EmbeddedFileContent(
        content=content,
        original_name=original_name,
        mime=mime,
    )


def delete_embedded_file_from_hdf5(hdf5_path: str, dataset_name: str) -> None:
    """Delete an embedded file dataset from an HDF5 file"""

    if is_bundle_file(hdf5_path):
        bundle.delete_embedded_file(hdf5_path, dataset_name)
        return

    with tables.open_file(hdf5_path, mode="a") as hdf5_file:
        hdf5_file.remove_node("/embedded_files", dataset_name)


def ensure_folder_exists(path):
    """Create folder if it does not exist already"""

    if not os.path.exists(path):
        os.makedirs(path)
        logger.info("Created directory %s", path)
