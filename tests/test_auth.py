"""Authentication, pairing, approval and token lifetime tests."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from conftest import HOST_SECRET, TOKEN, Env


def test_unauthenticated_access_is_rejected(env: Env):
    r = env.host.get("/api/session")
    assert r.status_code == 200
    assert r.json()["role"] == "none"

    r = env.host.get("/api/state")
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "pair_required"

    assert env.host.get("/api/texts").status_code == 401
    assert env.host.post("/api/text", json={"text": "hi"}).status_code == 401
    assert env.host.post("/api/client/transfers", json={"files": []}).status_code == 401
    assert env.host.post("/api/host/shutdown").status_code == 403
    assert env.host.get("/api/host/qr.svg").status_code == 403


def test_host_auth_requires_secret_and_local_origin(env: Env):
    # Wrong secret is not authenticated; host-only endpoints reject it explicitly.
    r = env.host.get("/api/state", headers={"x-localdrop-host": "wrong"})
    assert r.status_code == 401
    r = env.host.get("/api/host/qr.svg", headers={"x-localdrop-host": "wrong"})
    assert r.status_code == 403

    # Correct secret works for local test client.
    r = env.host.get("/api/state", headers=env.headers)
    assert r.status_code == 200
    assert r.json()["role"] == "host"

    # Host launch link sets an HttpOnly cookie and redirects cleanly.
    fresh = env.make_client()
    r = fresh.get(f"/?host={env.config.host_secret}", follow_redirects=False)
    assert r.status_code == 303
    set_cookie = r.headers.get("set-cookie", "")
    assert "ld_host=" in set_cookie and "HttpOnly" in set_cookie
    r = fresh.get("/api/state")
    assert r.status_code == 200
    assert r.json()["role"] == "host"

    # Invalid host link is refused.
    r = fresh.get("/?host=not-the-secret", follow_redirects=False)
    assert r.status_code == 403


def test_host_auth_denied_for_non_local_clients(env_factory):
    # With restriction enabled and a non-local test client, even the host cookie is refused.
    e = env_factory(restrict_local_only=True, testing=False)
    r = e.host.get("/api/state", headers=e.headers)
    assert r.status_code == 403
    # And generally the middleware refuses non-local callers.
    r = e.host.get("/")
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "local_only"


def test_pair_token_validation_and_manual_pairing(env: Env):
    c = env.make_client()
    r = c.post("/api/pair", json={"token": "wrong-token"})
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "invalid_token"
    assert c.get("/api/state").status_code == 401

    r = c.post("/api/pair", json={"token": TOKEN})
    assert r.status_code == 200
    assert "ld_token=" in r.headers.get("set-cookie", "")

    # The token is valid but this browser is not registered yet (QR/manual link flow).
    r = c.get("/api/session")
    assert r.status_code == 200
    assert r.json()["role"] == "client"
    assert r.json()["device_status"] == "unregistered"

    # Token alone does not grant access: the device must register and be approved.
    r = c.get("/api/state")
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "device_unknown"

    r = c.post("/api/client/hello", json={"name": "Pixel 8"}, headers={"X-Device-Id": "dev_phone_0001"})
    assert r.status_code == 200
    info = r.json()
    assert info["status"] == "pending"
    assert info["device"]["name"] == "Pixel 8"
    assert "ld_device=dev_phone_0001" in r.headers.get("set-cookie", "")

    # Pending devices see a waiting state and cannot use approved endpoints.
    st = c.get("/api/state")
    assert st.status_code == 200
    assert st.json()["device_status"] == "pending"
    r = c.get("/api/texts")
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "approval_pending"
    assert c.post("/api/client/transfers", json={"files": [{"name": "a.txt", "size": 1}]}).status_code == 403

    # Host sees the pending request.
    host_state = env.host_state()
    pending = [d for d in host_state["devices"] if d["status"] == "pending"]
    assert len(pending) == 1 and pending[0]["id"] == "dev_phone_0001"
    assert len(host_state["incoming_requests"]) == 0

    # Approve -> device gets access.
    r = env.host.post("/api/host/devices/dev_phone_0001/approve", headers=env.headers)
    assert r.status_code == 200
    st = c.get("/api/state").json()
    assert st["device_status"] == "approved"
    assert c.get("/api/texts").status_code == 200


def test_qr_token_link_sets_cookie_and_redirects(env: Env):
    c = env.make_client()
    r = c.get(f"/?token={TOKEN}", follow_redirects=False)
    assert r.status_code == 303
    assert "ld_token=" in r.headers.get("set-cookie", "")
    # After the redirect the client can register.
    r = c.post("/api/client/hello", json={"name": "QR Phone"}, headers={"X-Device-Id": "dev_qr_000001"})
    assert r.status_code == 200
    assert r.json()["status"] == "pending"

    # Invalid token links do not set a cookie.
    c2 = env.make_client()
    r = c2.get("/?token=bogus", follow_redirects=False)
    assert r.status_code == 303
    assert "ld_token=" not in r.headers.get("set-cookie", "")
    assert "pair=invalid" in r.headers.get("location", "")


def test_device_rejection_and_retry(env: Env):
    c = env.make_client()
    c.post("/api/pair", json={"token": TOKEN})
    c.post("/api/client/hello", json={"name": "Tablet"}, headers={"X-Device-Id": "dev_tablet_0001"})
    r = env.host.post("/api/host/devices/dev_tablet_0001/reject", headers=env.headers)
    assert r.status_code == 200

    st = c.get("/api/state").json()
    assert st["device_status"] == "rejected"
    assert c.get("/api/texts").status_code == 403

    # A plain hello does not reset a rejection...
    r = c.post("/api/client/hello", json={"name": "Tablet"}, headers={"X-Device-Id": "dev_tablet_0001"})
    assert r.json()["status"] == "rejected"
    # ...but an explicit retry asks the host again.
    r = c.post("/api/client/hello", json={"name": "Tablet", "retry": True}, headers={"X-Device-Id": "dev_tablet_0001"})
    assert r.json()["status"] == "pending"
    env.host.post("/api/host/devices/dev_tablet_0001/approve", headers=env.headers)
    assert c.get("/api/state").json()["device_status"] == "approved"


def test_device_removal_disconnects_and_requires_approval_again(env: Env):
    c = env.pair_device("dev_remove_0001", "Temporary Phone")
    assert c.get("/api/state").json()["device_status"] == "approved"
    r = env.host.delete("/api/host/devices/dev_remove_0001", headers=env.headers)
    assert r.status_code == 200
    # Existing device cookie no longer maps to an approved device.
    r = c.get("/api/state")
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "device_unknown"
    # Re-registering creates a new pending request again.
    r = c.post("/api/client/hello", json={"name": "Temporary Phone"}, headers={"X-Device-Id": "dev_remove_0001"})
    assert r.json()["status"] == "pending"


def test_auth_is_required_for_all_client_and_host_actions(env: Env):
    client = env.pair_device("dev_role_000001", "Phone")
    # Approved client cannot use host actions.
    for method, path in [
        ("post", "/api/host/devices/dev_role_000001/approve"),
        ("post", "/api/host/incoming/in_x/accept"),
        ("post", "/api/host/outgoing"),
        ("get", "/api/host/log"),
        ("post", "/api/host/shutdown"),
        ("get", "/api/host/qr.svg"),
    ]:
        r = getattr(client, method)(path)
        assert r.status_code == 403, (path, r.status_code, r.text)
    # Host header (without cookie) cannot act as client.
    r = env.host.post("/api/client/transfers", json={"files": [{"name": "a", "size": 1}]}, headers=env.headers)
    assert r.status_code == 403


def test_new_session_token_invalidates_previous_credentials(env_factory):
    e1 = env_factory()
    client1 = e1.pair_device("dev_rotate_0001", "Phone")
    old_token = client1.cookies.get("ld_token")
    old_device = client1.cookies.get("ld_device")
    old_host = e1.config.host_secret
    assert old_token and old_device

    # Simulate an application restart: brand new secrets, new runtime.
    e2 = env_factory(token="brand-new-token-xyz", host_secret="brand-new-host-secret")
    c2 = e2.make_client()
    c2.cookies.set("ld_token", old_token)
    c2.cookies.set("ld_device", old_device)
    r = c2.get("/api/state")
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "pair_required"

    # Old host secret no longer works either.
    r = e2.host.get("/api/state", headers={"x-localdrop-host": old_host})
    assert r.status_code == 401
    r = e2.host.get("/api/host/qr.svg", headers={"x-localdrop-host": old_host})
    assert r.status_code == 403
    # The new token works.
    assert c2.post("/api/pair", json={"token": "brand-new-token-xyz"}).status_code == 200


def test_device_approval_validation_and_pending_limit(env_factory):
    e = env_factory()
    # Approving unknown / host devices fails cleanly.
    assert e.host.post("/api/host/devices/unknown_id/approve", headers=e.headers).status_code == 400
    assert e.host.post("/api/host/devices/host/approve", headers=e.headers).status_code == 400
    assert e.host.delete("/api/host/devices/host", headers=e.headers).status_code == 400
    # Pending limit.
    for i in range(20):
        c = e.make_client()
        c.post("/api/pair", json={"token": e.config.token})
        r = c.post("/api/client/hello", json={"name": f"Device {i}"}, headers={"X-Device-Id": f"dev_pending_{i:04d}"})
        assert r.status_code == 200
    c = e.make_client()
    c.post("/api/pair", json={"token": e.config.token})
    r = c.post("/api/client/hello", json={"name": "One too many"}, headers={"X-Device-Id": "dev_pending_9999"})
    assert r.status_code == 429
