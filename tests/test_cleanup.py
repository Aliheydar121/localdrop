"""Temporary-file lifecycle and janitor tests."""

from __future__ import annotations

import time
from pathlib import Path

from conftest import Env
from helpers import (
    accept_incoming,
    create_incoming,
    find_incoming,
    prepare_offer,
    received_files,
    upload_incoming_file,
)


def test_startup_cleans_stale_temp_but_keeps_received(env_factory, tmp_path):
    data_dir = tmp_path / "LocalDrop"
    stale_dir = data_dir / "temp" / "out_leftover"
    stale_dir.mkdir(parents=True)
    (stale_dir / "part.bin").write_bytes(b"stale")
    (data_dir / "temp" / "orphan.part").write_bytes(b"stale")
    received = data_dir / "Received" / "old"
    received.mkdir(parents=True)
    (received / "keep.txt").write_text("user data")

    env = env_factory(data_dir=data_dir)
    # Stale temporary files from an unexpected shutdown are gone immediately.
    assert list(env.store.temp_dir.iterdir()) == []
    assert not stale_dir.exists()
    # Received files are user data and are never cleaned automatically.
    assert (received / "keep.txt").read_text() == "user data"
    assert env.store.cleanup_status() == {"files": 0, "bytes": 0}


def test_cleanup_all_temp_on_shutdown_leaves_received(env: Env):
    c = env.pair_device("dev_shutdown_01", "Phone")
    data = b"completed data"
    created = create_incoming(c, [{"name": "done.txt", "size": len(data)}])
    accept_incoming(env, created["job_id"])
    assert upload_incoming_file(c, created["job_id"], "f0", data).status_code == 200
    saved = received_files(env)
    assert len(saved) == 1
    # Put an unrelated stale file into temp and run the shutdown cleanup.
    leftover = env.store.temp_dir / "leftover.part"
    leftover.write_bytes(b"x")
    env.store.cleanup_all_temp()
    assert list(env.store.temp_dir.iterdir()) == []
    assert saved[0].read_bytes() == data


def test_janitor_expires_unapproved_incoming_request_and_cleans_temp(env: Env):
    c = env.pair_device("dev_expire_0001", "Phone")
    created = create_incoming(c, [{"name": "waiting.bin", "size": 10}])
    job_id = created["job_id"]
    job = env.store.incoming[job_id]
    temp_dir = Path(job.temp_dir)
    assert temp_dir.exists()
    job.created_at -= 11 * 60
    env.store.janitor()
    assert job.status == "expired"
    assert "expired" in job.error.lower()
    assert job.cleaned is True
    env.store.cleanup.flush()
    assert not temp_dir.exists()
    item = find_incoming(env, job_id)[0]
    assert item["status"] == "expired"


def test_janitor_times_out_stalled_upload(env: Env):
    c = env.pair_device("dev_stall_00001", "Phone")
    created = create_incoming(c, [{"name": "stalled.bin", "size": 10}])
    job_id = created["job_id"]
    accept_incoming(env, job_id)
    job = env.store.incoming[job_id]
    temp_dir = Path(job.temp_dir)
    job.last_activity -= 11 * 60
    env.store.janitor()
    assert job.status == "failed"
    assert "timed out" in job.error.lower()
    env.store.cleanup.flush()
    assert not temp_dir.exists()


def test_janitor_does_not_touch_active_uploads_or_downloads(env: Env):
    c = env.pair_device("dev_active_0001", "Phone")
    created = create_incoming(c, [{"name": "live.bin", "size": 10}])
    job_id = created["job_id"]
    accept_incoming(env, job_id)
    job = env.store.incoming[job_id]
    env.store.begin_incoming_upload(job_id, "f0", "dev_active_0001")
    job.last_activity -= 60 * 60  # even with an old timestamp
    env.store.janitor()
    assert job.status == "uploading"
    assert job.active_upload is True
    assert Path(job.temp_dir).exists()
    assert not job.cleaned
    env.store.abort_incoming_upload(job_id, "f0")

    a = env.pair_device("dev_active_0002", "Phone 2")
    out_job, rts = prepare_offer(env, ["dev_active_0002"], [("live.bin", b"0123456789")])
    rt_id = rts["dev_active_0002"]["id"]
    a.post(f"/api/client/transfers/{rt_id}/accept")
    env.store.begin_download(rt_id, "f0", "dev_active_0002")
    rt = env.store.outgoing[out_job].recipients[rt_id]
    rt.last_activity -= 60 * 60
    env.store.janitor()
    assert rt.status == "downloading"
    assert rt.active_attempt is True
    assert Path(env.store.outgoing[out_job].temp_dir).exists()
    env.store.abort_download(rt_id, "f0")


