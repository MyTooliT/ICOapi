"""Tests for the optional access control and the data directory setting"""

# -- Imports ------------------------------------------------------------------

from pathlib import Path
from typing import Any

from pytest import MonkeyPatch, mark

from icoapi.scripts.file_handling import get_application_dir
from icoapi.utils.logging_setup import get_default_log_path
from icoapi.utils.security import (
    AccessSettings,
    host_allowed,
    origin_allowed,
    refusal,
)

# -- Functions ----------------------------------------------------------------


def scope(
    method: str = "GET",
    path: str = "/api/v1/state",
    headers: dict[str, str] | None = None,
    query: str = "",
    kind: str = "http",
) -> dict:
    """ASGI scope of a request"""

    return {
        "type": kind,
        "method": method,
        "path": path,
        "query_string": query.encode(),
        "headers": [
            (k.encode(), v.encode())
            for k, v in {
                "host": "127.0.0.1:1",
                **{k.lower(): v for k, v in (headers or {}).items()},
            }.items()
        ],
    }


def settings(**environment: str) -> AccessSettings:
    """Settings made from the given variables"""

    import os

    old = dict(os.environ)
    try:
        for key in list(os.environ):
            if key.startswith("ICOAPI_") and key != "ICOAPI_CAN_AUTOCONNECT":
                del os.environ[key]
        os.environ.update(environment)
        return AccessSettings.from_environment()
    finally:
        os.environ.clear()
        os.environ.update(old)


# -- Classes ------------------------------------------------------------------


class TestSettings:
    """Defaults and parsing"""

    def test_everything_is_off_by_default(self) -> None:
        assert not settings().active
        assert refusal(scope(), settings()) is None

    def test_values(self) -> None:
        found = settings(
            ICOAPI_TOKEN=" secret ",
            ICOAPI_ALLOWED_HOSTS="127.0.0.1, LocalHost",
            ICOAPI_CHECK_ORIGIN="1",
        )
        assert found.token == "secret"
        assert found.hosts == ("127.0.0.1", "localhost")
        assert found.check_origin


class TestToken:
    """The bearer token"""

    def test_required_and_checked(self) -> None:
        guard = settings(ICOAPI_TOKEN="secret")
        missing = refusal(scope(), guard)
        assert missing is not None and missing[0] == 401
        assert missing[2] == {"WWW-Authenticate": "Bearer"}
        wrong = refusal(scope(headers={"Authorization": "Bearer x"}), guard)
        assert wrong is not None and wrong[0] == 401
        other = refusal(
            scope(headers={"Authorization": "Basic secret"}), guard
        )
        assert other is not None and other[0] == 401
        assert (
            refusal(scope(headers={"Authorization": "Bearer secret"}), guard)
            is None
        )

    def test_query_token_only_for_links_and_websockets(self) -> None:
        guard = settings(ICOAPI_TOKEN="secret")
        assert refusal(scope(query="access_token=secret"), guard) is None
        assert (
            refusal(
                scope(kind="websocket", query="access_token=secret"), guard
            )
            is None
        )
        post = refusal(
            scope(method="POST", query="access_token=secret"), guard
        )
        assert post is not None and post[0] == 401

    def test_header_wins_over_query(self) -> None:
        guard = settings(ICOAPI_TOKEN="secret")
        found = refusal(
            scope(
                headers={"Authorization": "Bearer x"},
                query="access_token=secret",
            ),
            guard,
        )
        assert found is not None

    def test_health_and_preflight_stay_open(self) -> None:
        guard = settings(ICOAPI_TOKEN="secret")
        assert refusal(scope(path="/api/v1/health"), guard) is None
        assert refusal(scope(method="OPTIONS"), guard) is None
        assert refusal(scope(method="POST", path="/api/v1/health"), guard)

    def test_websocket_without_token_is_refused(self) -> None:
        guard = settings(ICOAPI_TOKEN="secret")
        assert refusal(scope(kind="websocket"), guard) is not None


