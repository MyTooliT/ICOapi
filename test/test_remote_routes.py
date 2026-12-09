"""``/remote`` routes against real S3 servers in Docker

Part of Phase 4 of ``ICOtronic-Suite/docs/redesign/plans/REMOTE-TARGET.md``.
The servers are the ones of the ICOremote tests (``icoremote.testing``).
"""

# -- Imports ------------------------------------------------------------------

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import yaml
from httpx import ASGITransport
from icoremote.testing.s3_server import (
    ACCESS_KEY,
    SECRET_KEY,
    Server,
    docker_available,
    new_bucket,
    running_server,
)
from pytest import MonkeyPatch, fixture, skip

from icoapi.api import app
from icoapi.models.globals import TridentHandler
from icoapi.models.models import Feature
from icoapi.models.remote import RemoteHandler
from icoapi.scripts.remote import sync_record

# -- Fixtures -----------------------------------------------------------------


@fixture(scope="module", params=["rustfs", "garage"])
def server(request, tmp_path_factory) -> Iterator[Server]:
    """A real S3 server (two of the three of ICOremote are enough here)"""

    if not docker_available():
        skip("Docker is not available")
    with running_server(
        request.param, tmp_path_factory.mktemp(request.param)
    ) as running:
        yield running


@fixture(name="data")
def fixture_data(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    """Own data directory"""

    monkeypatch.setenv("ICOAPI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ICOAPI_REMOTE_TOKEN", raising=False)
    (tmp_path / "measurements").mkdir()
    return tmp_path


@fixture(name="api")
async def fixture_api(data: Path) -> AsyncIterator[httpx.AsyncClient]:
    """Client of the application (without startup: no CAN, no MQTT)"""

    del data
    sync_record.__globals__["_sync_record"].cache_clear()
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test/api/v1/"
    ) as client:
        yield client
    RemoteHandler.clear()
    TridentHandler.client = None
    TridentHandler.feature = Feature(enabled=False, healthy=False)


def connection(server: Server, bucket: str) -> dict[str, object]:
    """Body of ``PUT /remote/target``"""

    return {
        "endpoint": server.endpoint,
        "bucket": bucket,
        "region": server.region,
        "prefix": "recordings",
        "addressing": "path",
    }


@fixture(name="connected")
async def fixture_connected(
    api: httpx.AsyncClient, server: Server
) -> httpx.AsyncClient:
    """The target is set and has credentials"""

    bucket = new_bucket(server)
    response = await api.put("remote/target", json=connection(server, bucket))
    assert response.status_code == 200, response.text
    response = await api.put(
        "remote/credentials",
        json={"access_key_id": ACCESS_KEY, "secret_access_key": SECRET_KEY},
    )
    assert response.status_code == 200, response.text
    assert response.json()["healthy"] is True, response.json()
    return api


def write_file(data: Path, name: str, content: bytes = b"data") -> Path:
    """A file in the measurement folder"""

    path = data / "measurements" / name
    path.write_bytes(content)
    return path


# -- Tests: target and credentials --------------------------------------------


async def test_target_without_setup(api: httpx.AsyncClient) -> None:
    """Nothing is set up"""

    body = (await api.get("remote/target")).json()

    assert body["connector"] is None
    assert body["credentials"] == {"configured": False}
    assert body["enabled"] is False


async def test_invalid_target_is_refused(api: httpx.AsyncClient) -> None:
    """The configuration is validated"""

    response = await api.put("remote/target", json={"endpoint": "x"})

    assert response.status_code == 422


async def test_keys_do_not_go_into_the_target(
    api: httpx.AsyncClient, server: Server
) -> None:
    """The secret is only accepted by the credentials route"""

    body = {**connection(server, "b"), "secret_access_key": "x"}

    assert (await api.put("remote/target", json=body)).status_code == 422


async def test_secret_is_nowhere_in_the_files(
    connected: httpx.AsyncClient, data: Path
) -> None:
    """Neither the configuration nor the answer holds the secret"""

    shown = (await connected.get("remote/target")).text
    config = (data / "config" / "dataspace.yaml").read_text()

    assert SECRET_KEY not in shown
    assert SECRET_KEY not in config
    assert yaml.safe_load(config)["info"]["schema_version"] == "2.0.0"
    assert (data / "secrets").exists()
    assert oct((data / "secrets").stat().st_mode & 0o777) == "0o700"


async def test_token_guards_the_changing_routes(
    api: httpx.AsyncClient, server: Server, monkeypatch: MonkeyPatch
) -> None:
    """With ICOAPI_REMOTE_TOKEN the header is needed to change anything"""

    monkeypatch.setenv("ICOAPI_REMOTE_TOKEN", "secret-token")
    body = connection(server, "b")
    keys = {"access_key_id": "a", "secret_access_key": "b"}

    assert (await api.put("remote/target", json=body)).status_code == 403
    assert (await api.put("remote/credentials", json=keys)).status_code == 403
    assert (await api.delete("remote/credentials")).status_code == 403
    wrong = {"X-ICO-Remote-Token": "nope"}
    assert (
        await api.put("remote/target", json=body, headers=wrong)
    ).status_code == 403
    right = {"X-ICO-Remote-Token": "secret-token"}
    assert (
        await api.put("remote/target", json=body, headers=right)
    ).status_code == 200
    assert (await api.get("remote/target")).json()["token_required"] is True


