"""Shared pytest fixtures for LocalDrop backend tests."""

from __future__ import annotations

import logging
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from localdrop.app import Runtime, create_app  # noqa: E402
from localdrop.config import Config  # noqa: E402

HOST_SECRET = "test-host-secret-0123456789"
TOKEN = "test-pair-token-abc123"


class Env:
    def __init__(self, host: TestClient, runtime: Runtime, app, config: Config) -> None:
        self.host = host
        self.runtime = runtime
        self.app = app
        self.config = config
        self.store = runtime.store
        self.headers = {"x-localdrop-host": config.host_secret}
        self._clients: list[TestClient] = []

    def make_client(self) -> TestClient:
        client = TestClient(self.app)
        self._clients.append(client)
        return client

    def pair_device(self, device_id: str, name: str = "Test Device", approve: bool = True, ua: str | None = None) -> TestClient:
        client = self.make_client()
        r = client.post("/api/pair", json={"token": self.config.token})
        assert r.status_code == 200, r.text
        headers = {"X-Device-Id": device_id}
        if ua:
            headers["User-Agent"] = ua
        r = client.post("/api/client/hello", json={"name": name}, headers=headers)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "pending"
        if approve:
            r = self.host.post(f"/api/host/devices/{device_id}/approve", headers=self.headers)
            assert r.status_code == 200, r.text
        return client

    def host_state(self) -> dict:
        r = self.host.get("/api/state", headers=self.headers)
        assert r.status_code == 200, r.text
        return r.json()

    def client_state(self, client: TestClient) -> dict:
        r = client.get("/api/state")
        assert r.status_code == 200, r.text
        return r.json()

    def close(self) -> None:
        for client in self._clients:
            try:
                client.close()
            except Exception:
                pass


@pytest.fixture
def env_factory(tmp_path):
    created: list[Env] = []

    def _make(**overrides) -> Env:
        data_dir = overrides.pop("data_dir", tmp_path / "LocalDrop")
        log_path = overrides.pop("log_path", tmp_path / "logs" / "localdrop.log")
        kwargs = dict(
            port=8765,
            host_secret=HOST_SECRET,
            token=TOKEN,
            data_dir=data_dir,
            static_dir=ROOT / "src" / "localdrop" / "static",
            log_path=log_path,
            enable_shutdown=False,
            presence_shutdown=False,
            restrict_local_only=False,
            monitor=False,
            testing=True,
        )
        kwargs.update(overrides)
        cfg = Config(**kwargs)
        logger = logging.getLogger("localdrop.test." + uuid.uuid4().hex[:8])
        logger.handlers = []
        logger.propagate = False
        runtime = Runtime(cfg, logger)
        app = create_app(cfg, runtime)
        host = TestClient(app)
        host.__enter__()
        env = Env(host, runtime, app, cfg)
        created.append(env)
        return env

    yield _make
    for env in created:
        try:
            env.host.__exit__(None, None, None)
        except Exception:
            pass
        env.close()


@pytest.fixture
def env(env_factory):
    return env_factory()