class TestHostAndOrigin:
    """DNS rebinding and cross site requests"""

    @mark.parametrize(
        ("host", "allowed", "result"),
        [
            ("127.0.0.1:33215", ["127.0.0.1"], True),
            ("localhost", ["127.0.0.1"], False),
            ("127.0.0.1:33215", ["127.0.0.1:33215"], True),
            ("127.0.0.1:1", ["127.0.0.1:33215"], False),
            ("[::1]:5", ["[::1]"], True),
            ("evil.example", ["*"], True),
            ("EVIL.example", ["127.0.0.1"], False),
        ],
    )
    def test_host_allowed(self, host, allowed, result) -> None:
        assert host_allowed(host, allowed) is result

    def test_foreign_host_is_refused(self) -> None:
        guard = settings(ICOAPI_ALLOWED_HOSTS="127.0.0.1")
        assert refusal(scope(), guard) is None
        found = refusal(scope(headers={"Host": "evil.example"}), guard)
        assert found is not None and found[0] == 400

    def test_origin_of_a_changing_request(self, monkeypatch) -> None:
        monkeypatch.setenv("VITE_API_ORIGINS", "tauri://localhost")
        guard = settings(ICOAPI_CHECK_ORIGIN="1")
        post: dict[str, Any] = {"method": "POST"}
        assert (
            refusal(
                scope(**post, headers={"Origin": "tauri://localhost"}), guard
            )
            is None
        )
        foreign = refusal(
            scope(**post, headers={"Origin": "https://evil.example"}), guard
        )
        assert foreign is not None and foreign[0] == 403
        assert refusal(scope(**post), guard) is None
        assert (
            refusal(
                scope(**post, headers={"Origin": "http://127.0.0.1:1"}), guard
            )
            is None
        )
        # reading is not changing
        assert (
            refusal(scope(headers={"Origin": "https://evil.example"}), guard)
            is None
        )

    def test_websocket_origin(self, monkeypatch) -> None:
        monkeypatch.setenv("VITE_API_ORIGINS", "tauri://localhost")
        guard = settings(ICOAPI_CHECK_ORIGIN="1")
        found = refusal(
            scope(
                kind="websocket", headers={"Origin": "https://evil.example"}
            ),
            guard,
        )
        assert found is not None and found[0] == 403

    def test_origin_allowed(self) -> None:
        assert origin_allowed("http://a:1/", "x", ["http://a:1"])
        assert not origin_allowed("http://b", "x", ["http://a:1"])


class TestMiddleware:
    """The guard on the real application"""

    @mark.anyio
    async def test_open_without_settings(self, http) -> None:
        assert (await http.get("health")).json() == {"status": "ok"}

    @mark.anyio
    async def test_token(self, http, monkeypatch: MonkeyPatch) -> None:
        monkeypatch.setenv("ICOAPI_TOKEN", "secret")
        assert (await http.get("health")).status_code == 200
        refused = await http.get("state")
        assert refused.status_code == 401
        assert refused.headers["www-authenticate"] == "Bearer"
        assert "token" in refused.json()["detail"]
        # CORS headers on the refusal: a page can read it
        cors = await http.get(
            "state", headers={"Origin": "http://localhost:5173"}
        )
        assert cors.status_code == 401
        assert (
            cors.headers["access-control-allow-origin"]
            == "http://localhost:5173"
        )

    @mark.anyio
    async def test_host_and_origin(
        self, http, monkeypatch: MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ICOAPI_ALLOWED_HOSTS", "127.0.0.1")
        assert (await http.get("health")).status_code == 400
        monkeypatch.setenv("ICOAPI_ALLOWED_HOSTS", "test")
        monkeypatch.setenv("ICOAPI_CHECK_ORIGIN", "1")
        assert (await http.get("health")).status_code == 200
        foreign = await http.post(
            "reset-can", headers={"Origin": "https://evil.example"}
        )
        assert foreign.status_code == 403


class TestDataDirectory:
    """``ICOAPI_DATA_DIR``"""

    def test_default_is_the_user_data_directory(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ICOAPI_DATA_DIR", raising=False)
        monkeypatch.setenv("VITE_APPLICATION_FOLDER", "Something")
        assert Path(get_application_dir()).name == "Something"

    def test_data_dir_is_used_as_is(
        self, monkeypatch: MonkeyPatch, tmp_path: Path
    ) -> None:
        target = tmp_path / "a" / "b"
        monkeypatch.setenv("ICOAPI_DATA_DIR", str(target))
        monkeypatch.setenv("VITE_APPLICATION_FOLDER", "Ignored")
        assert get_application_dir() == str(target)

    def test_logs_go_below_it(
        self, monkeypatch: MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("ICOAPI_DATA_DIR", str(tmp_path))
        path = Path(get_default_log_path())
        assert path.parent == tmp_path / "logs"
        assert path.parent.is_dir()
