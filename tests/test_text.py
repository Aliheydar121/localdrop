"""Clipboard text sharing tests."""

from __future__ import annotations

from conftest import Env


def test_text_is_shared_between_host_and_approved_devices(env: Env):
    a = env.pair_device("dev_text_a_0001", "Phone A")
    b = env.pair_device("dev_text_b_0001", "Phone B")

    v0 = env.host_state()["texts_version"]
    r = a.post("/api/text", json={"text": "hello from phone\nsecond line <b>not html</b>"})
    assert r.status_code == 200
    msg = r.json()["message"]
    assert msg["sender_name"] == "Phone A"
    assert msg["text"] == "hello from phone\nsecond line <b>not html</b>"

    host_state = env.host_state()
    assert host_state["texts_version"] == v0 + 1
    host_texts = env.host.get("/api/texts", headers=env.headers).json()
    assert host_texts["version"] == host_state["texts_version"]
    assert len(host_texts["texts"]) == 1
    assert host_texts["texts"][0]["text"].startswith("hello from phone")

    # Other approved devices see the same clipboard feed.
    b_texts = b.get("/api/texts").json()
    assert [t["id"] for t in b_texts["texts"]] == [msg["id"]]

    # Host replies; all devices see it.
    r = env.host.post("/api/text", json={"text": "reply from host"}, headers=env.headers)
    assert r.status_code == 200
    assert r.json()["message"]["sender_name"] == env.store.host_device.name
    a_texts = a.get("/api/texts").json()
    assert [t["text"] for t in a_texts["texts"]] == ["hello from phone\nsecond line <b>not html</b>", "reply from host"]


def test_text_requires_approval_and_valid_content(env: Env):
    pending = env.pair_device("dev_text_pend_1", "Pending", approve=False)
    assert pending.post("/api/text", json={"text": "hi"}).status_code == 403
    assert pending.get("/api/texts").status_code == 403

    c = env.pair_device("dev_text_val_01", "Phone")
    assert c.post("/api/text", json={"text": ""}).status_code == 400
    assert c.post("/api/text", json={"text": "   \n  "}).status_code == 400
    assert c.post("/api/text", json={"text": 123}).status_code == 400
    r = c.post("/api/text", json={"text": "x" * 4001})
    assert r.status_code == 400
    assert "too long" in r.json()["detail"]["message"].lower()
    # Boundary length is accepted.
    r = c.post("/api/text", json={"text": "x" * 4000})
    assert r.status_code == 200
    # Unauthenticated callers cannot post.
    anon = env.make_client()
    assert anon.post("/api/text", json={"text": "anon"}).status_code == 401
    assert anon.get("/api/texts").status_code == 401


def test_text_history_is_bounded(env: Env):
    for i in range(105):
        env.store.add_text("host", "Host", f"message {i}")
    snap = env.store.texts_snapshot()
    assert len(snap["texts"]) <= 60
    assert snap["texts"][-1]["text"] == "message 104"
    host_texts = env.host.get("/api/texts", headers=env.headers).json()
    assert host_texts["texts"][-1]["text"] == "message 104"
    assert len(env.store.texts) == 100