def test_janitor_expires_unanswered_offers_and_cleans_staged_files(env: Env):
    a = env.pair_device("dev_offer_a_001", "Phone A")
    b = env.pair_device("dev_offer_b_001", "Phone B")
    job_id, rts = prepare_offer(env, ["dev_offer_a_001", "dev_offer_b_001"], [("x.bin", b"x" * 10)])
    job = env.store.outgoing[job_id]
    temp_dir = Path(job.temp_dir)
    for rt in job.recipients.values():
        rt.created_at -= 20 * 60
    env.store.janitor()
    for rt in job.recipients.values():
        assert rt.status == "expired"
        assert "did not respond" in rt.error.lower()
    assert job.status == "done"
    assert job.cleaned is True
    env.store.cleanup.flush()
    assert not temp_dir.exists()
    # The clients no longer see actionable offers.
    rt_ids = {rt["id"] for rt in rts.values()}
    for client in (a, b):
        items = [q for q in env.client_state(client)["queue"] if q["id"] in rt_ids]
        assert items and all(i["status"] == "expired" for i in items)


def test_janitor_expires_abandoned_interrupted_transfer(env: Env):
    a = env.pair_device("dev_abandon_001", "Phone")
    job_id, rts = prepare_offer(env, ["dev_abandon_001"], [("y.bin", b"y" * 10)])
    rt_id = rts["dev_abandon_001"]["id"]
    a.post(f"/api/client/transfers/{rt_id}/accept")
    env.store.begin_download(rt_id, "f0", "dev_abandon_001")
    env.store.abort_download(rt_id, "f0")
    rt = env.store.outgoing[job_id].recipients[rt_id]
    assert rt.status == "interrupted"
    rt.last_activity -= 3 * 60 * 60
    env.store.janitor()
    assert rt.status == "expired"
    job = env.store.outgoing[job_id]
    assert job.cleaned is True
    env.store.cleanup.flush()
    assert not Path(job.temp_dir).exists()
    # Retrying an expired/cleaned transfer fails cleanly.
    r = a.post(f"/api/client/transfers/{rt_id}/retry")
    assert r.status_code == 409


def test_janitor_staging_timeout_cleans_temp(env: Env):
    a = env.pair_device("dev_stage_to_01", "Phone")
    r = env.host.post("/api/host/outgoing", json={
        "recipient_ids": ["dev_stage_to_01"],
        "files": [{"name": "never.bin", "size": 100}],
        "packaged": False,
    }, headers=env.headers)
    job_id = r.json()["job_id"]
    job = env.store.outgoing[job_id]
    job.last_activity -= 11 * 60
    env.store.janitor()
    assert job.status == "failed"
    assert "timed out" in job.error.lower()
    env.store.cleanup.flush()
    assert not Path(job.temp_dir).exists()
    # The failed staging job is still visible to the host as an error.
    queue = env.host_state()["queue"]
    stage = [q for q in queue if q["kind"] == "stage" and q["id"] == job_id]
    assert stage and stage[0]["status"] == "failed"


def test_cleaning_one_job_does_not_affect_another(env: Env):
    a = env.pair_device("dev_multijob_1", "Phone")
    job1, rts1 = prepare_offer(env, ["dev_multijob_1"], [("one.bin", b"one")])
    job2, rts2 = prepare_offer(env, ["dev_multijob_1"], [("two.bin", b"two")])
    rt1 = rts1["dev_multijob_1"]["id"]
    rt2 = rts2["dev_multijob_1"]["id"]
    a.post(f"/api/client/transfers/{rt1}/accept")
    a.post(f"/api/client/transfers/{rt2}/accept")

    assert a.get(f"/api/download/{rt1}/f0").content == b"one"
    env.store.cleanup.flush()
    assert not Path(env.store.outgoing[job1].temp_dir).exists()
    # Second job is still intact and downloadable.
    assert Path(env.store.outgoing[job2].temp_dir).exists()
    assert not env.store.outgoing[job2].cleaned
    assert a.get(f"/api/download/{rt2}/f0").content == b"two"
    env.store.cleanup.flush()
    assert not Path(env.store.outgoing[job2].temp_dir).exists()


def test_rejected_devices_are_removed_after_retention(env: Env):
    c = env.make_client()
    c.post("/api/pair", json={"token": env.config.token})
    c.post("/api/client/hello", json={"name": "Rejected"}, headers={"X-Device-Id": "dev_rejected_001"})
    env.host.post("/api/host/devices/dev_rejected_001/reject", headers=env.headers)
    dev = env.store.devices["dev_rejected_001"]
    dev.created_at -= 11 * 60
    env.store.janitor()
    assert "dev_rejected_001" not in env.store.devices


def test_janitor_retains_terminal_metadata_for_a_while(env: Env):
    c = env.pair_device("dev_retain_0001", "Phone")
    created = create_incoming(c, [{"name": "a.txt", "size": 1}])
    accept_incoming(env, created["job_id"])
    upload_incoming_file(c, created["job_id"], "f0", b"a")
    job = env.store.incoming[created["job_id"]]
    assert job.status == "completed"
    # Still visible immediately after completion.
    env.store.janitor()
    assert created["job_id"] in env.store.incoming
    # Metadata is pruned after the retention window.
    job.updated_at -= 31 * 60
    env.store.janitor()
    assert created["job_id"] not in env.store.incoming
    assert len(received_files(env)) == 1
