"""Golden tests for the Trident connection of the cloud routes

Phase 0 of ``ICOtronic-Suite/docs/redesign/plans/REMOTE-TARGET.md``: these
tests freeze what happens when ICOapi talks to Trident. Every test records

- ``trident``: what the (fake) Trident server and the presigned storage URL
  received: method, path, headers and body of every request, in order. This
  is the **interface to Trident**. It must stay the same when the code moves
  into ``icoremote``.
- ``api``: what ICOapi answered (or raised). This is the ICOapi side. Quirks
  marked ``pinned`` below describe current behavior that the plan fixes in
  Phase 10; the ``api`` part of those goldens changes then, the ``trident``
  part does not.

The golden files are in ``test/golden/trident``. Write them anew with
``UPDATE_GOLDEN=1 uv run pytest test/test_trident_golden.py`` and review the
diff: a change of a ``trident`` part is a change of the Trident interface.
"""

# -- Imports ------------------------------------------------------------------

import asyncio
import json
import logging
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import tables
import yaml
from icoremote.testing.fake_trident import BASE_PATH, FakeTrident
from pytest import fixture

from icoapi.models.globals import TridentHandler, setup_trident
from icoapi.models.models import Feature

# -- Constants ----------------------------------------------------------------

GOLDEN_DIRECTORY = Path(__file__).parent / "golden" / "trident"

PRE_METADATA = {
    "version": "1.0",
    "profile": "profile_a",
    "parameters": {"tool": "T-100", "operator": "Test"},
}
POST_METADATA = {"version": "1.0", "parameters": {"wear": "low"}}

# -- Helpers ------------------------------------------------------------------


@dataclass
class Environment:
    """Data directory and fake Trident server of one test"""

    directory: Path
    fake: FakeTrident

    @property
    def config_directory(self) -> Path:
        """Folder of ``dataspace.yaml``"""

        return self.directory / "config"

    @property
    def measurement_directory(self) -> Path:
        """Folder of the measurement files"""

        return self.directory / "measurements"

    def dataspace(self, **connection: Any) -> dict[str, Any]:
        """Content of ``dataspace.yaml``"""

        values: dict[str, Any] = {
            "enabled": True,
            "connector": "trident",
            "protocol": "http",
            "domain": self.fake.domain,
            "base_path": BASE_PATH,
            "username": "user",
            "password": "secret",
            "bucket": "common",
            "manage_assets_path": "manage",
            "virtual_group_root": "root",
        }
        values.update(connection)
        return {
            "info": {
                "schema_name": "dataspace_schema",
                "schema_version": "1.0.0",
                "config_name": "Test",
                "config_date": "2026-01-01T00:00:00+0000",
                "config_version": "1.0.0",
            },
            "connection": values,
        }

    def write_config(self, **connection: Any) -> None:
        """Write ``dataspace.yaml``"""

        (self.config_directory / "dataspace.yaml").write_text(
            yaml.safe_dump(self.dataspace(**connection)), encoding="utf-8"
        )

    def measurement(self, name: str = "measurement.hdf5") -> Path:
        """Create a measurement file in the old format with metadata and
        pictures"""

        path = self.measurement_directory / name
        dtype = np.dtype(
            [
                ("counter", np.uint32),
                ("timestamp", np.float64),
                ("first", np.float32),
            ]
        )
        with tables.open_file(str(path), mode="w") as file:
            table = file.create_table("/", "acceleration", dtype)
            row = table.row
            row["counter"] = 1
            row["timestamp"] = 1.5
            row["first"] = 2.5
            row.append()
            table.flush()
            table.attrs.pre_metadata = json.dumps(PRE_METADATA)
            table.attrs.post_metadata = json.dumps(POST_METADATA)
            file.create_array(
                "/",
                "pre__tool_pictures",
                np.array([b"aGVsbG8=", b"d29ybGQ="]),
            )
            file.create_array("/", "post__wear_pictures", np.array([b"YWJj"]))
        return path


def remote_object(identifier: int, name: str, **fields: Any) -> dict[str, Any]:
    """Object as ``GET /management/files`` lists it"""

    values: dict[str, Any] = {
        "id": identifier,
        "bucket": "common",
        "objectname": name,
        "name": name,
        "description": None,
        "metadata": {},
        "created_at": "2026-01-01T00:00:00Z",
        "s3_lastmodified": "2026-01-01T00:00:00Z",
        "s3_size": 7,
        "origin": "api",
        "author": "user",
        "type": "file",
        "etag": None,
        "last_status": "available",
        "last_status_time": "2026-01-01T00:00:00Z",
        "secrets_count": 0,
        "access_total_count": 0,
        "access_week_count": 0,
        "last_access_time": None,
        "active_offerings_count": 0,
        "virtual_group": None,
    }
    values.update(fields)
    return values