async def test_connection_test(connected: httpx.AsyncClient) -> None:
    """The test says what the keys may do"""

    body = (await connected.post("remote/test")).json()

    assert body["can_list"] and body["can_read"] and body["can_write"]


async def test_wrong_secret_is_not_healthy(
    connected: httpx.AsyncClient,
) -> None:
    """Keys that the server does not accept"""

    response = await connected.put(
        "remote/credentials",
        json={"access_key_id": ACCESS_KEY, "secret_access_key": "wrong" * 8},
    )

    assert response.json()["healthy"] is False
    assert response.json()["error"]


# -- Tests: files -------------------------------------------------------------


async def test_upload_list_update(
    connected: httpx.AsyncClient, data: Path
) -> None:
    """Upload, see the status, change, update, change elsewhere"""

    path = write_file(data, "one.hdf5")

    def local_status(body: dict) -> str:
        return body["local"]["one.hdf5"]["status"]

    assert local_status((await connected.get("remote/files")).json()) == (
        "not_uploaded"
    )

    uploaded = await connected.post(
        "remote/upload", json={"filename": "one.hdf5"}
    )
    assert uploaded.status_code == 200, uploaded.text
    listing = (await connected.get("remote/files")).json()
    assert [o["name"] for o in listing["objects"]] == ["one.hdf5"]
    assert listing["objects"][0]["details"]["recording"] is not None
    assert local_status(listing) == "up_to_date"

    again = await connected.post(
        "remote/upload", json={"filename": "one.hdf5"}
    )
    assert again.status_code == 409

    path.write_bytes(b"changed")
    os.utime(path, None)
    assert local_status((await connected.get("remote/files")).json()) == (
        "outdated"
    )
    updated = await connected.post(
        "remote/update", json={"filename": "one.hdf5"}
    )
    assert updated.status_code == 200, updated.text
    assert local_status((await connected.get("remote/files")).json()) == (
        "up_to_date"
    )


async def test_update_refuses_a_changed_object(
    connected: httpx.AsyncClient, data: Path
) -> None:
    """Someone else replaced the object: 409, their version stays"""

    path = write_file(data, "two.hdf5")
    await connected.post("remote/upload", json={"filename": "two.hdf5"})
    store = RemoteHandler.store
    assert store is not None
    store.replace("two.hdf5", write_file(data, "other.bin", b"someone else"))
    path.write_bytes(b"mine")

    response = await connected.post(
        "remote/update", json={"filename": "two.hdf5"}
    )

    assert response.status_code == 409
    target = tmp_download(store, data)
    assert target.read_bytes() == b"someone else"


def tmp_download(store, data: Path) -> Path:
    """Download the object ``two.hdf5`` to a new file"""

    target = data / "downloaded.bin"
    store.download("two.hdf5", target)
    return target


async def test_file_names_cannot_leave_the_folder(
    connected: httpx.AsyncClient,
) -> None:
    """Only files of the measurement folder"""

    for name in ("../x", "/etc/passwd", ".hidden"):
        response = await connected.post(
            "remote/upload", json={"filename": name}
        )
        assert response.status_code == 400


async def test_no_target_is_a_conflict(api: httpx.AsyncClient) -> None:
    """Without a target the routes say so"""

    assert (await api.get("remote/files")).status_code == 409
    assert (await api.post("remote/test")).status_code == 409


async def test_uploaded_config_secret_moves_to_the_store(
    api: httpx.AsyncClient, server: Server, data: Path
) -> None:
    """A configuration file with keys (import) keeps no secret in the file"""

    bucket = new_bucket(server)
    section = {
        **connection(server, bucket),
        "connector": "s3",
        "enabled": True,
        "access_key_id": ACCESS_KEY,
        "secret_access_key": SECRET_KEY,
    }
    content = yaml.safe_dump(
        {
            "info": {
                "schema_name": "dataspace_schema",
                "schema_version": "2.0.0",
                "config_name": "x",
                "config_date": "2026-01-01T00:00:00+0000",
                "config_version": "1.0.0",
            },
            "connection": section,
        }
    )

    response = await api.post(
        "config/dataspace",
        files={"file": ("dataspace.yaml", content, "application/x-yaml")},
    )

    assert response.status_code == 200, response.text
    assert SECRET_KEY not in (data / "config" / "dataspace.yaml").read_text()
    assert (await api.get("remote/target")).json()["healthy"] is True


# -- Tests: download ----------------------------------------------------------


