"""Pin how local files are compared with the objects on Trident

Part of Phase 0 of ``ICOtronic-Suite/docs/redesign/plans/REMOTE-TARGET.md``.
"""

# -- Imports ------------------------------------------------------------------

import hashlib
import os
from pathlib import Path

from pytest import fixture, mark, raises

from icoapi.models.models import FileCloudStatus
from icoapi.models.trident import RemoteObjectDetails
from icoapi.scripts.cloud_scripts import get_cloud_details

# -- Helpers ------------------------------------------------------------------

CONTENT = b"measurement"
CLOUD_TIME = "2026-01-10T00:00:00Z"
CLOUD_SECONDS = 1768003200  # 2026-01-10T00:00:00Z
OLDER = CLOUD_SECONDS - 86400
NEWER = CLOUD_SECONDS + 86400


def remote(
    identifier: int = 1, name: str = "file.hdf5", **fields
) -> RemoteObjectDetails:
    """Remote object with the given fields"""

    values = {
        "id": identifier,
        "bucket": "common",
        "objectname": name,
        "name": name,
        "description": None,
        "metadata": {},
        "created_at": CLOUD_TIME,
        "s3_lastmodified": CLOUD_TIME,
        "s3_size": len(CONTENT),
        "origin": "api",
        "author": "user",
        "type": "file",
        "etag": None,
        "last_status": "available",
        "last_status_time": CLOUD_TIME,
        "secrets_count": 0,
        "access_total_count": 0,
        "access_week_count": 0,
        "last_access_time": None,
        "active_offerings_count": 0,
        "virtual_group": None,
    }
    values.update(fields)
    return RemoteObjectDetails(**values)  # type: ignore[arg-type]


@fixture(name="local")
def fixture_local(tmp_path: Path) -> Path:
    """Local file"""

    path = tmp_path / "file.hdf5"
    path.write_bytes(CONTENT)
    return path


def details(local: Path, *objects: RemoteObjectDetails):
    """Cloud details of the local file"""

    return get_cloud_details(str(local), local.name, list(objects))


# -- Tests --------------------------------------------------------------------


def test_not_on_the_server(local: Path) -> None:
    """No match: not uploaded"""

    result = details(local, remote(name="other.hdf5"))

    assert result.status == FileCloudStatus.NOT_UPLOADED
    assert (result.id, result.upload_timestamp) == (None, None)


def test_deleted_objects_are_ignored(local: Path) -> None:
    """An object with the status ``deleted`` does not count"""

    result = details(local, remote(last_status="deleted"))

    assert result.status == FileCloudStatus.NOT_UPLOADED
    assert result.id is None


def test_local_file_not_newer_is_not_hashed(local: Path) -> None:
    """A local file that is not newer than the object is up to date, whatever
    its content is"""

    os.utime(local, (OLDER, OLDER))

    result = details(local, remote(etag="not the hash"))

    assert result.status == FileCloudStatus.UP_TO_DATE
    assert (result.id, result.upload_timestamp) == (1, CLOUD_TIME)


def test_newer_file_with_same_hash_is_up_to_date(local: Path) -> None:
    """A newer local file with the MD5 of the object as ETag is up to date"""

    os.utime(local, (NEWER, NEWER))

    result = details(
        local,
        remote(etag=hashlib.md5(CONTENT).hexdigest()),
    )

    assert result.status == FileCloudStatus.UP_TO_DATE


def test_newer_file_with_other_hash_is_outdated(local: Path) -> None:
    """A newer local file with another MD5 than the ETag is outdated"""

    os.utime(local, (NEWER, NEWER))

    result = details(local, remote(etag="0" * 32))

    assert result.status == FileCloudStatus.OUTDATED
    assert result.id == 1


def test_object_without_modification_time_is_never_older(
    local: Path,
) -> None:
    """Without ``s3_lastmodified`` the local file is not newer"""

    os.utime(local, (NEWER, NEWER))

    result = details(local, remote(s3_lastmodified=None, etag="0" * 32))

    assert result.status == FileCloudStatus.UP_TO_DATE
    assert result.upload_timestamp is None


@mark.parametrize(
    ("status", "expected"),
    [
        ("updating", FileCloudStatus.UPDATING),
        ("created", FileCloudStatus.CREATED),
        # Pinned: other states of Trident are "not uploaded" (with the ID)
        ("failed", FileCloudStatus.NOT_UPLOADED),
    ],
)
def test_states_of_the_server(
    local: Path, status: str, expected: FileCloudStatus
) -> None:
    """States of Trident that are not ``available``"""

    result = details(local, remote(last_status=status))

    assert result.status == expected
    assert (result.id, result.upload_timestamp) == (1, CLOUD_TIME)


def test_only_exact_names_match(local: Path) -> None:
    """Objects are matched by their exact name"""

    result = details(local, remote(name="FILE.hdf5"), remote(2, "file.hdf"))

    assert result.status == FileCloudStatus.NOT_UPLOADED


def test_several_matches_are_an_error(local: Path) -> None:
    """Two objects that are not deleted with the same name: error"""

    with raises(ValueError, match="Multiple non-deleted matches"):
        details(local, remote(1), remote(2))


def test_md5_is_read_in_chunks(tmp_path: Path) -> None:
    """Fixed (Q11): the same MD5 as before, without reading the whole file
    into memory at once"""

    from icoapi.scripts.cloud_scripts import file_md5

    path = tmp_path / "big.bin"
    content = os.urandom(5000)
    path.write_bytes(content)

    assert (
        file_md5(str(path), chunk_size=1024)
        == hashlib.md5(content).hexdigest()
    )
    assert file_md5(str(path)) == hashlib.md5(content).hexdigest()