def check_golden(name: str, api: Any, fake: FakeTrident, *files: Path) -> None:
    """Compare the recorded behavior with the golden file ``name``

    ``files`` are the files that are uploaded: their (changing) content is
    recorded as a placeholder.
    """

    recorded = {
        "api": json.loads(json.dumps(api).replace(fake.domain, "<domain>")),
        "trident": fake.transcript(files),
    }
    path = GOLDEN_DIRECTORY / f"{name}.json"
    text = json.dumps(recorded, indent=2, sort_keys=True) + "\n"
    if os.environ.get("UPDATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return
    assert path.exists(), f"Missing {path}; run with UPDATE_GOLDEN=1"
    expected = json.loads(path.read_text(encoding="utf-8"))
    assert recorded == json.loads(text)
    assert recorded["trident"] == expected["trident"], "Trident interface"
    assert recorded["api"] == expected["api"], "ICOapi answer"


def feature_state() -> dict[str, Any]:
    """State of the cloud feature as the API reports it"""

    feature: Feature = TridentHandler.feature
    return {
        "enabled": feature.enabled,
        "healthy": feature.healthy,
        "manage_url": feature.manage_url,
        "client": TridentHandler.client is not None,
    }


def answer(response: httpx.Response) -> dict[str, Any]:
    """Status and JSON body of a response"""

    try:
        body: Any = response.json()
    except ValueError:
        body = response.text
    return {"status": response.status_code, "body": body}


async def call(
    function: Callable[[], Any],
) -> dict[str, Any]:
    """Result of a call to the API: the answer or the exception it raised"""

    try:
        return answer(await function())
    except Exception as error:  # pylint: disable=broad-exception-caught
        # The module is only part of the name for the HTTP exceptions of
        # the standard library and of FastAPI (they differ, but have the same
        # name). The module of the other exceptions may change when the code
        # moves.
        module = type(error).__module__
        prefix = (
            f"{module}."
            if module.split(".")[0] in {"http", "fastapi", "starlette"}
            else ""
        )
        return {"raised": f"{prefix}{type(error).__qualname__}"}


# -- Fixtures -----------------------------------------------------------------


@fixture(name="env")
def fixture_env(tmp_path: Path, monkeypatch) -> Iterator[Environment]:
    """Own data directory and a running fake Trident server"""

    monkeypatch.setenv("ICOAPI_DATA_DIR", str(tmp_path))
    (tmp_path / "config").mkdir()
    (tmp_path / "measurements").mkdir()
    fake = FakeTrident()
    fake.start()
    environment = Environment(tmp_path, fake)
    environment.write_config()
    yield environment
    fake.stop()
    TridentHandler.client = None
    TridentHandler.feature = Feature(enabled=False, healthy=False)


@fixture(name="connected")
async def fixture_connected(env: Environment) -> Environment:
    """Environment after the setup at startup (one login, then forgotten)"""

    await setup_trident()
    env.fake.requests.clear()
    return env


# -- Setup at startup ---------------------------------------------------------


async def test_setup_logs_in(env: Environment) -> None:
    """The setup logs in once and enables the feature"""

    await setup_trident()

    check_golden("setup_logs_in", feature_state(), env.fake)


async def test_setup_wrong_credentials(env: Environment) -> None:
    """A failed login leaves the feature enabled, but not healthy"""

    env.fake.login_status = 401

    await setup_trident()

    check_golden("setup_wrong_credentials", feature_state(), env.fake)


async def test_setup_unreachable_host(env: Environment) -> None:
    """A host that does not answer leaves the feature enabled, but unhealthy"""

    env.write_config(domain="127.0.0.1:1")

    await setup_trident()

    check_golden("setup_unreachable_host", feature_state(), env.fake)


async def test_setup_disabled(env: Environment) -> None:
    """A disabled connection sends nothing"""

    env.write_config(enabled=False)

    await setup_trident()

    check_golden("setup_disabled", feature_state(), env.fake)


# -- Listing ------------------------------------------------------------------


async def test_list_files(connected: Environment, http) -> None:
    """Listing refreshes the tokens first. Only the first page is read
    (pinned: the plan keeps this for Trident)"""

    connected.fake.list_payload = {
        "files": [remote_object(1, "a.hdf5"), remote_object(2, "b.hdf5")],
        "total": 5,
        "page": 1,
        "size": 2,
    }

    api = await call(lambda: http.get("cloud"))

    check_golden("list_files", api, connected.fake)


async def test_list_files_after_expired_token(
    connected: Environment, http
) -> None:
    """A 401 refreshes again and repeats the request"""

    connected.fake.reject_authorized = 1
    connected.fake.list_payload = {
        "files": [remote_object(1, "a.hdf5")],
        "total": 1,
        "page": 1,
        "size": 1,
    }

    api = await call(lambda: http.get("cloud"))

    check_golden("list_files_after_expired_token", api, connected.fake)


async def test_list_files_refresh_fails(connected: Environment, http) -> None:
    """If the refresh fails, a new session logs in again"""

    connected.fake.refresh_status = 401

    api = await call(lambda: http.get("cloud"))

    check_golden("list_files_refresh_fails", api, connected.fake)


async def test_list_files_server_error(connected: Environment, http) -> None:
    """A server error of Trident is a 502"""

    connected.fake.list_status = 500

    api = await call(lambda: http.get("cloud"))

    check_golden("list_files_server_error", api, connected.fake)


async def test_list_files_without_client(env: Environment, http) -> None:
    """Without a connection the list is empty and the setup runs"""

    env.write_config(enabled=False)

    api = await call(lambda: http.get("cloud"))

    check_golden("list_files_without_client", api, env.fake)


# -- Upload -------------------------------------------------------------------


async def test_upload(connected: Environment, http) -> None:
    """Register the file with its metadata, then PUT it to the presigned URL"""

    path = connected.measurement()

    api = await call(
        lambda: http.post("cloud/upload", json={"filename": path.name})
    )

    check_golden("upload", api, connected.fake, path)
    stored = connected.fake.stored["/s3/measurement.hdf5"]
    assert stored == path.read_bytes()


async def test_upload_without_virtual_group_root(
    env: Environment, http
) -> None:
    """Without ``virtual_group_root`` no virtual group is sent"""

    env.write_config(virtual_group_root=None)
    await setup_trident()
    env.fake.requests.clear()
    path = env.measurement()

    api = await call(
        lambda: http.post("cloud/upload", json={"filename": path.name})
    )

    check_golden("upload_without_virtual_group_root", api, env.fake, path)


async def test_upload_rejected_by_trident(
    connected: Environment, http
) -> None:
    """A rejected registration (for example a duplicate) is a 500"""

    connected.fake.register_status = 409
    path = connected.measurement()

    api = await call(
        lambda: http.post("cloud/upload", json={"filename": path.name})
    )

    check_golden("upload_rejected_by_trident", api, connected.fake, path)


async def test_upload_put_fails(connected: Environment, http) -> None:
    """Fixed (Q1): a failed PUT to the presigned URL is answered with 502"""

    connected.fake.put_status = 500
    path = connected.measurement()

    api = await call(
        lambda: http.post("cloud/upload", json={"filename": path.name})
    )

    check_golden("upload_put_fails", api, connected.fake, path)


async def test_upload_without_client(env: Environment, http) -> None:
    """Fixed (Q3): without a connection the answer is 503 and nothing is
    uploaded"""

    env.write_config(enabled=False)
    path = env.measurement()

    api = await call(
        lambda: http.post("cloud/upload", json={"filename": path.name})
    )

    check_golden("upload_without_client", api, env.fake)


async def test_upload_logs_presigned_url(
    connected: Environment, http, caplog
) -> None:
    """Fixed (Q7): the presigned URL is logged without its query string (a
    credential)"""

    path = connected.measurement()

    with caplog.at_level(logging.INFO):
        await http.post("cloud/upload", json={"filename": path.name})

    logged = [m for m in caplog.messages if "presigned URL for upload" in m]
    assert logged
    assert all("signature=x" not in message for message in logged)


# -- Update -------------------------------------------------------------------


async def test_update(connected: Environment, http) -> None:
    """Ask for the upload URL of the file ID, then PUT the file"""

    path = connected.measurement()

    api = await call(
        lambda: http.post(
            "cloud/update", json={"file_id": 7, "filename": path.name}
        )
    )

    check_golden("update", api, connected.fake, path)
    assert connected.fake.stored["/s3/file-7"] == path.read_bytes()


async def test_update_without_id(connected: Environment, http) -> None:
    """Without an ID the answer is 400 and Trident gets nothing"""

    path = connected.measurement()

    api = await call(
        lambda: http.post(
            "cloud/update", json={"file_id": None, "filename": path.name}
        )
    )

    check_golden("update_without_id", api, connected.fake, path)


async def test_update_put_fails(connected: Environment, http) -> None:
    """Fixed (Q2): a failed PUT of an update is answered with 502"""

    connected.fake.put_status = 500
    path = connected.measurement()

    api = await call(
        lambda: http.post(
            "cloud/update", json={"file_id": 7, "filename": path.name}
        )
    )

    check_golden("update_put_fails", api, connected.fake, path)


async def test_update_upload_url_fails(connected: Environment, http) -> None:
    """Fixed (Q8): an error of Trident while asking for the upload URL is
    answered with 500 (it was not handled by the route)"""

    connected.fake.upload_url_status = 500
    path = connected.measurement()

    api = await call(
        lambda: http.post(
            "cloud/update", json={"file_id": 7, "filename": path.name}
        )
    )

    check_golden("update_upload_url_fails", api, connected.fake, path)


async def test_update_without_presigned_url(
    connected: Environment, http
) -> None:
    """A answer without presigned URL is a 500"""

    connected.fake.upload_url_payload = {"presignedUrl": ""}
    path = connected.measurement()

    api = await call(
        lambda: http.post(
            "cloud/update", json={"file_id": 7, "filename": path.name}
        )
    )

    check_golden("update_without_presigned_url", api, connected.fake, path)


# -- Authentication -----------------------------------------------------------


async def test_authenticate(connected: Environment, http) -> None:
    """Reconnect: the old client is revoked, the setup logs in, and the old
    client logs in again"""

    api = await call(lambda: http.post("cloud/authenticate"))

    check_golden("authenticate", api, connected.fake)
    assert feature_state()["healthy"] is True


async def test_authenticate_wrong_credentials(
    connected: Environment, http
) -> None:
    """Fixed (Q8): a failed login of the old client is answered with 502"""

    connected.fake.login_status = 401

    api = await call(lambda: http.post("cloud/authenticate"))

    check_golden("authenticate_wrong_credentials", api, connected.fake)


async def test_authenticate_without_client(env: Environment, http) -> None:
    """Without a client the setup runs"""

    api = await call(lambda: http.post("cloud/authenticate"))

    check_golden("authenticate_without_client", api, env.fake)


# -- Configuration upload -----------------------------------------------------


async def test_config_upload_sets_up_connection(
    env: Environment, http
) -> None:
    """Uploading ``dataspace.yaml`` sets up the connection (one login)"""

    content = yaml.safe_dump(env.dataspace()).encode("utf-8")

    api = await call(
        lambda: http.post(
            "config/dataspace",
            files={"file": ("dataspace.yaml", content, "application/yaml")},
        )
    )

    check_golden("config_upload", api, env.fake)
    assert feature_state()["healthy"] is True


# -- Status of the files ------------------------------------------------------


async def test_file_list_with_cloud_status(
    connected: Environment, http
) -> None:
    """The list of local files asks Trident for its objects (refresh, list)
    and compares them with the files"""

    uploaded = connected.measurement("uploaded.hdf5")
    connected.measurement("local_only.hdf5")
    os.utime(uploaded, (1735689600, 1735689600))
    connected.fake.list_payload = {
        "files": [
            remote_object(
                3,
                "uploaded.hdf5",
                s3_lastmodified="2025-02-01T00:00:00Z",
                last_status="available",
            )
        ],
        "total": 1,
        "page": 1,
        "size": 1,
    }

    response = await http.get("files")
    api = answer(response)
    api["body"] = {
        file["name"]: file["cloud"] for file in api["body"]["files"]
    }

    check_golden("file_list_with_cloud_status", api, connected.fake)


# -- The event loop ------------------------------------------------------------


async def test_upload_does_not_block_the_event_loop(
    connected: Environment, http
) -> None:
    """Fixed (Q4): while the file is sent to Trident, other requests are
    answered (the same requests are sent to Trident, see the goldens)"""

    connected.fake.put_delay = 1.0
    path = connected.measurement()
    started = time.monotonic()

    upload = asyncio.create_task(
        http.post("cloud/upload", json={"filename": path.name})
    )
    await asyncio.sleep(0.2)
    await http.get("health")
    answered_after = time.monotonic() - started
    response = await upload

    assert response.status_code == 200
    assert time.monotonic() - started >= 1.0
    # With a blocked loop the answer only comes after the upload (1 s)
    assert answered_after < 0.8