async def uploaded(
    api: httpx.AsyncClient, data: Path, name: str, content: bytes
) -> Path:
    """Upload a file and return its path"""

    path = write_file(data, name, content)
    assert (
        await api.post("remote/upload", json={"filename": name})
    ).status_code == 200
    return path


async def test_download_missing_file(
    connected: httpx.AsyncClient, data: Path
) -> None:
    """A file that is not local is downloaded and recorded"""

    path = await uploaded(connected, data, "a.hdf5", b"remote content")
    path.unlink()

    response = await connected.post(
        "remote/download", json={"filename": "a.hdf5"}
    )

    assert response.json()["status"] == "downloaded"
    assert path.read_bytes() == b"remote content"
    listing = (await connected.get("remote/files")).json()
    assert listing["local"]["a.hdf5"]["status"] == "up_to_date"


async def test_download_identical_asks_nothing(
    connected: httpx.AsyncClient, data: Path
) -> None:
    """Same content: no dialog, no write"""

    path = await uploaded(connected, data, "b.hdf5", b"same")
    before = path.stat().st_mtime_ns

    response = await connected.post(
        "remote/download", json={"filename": "b.hdf5"}
    )

    assert response.json() == {"status": "identical"}
    assert path.stat().st_mtime_ns == before


async def test_download_existing_asks_then_overwrites(
    connected: httpx.AsyncClient, data: Path
) -> None:
    """A different local file: 409 with both versions, then the choice"""

    path = await uploaded(connected, data, "c.hdf5", b"remote version")
    path.write_bytes(b"local edit!!")

    asked = await connected.post(
        "remote/download", json={"filename": "c.hdf5"}
    )

    assert asked.status_code == 409
    detail = asked.json()["detail"]
    assert detail["code"] == "exists"
    assert detail["local"]["size"] == len(b"local edit!!")
    assert detail["remote"]["size"] == len(b"remote version")
    assert detail["local"]["modified"] and detail["remote"]["modified"]
    assert path.read_bytes() == b"local edit!!"

    discard = await connected.post(
        "remote/download", json={"filename": "c.hdf5", "resolution": "discard"}
    )
    assert discard.json() == {"status": "discarded"}
    assert path.read_bytes() == b"local edit!!"

    overwrite = await connected.post(
        "remote/download",
        json={"filename": "c.hdf5", "resolution": "overwrite"},
    )
    assert overwrite.json()["status"] == "downloaded"
    assert path.read_bytes() == b"remote version"


async def test_download_unknown_or_bad_name(
    connected: httpx.AsyncClient,
) -> None:
    """404 for a missing object, 400 for a name outside the folder"""

    missing = await connected.post(
        "remote/download", json={"filename": "no.hdf5"}
    )
    outside = await connected.post(
        "remote/download", json={"filename": "../x"}
    )

    assert missing.status_code == 404
    assert outside.status_code == 400


# -- Tests: the file list with an S3 target -----------------------------------


async def test_file_list_has_the_s3_status(
    connected: httpx.AsyncClient, data: Path
) -> None:
    """GET /files answers the status of every file against the target"""

    path = write_file(data, "listed.hdf5", b"one")
    write_file(data, "other.hdf5", b"two")
    assert (
        await connected.post("remote/upload", json={"filename": "listed.hdf5"})
    ).status_code == 200

    body = (await connected.get("files")).json()
    cloud = {item["name"]: item["cloud"] for item in body["files"]}

    assert cloud["listed.hdf5"]["status"] == "up_to_date"
    assert cloud["listed.hdf5"]["upload_timestamp"]
    assert cloud["other.hdf5"]["status"] == "not_uploaded"
    path.write_bytes(b"changed")
    body = (await connected.get("files")).json()
    status = {i["name"]: i["cloud"]["status"] for i in body["files"]}
    assert status["listed.hdf5"] == "outdated"


async def test_cloud_routes_serve_an_s3_target(
    connected: httpx.AsyncClient, data: Path
) -> None:
    """The routes of the Files screen work with an S3 target"""

    path = write_file(data, "viacloud.hdf5", b"x")

    assert (
        await connected.post(
            "cloud/upload", json={"filename": "viacloud.hdf5"}
        )
    ).status_code == 200
    path.write_bytes(b"changed")
    updated = await connected.post(
        "cloud/update", json={"filename": "viacloud.hdf5", "file_id": None}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["status"] == "up_to_date"
    assert (await connected.post("cloud/authenticate")).status_code == 200
    listing = (await connected.get("files")).json()["files"]
    assert listing[0]["cloud"]["status"] == "up_to_date"


def test_missing_icoremote_is_explained() -> None:
    """ICOremote is not a PyPI dependency: without it the import says how to
    install it"""

    import subprocess
    import sys

    code = "import sys; sys.modules['icoremote'] = None; import icoapi"
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "ICOremote, which is not on PyPI" in result.stderr
    assert "git+https://github.com/MyTooliT/ICOremote.git" in result.stderr
