"""Server shutdown lifecycle tests."""

from __future__ import annotations

import time

from conftest import Env


def test_explicit_shutdown_endpoint_requests_clean_shutdown(env_factory):
    e = env_factory(enable_shutdown=True)
    called: list[str] = []
    e.runtime.on_shutdown = lambda: called.append("stop")
    r = e.host.post("/api/host/shutdown", headers=e.headers)
    assert r.status_code == 200
    deadline = time.time() + 4
    while time.time() < deadline and not called:
        time.sleep(0.05)
    assert called == ["stop"]
    assert e.runtime.shutdown_requested is True


def test_shutdown_endpoint_requires_host(env_factory):
    e = env_factory(enable_shutdown=True)
    client = e.pair_device("dev_shutdown_01", "Phone")
    r = client.post("/api/host/shutdown")
    assert r.status_code == 403
    assert e.runtime.shutdown_requested is False


def test_presence_monitor_shuts_down_when_host_page_is_gone(env_factory):
    e = env_factory(enable_shutdown=True, presence_shutdown=True)
    called: list[str] = []
    e.runtime.on_shutdown = lambda: called.append("stop")
    # Simulate the host page having been connected and then all presence streams dropping.
    e.runtime.host_presence_seen = True
    e.runtime.host_presence_count = 0
    e.runtime.last_presence_drop = time.monotonic() - 10
    deadline = time.time() + 6
    while time.time() < deadline and not called:
        time.sleep(0.1)
    assert called == ["stop"]
    assert e.runtime.shutdown_requested is True


def test_presence_shutdown_disabled_keeps_server_running(env_factory):
    e = env_factory(enable_shutdown=True, presence_shutdown=False)
    called: list[str] = []
    e.runtime.on_shutdown = lambda: called.append("stop")
    e.runtime.host_presence_seen = True
    e.runtime.host_presence_count = 0
    e.runtime.last_presence_drop = time.monotonic() - 10
    time.sleep(1.6)
    assert called == []
    assert e.runtime.shutdown_requested is False
