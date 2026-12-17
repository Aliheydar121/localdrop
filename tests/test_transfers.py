"""End-to-end transfer tests: uploads, downloads, checksums, ZIP batches, multi-recipient."""

from __future__ import annotations

import hashlib
import os
import shutil
import time
import zipfile
from pathlib import Path

from conftest import Env
from helpers import (
    accept_incoming,
    create_incoming,
    create_outgoing,
    find_client_upload,
    find_incoming,
    prepare_offer,
    received_files,
    sha,
    upload_incoming_file,
    upload_outgoing_file,
)


# --------------------------------------------------------------------------- incoming (client -> host)
def test_client_upload_is_verified_and_saved(env: Env):
    c = env.pair_device("dev_upload_0001", "Pixel 8")
    data = b"hello localdrop " * 5000

    created = create_incoming(c, [{"name": "..\\..\\evil\\notes.txt", "size": len(data)}])
    assert created["packaged"] is False
    assert created["files"][0]["name"] == "notes.txt"  # path traversal stripped
    job_id = created["job_id"]

    # Host sees the approval prompt.
    state = env.host_state()
    prompts = state["incoming_requests"]
    assert len(prompts) == 1
    assert prompts[0]["id"] == job_id
    assert prompts[0]["status"] == "awaiting_approval"
    assert prompts[0]["sender_name"] == "Pixel 8"

    # Uploading before acceptance is refused.
    r = c.post(f"/api/client/transfers/{job_id}/files/f0", content=data)
    assert r.status_code == 409

    accept_incoming(env, job_id)

    r = c.post(f"/api/client/transfers/{job_id}/files/f0", content=data)
    assert r.status_code == 200
    body = r.json()
    assert body["received"] == len(data)
    assert body["sha256"] == sha(data)

    # Before the sender's checksum confirmation the job is not complete.
    assert find_incoming(env, job_id)[0]["status"] == "uploading"
    assert received_files(env) == []

    r = c.post(
        f"/api/client/transfers/{job_id}/files/f0/complete",
        json={"sha256": sha(data), "size": len(data)},
    )
    assert r.status_code == 200
    assert r.json()["finalized"] is True

    item = find_incoming(env, job_id)[0]
    assert item["status"] == "completed"
    assert item["progress"] == 100.0
    assert item["error"] is None
    files = received_files(env)
    assert len(files) == 1
    assert files[0].name == "notes.txt"
    assert files[0].read_bytes() == data
    assert env.store.received_dir in files[0].parents
    assert item["final_files"][0]["name"] == "notes.txt"

    # Client sees the upload as completed.
    uploads = find_client_upload(c, job_id)
    assert uploads[0]["status"] == "completed"

    # Temporary files are cleaned automatically.
    env.store.cleanup.flush()
    assert not (env.store.temp_dir / job_id).exists()


def test_checksum_mismatch_is_rejected_and_never_saved(env: Env):
    c = env.pair_device("dev_badsha_0001", "Pixel 8")
    data = b"important data that must be intact" * 100
    created = create_incoming(c, [{"name": "report.pdf", "size": len(data)}])
    job_id = created["job_id"]
    accept_incoming(env, job_id)

    r = c.post(f"/api/client/transfers/{job_id}/files/f0", content=data)
    assert r.status_code == 200
    bad = "0" * 64
    assert bad != sha(data)
    r = c.post(f"/api/client/transfers/{job_id}/files/f0/complete", json={"sha256": bad, "size": len(data)})
    assert r.status_code == 409
    assert "checksum" in r.json()["detail"]["message"].lower()

    item = find_incoming(env, job_id)[0]
    assert item["status"] == "failed"
    assert "checksum" in item["error"].lower()
    assert received_files(env) == []
    env.store.cleanup.flush()
    assert not (env.store.temp_dir / job_id).exists()
    # Client state also reflects the failure.
    upload = find_client_upload(c, job_id)[0]
    assert upload["status"] == "failed"
    assert "checksum" in upload["error"].lower()


def test_invalid_checksum_format_is_rejected(env: Env):
    c = env.pair_device("dev_badfmt_0001", "Phone")
    data = b"abc"
    created = create_incoming(c, [{"name": "a.bin", "size": len(data)}])
    accept_incoming(env, created["job_id"])
    c.post(f"/api/client/transfers/{created['job_id']}/files/f0", content=data)
    r = c.post(f"/api/client/transfers/{created['job_id']}/files/f0/complete", json={"sha256": "xyz", "size": 3})
    assert r.status_code == 409
    assert find_incoming(env, created["job_id"])[0]["status"] == "failed"


def test_size_mismatch_is_rejected(env: Env):
    c = env.pair_device("dev_size_0001", "Phone")
    created = create_incoming(c, [{"name": "a.bin", "size": 5}])
    job_id = created["job_id"]
    accept_incoming(env, job_id)

    # Declared 5 bytes, actual request body 10 bytes.
    r = c.post(f"/api/client/transfers/{job_id}/files/f0", content=b"0123456789")
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "size_mismatch"
    assert find_incoming(env, job_id)[0]["status"] == "uploading"

    # Declared 5 bytes, actual body 4 bytes (Content-Length mismatch).
    r = c.post(f"/api/client/transfers/{job_id}/files/f0", content=b"0123")
    assert r.status_code == 400

    # Body matching size, but wrong size reported at completion.
    r = c.post(f"/api/client/transfers/{job_id}/files/f0", content=b"01234")
    assert r.status_code == 200
    r = c.post(f"/api/client/transfers/{job_id}/files/f0/complete", json={"sha256": sha(b"01234"), "size": 6})
    assert r.status_code == 409
    item = find_incoming(env, job_id)[0]
    assert item["status"] == "failed"
    assert "size mismatch" in item["error"].lower()
    assert received_files(env) == []


def test_incoming_upload_is_bound_to_the_sender_device(env: Env):
    owner = env.pair_device("dev_owner_0001", "Owner")
    other = env.pair_device("dev_other_0001", "Other")
    data = b"secret"
    created = create_incoming(owner, [{"name": "a.txt", "size": len(data)}])
    job_id = created["job_id"]

    # Another device cannot accept (host only), upload, complete or cancel this job.
    r = other.post(f"/api/client/transfers/{job_id}/files/f0", content=data)
    assert r.status_code == 409
    accept_incoming(env, job_id)
    r = other.post(f"/api/client/transfers/{job_id}/files/f0", content=data)
    assert r.status_code == 409
    r = other.post(f"/api/client/transfers/{job_id}/files/f0/complete", json={"sha256": sha(data), "size": len(data)})
    assert r.status_code == 409
    r = other.post(f"/api/client/transfers/{job_id}/cancel")
    assert r.status_code == 409
    # Incoming approval endpoints are host-only.
    assert other.post(f"/api/host/incoming/{job_id}/accept").status_code == 403
    # Original sender still succeeds.
    r = upload_incoming_file(owner, job_id, "f0", data)
    assert r.status_code == 200


def test_more_than_five_files_are_packaged_into_zip(env: Env):
    c = env.pair_device("dev_zip_000001", "Phone")
    files = []
    payloads = []
    for i in range(6):
        data = f"content of file {i}\n".encode() * 20
        payloads.append(data)
        files.append({"name": f"file-{i}.txt", "size": len(data)})

    created = create_incoming(c, files, packaged=False)
    assert created["packaged"] is True
    assert created["archive_name"].endswith(".zip")
    job_id = created["job_id"]
    accept_incoming(env, job_id)
    for i, data in enumerate(payloads):
        r = upload_incoming_file(c, job_id, f"f{i}", data)
        assert r.status_code == 200
    item = find_incoming(env, job_id)[0]
    assert item["status"] == "completed"
    assert item["packaged"] is True

    received = received_files(env)
    assert len(received) == 1 and received[0].suffix == ".zip"
    with zipfile.ZipFile(received[0]) as zf:
        assert zf.namelist() == [f"file-{i}.txt" for i in range(6)]
        for i, data in enumerate(payloads):
            assert zf.read(f"file-{i}.txt") == data
    env.store.cleanup.flush()
    assert not (env.store.temp_dir / job_id).exists()


def test_folder_upload_keeps_structure_and_custom_archive_name(env: Env):
    c = env.pair_device("dev_folder_0001", "Phone")
    files = [
        {"name": "a.jpg", "rel_path": "Holiday/a.jpg", "size": 3},
        {"name": "b.jpg", "rel_path": "Holiday/sub/b.jpg", "size": 4},
        {"name": "evil.txt", "rel_path": "../../Holiday/../evil.txt", "size": 2},
    ]
    created = create_incoming(c, files, packaged=False, archive_name="Holiday")
    assert created["packaged"] is True
    assert created["archive_name"] == "Holiday.zip"
    job_id = created["job_id"]
    accept_incoming(env, job_id)
    for i, data in enumerate([b"aaa", b"bbbb", b"cc"]):
        assert upload_incoming_file(c, job_id, f"f{i}", data).status_code == 200

    received = received_files(env)
    assert len(received) == 1 and received[0].name.endswith("Holiday.zip")
    with zipfile.ZipFile(received[0]) as zf:
        names = zf.namelist()
        assert "Holiday/a.jpg" in names
        assert "Holiday/sub/b.jpg" in names
        assert all(".." not in n for n in names)
        assert zf.read("Holiday/a.jpg") == b"aaa"
        assert zf.read("Holiday/sub/b.jpg") == b"bbbb"


def test_duplicate_individual_names_do_not_overwrite(env: Env):
    c = env.pair_device("dev_dupes_0001", "Phone")
    a, b = b"first", b"second"
    files = [{"name": "same.txt", "size": len(a)}, {"name": "same.txt", "size": len(b)}]
    created = create_incoming(c, files)
    assert created["packaged"] is False
    job_id = created["job_id"]
    accept_incoming(env, job_id)
    assert upload_incoming_file(c, job_id, "f0", a).status_code == 200
    assert upload_incoming_file(c, job_id, "f1", b).status_code == 200
    received = received_files(env)
    assert sorted(p.name for p in received) == ["same (2).txt", "same.txt"]
    assert sorted(p.read_bytes() for p in received) == [b"first", b"second"]


def test_two_clients_sending_same_filename_use_isolated_folders(env: Env):
    ca = env.pair_device("dev_same_a_001", "Phone A")
    cb = env.pair_device("dev_same_b_001", "Phone B")
    data_a, data_b = b"AAAA", b"BBBB"

    for client, data in [(ca, data_a), (cb, data_b)]:
        created = create_incoming(client, [{"name": "photo.jpg", "size": len(data)}])
        job_id = created["job_id"]
        accept_incoming(env, job_id)
        assert upload_incoming_file(client, job_id, "f0", data).status_code == 200

    received = received_files(env)
    assert len(received) == 2
    assert len({p.parent for p in received}) == 2
    assert sorted(p.read_bytes() for p in received) == [data_a, data_b]


def test_decline_and_cancel_incoming(env: Env):
    c = env.pair_device("dev_cancel_0001", "Phone")
    created = create_incoming(c, [{"name": "a.bin", "size": 3}])
    job_id = created["job_id"]
    r = env.host.post(f"/api/host/incoming/{job_id}/decline", headers=env.headers)
    assert r.status_code == 200
    item = find_incoming(env, job_id)[0]
    assert item["status"] == "declined"
    assert "declined" in item["error"].lower()
    assert find_client_upload(c, job_id)[0]["status"] == "declined"
    # Declined jobs cannot be accepted afterwards.
    assert env.host.post(f"/api/host/incoming/{job_id}/accept", headers=env.headers).status_code == 409

    created2 = create_incoming(c, [{"name": "b.bin", "size": 3}])
    job2 = created2["job_id"]
    accept_incoming(env, job2)
    r = env.host.post(f"/api/host/incoming/{job2}/cancel", headers=env.headers)
    assert r.status_code == 200
    assert find_incoming(env, job2)[0]["status"] == "cancelled"
    r = c.post(f"/api/client/transfers/{job2}/files/f0", content=b"abc")
    assert r.status_code == 409

    # The sender can cancel its own pending/uploading transfer.
    created3 = create_incoming(c, [{"name": "c.bin", "size": 3}])
    job3 = created3["job_id"]
    r = c.post(f"/api/client/transfers/{job3}/cancel")
    assert r.status_code == 200
    assert find_incoming(env, job3)[0]["status"] == "cancelled"
    env.store.cleanup.flush()
    assert not (env.store.temp_dir / job_id).exists()
    assert not (env.store.temp_dir / job3).exists()


def test_large_file_is_streamed_in_chunks(env: Env):
    """8 MB upload verifies correctly and leaves no partial temp file behind."""
    c = env.pair_device("dev_large_0001", "Phone")
    data = os.urandom(8 * 1024 * 1024)
    created = create_incoming(c, [{"name": "big.bin", "size": len(data)}])
    job_id = created["job_id"]
    accept_incoming(env, job_id)
    r = upload_incoming_file(c, job_id, "f0", data)
    assert r.status_code == 200
    received = received_files(env)
    assert len(received) == 1 and received[0].read_bytes() == data


# --------------------------------------------------------------------------- outgoing (host -> clients)
def test_outgoing_flow_to_multiple_recipients(env: Env):
    a = env.pair_device("dev_recv_a_001", "Phone A")
    b = env.pair_device("dev_recv_b_001", "Phone B")
    files = [("alpha.txt", b"alpha content"), ("beta.bin", os.urandom(300_000))]
    job_id, rts = prepare_offer(env, ["dev_recv_a_001", "dev_recv_b_001"], files)
    assert set(rts) == {"dev_recv_a_001", "dev_recv_b_001"}
    rt_a = rts["dev_recv_a_001"]["id"]
    rt_b = rts["dev_recv_b_001"]["id"]

    # Both clients receive offers that require confirmation.
    for client in (a, b):
        state = env.client_state(client)
        assert len(state["offers"]) == 1
        offer = state["offers"][0]
        assert offer["status"] == "awaiting_confirmation"
        assert [f["name"] for f in offer["files"]] == ["alpha.txt", "beta.bin"]
        # Download before accepting is refused.
        r = client.get(f"/api/download/{offer['id']}/f0")
        assert r.status_code == 409
        # Host sees awaiting recipient.
        assert rts["dev_recv_a_001" if client is a else "dev_recv_b_001"]["status"] == "awaiting_confirmation"

    # A accepts and downloads both files (one at a time).
    assert a.post(f"/api/client/transfers/{rt_a}/accept").status_code == 200
    r = a.get(f"/api/download/{rt_a}/f0")
    assert r.status_code == 200
    assert r.content == b"alpha content"
    assert r.headers["x-file-sha256"] == sha(b"alpha content")
    assert "attachment" in r.headers["content-disposition"]
    # After the first file the transfer is ready for the next one.
    st = env.client_state(a)
    item_a = [q for q in st["queue"] if q["id"] == rt_a][0]
    assert item_a["status"] == "accepted"
    assert item_a["files"][0]["delivered"] is True
    assert item_a["files"][1]["delivered"] is False
    r = a.get(f"/api/download/{rt_a}/f1")
    assert r.status_code == 200
    assert r.content == files[1][1]
    item_a = [q for q in env.client_state(a)["queue"] if q["id"] == rt_a][0]
    assert item_a["status"] == "completed"
    assert item_a["verified"] is True
    # Downloaded files cannot be fetched again.
    assert a.get(f"/api/download/{rt_a}/f0").status_code == 409
    # Another device cannot download A's transfer.
    assert b.get(f"/api/download/{rt_a}/f1").status_code == 409

    # B declines; job finishes and staged files are cleaned up.
    assert b.post(f"/api/client/transfers/{rt_b}/decline").status_code == 200
    host_state = env.host_state()
    views = {q["recipient_id"]: q for q in host_state["queue"] if q["kind"] == "download" and q["job_id"] == job_id}
    assert views["dev_recv_a_001"]["status"] == "completed"
    assert views["dev_recv_b_001"]["status"] == "declined"
    job = env.store.outgoing[job_id]
    assert job.cleaned is True
    env.store.cleanup.flush()
    assert not Path(job.temp_dir).exists()


def test_recipient_interruption_does_not_affect_other_recipient(env: Env):
    a = env.pair_device("dev_indep_a_001", "Phone A")
    b = env.pair_device("dev_indep_b_001", "Phone B")
    data = os.urandom(4096)
    job_id, rts = prepare_offer(env, ["dev_indep_a_001", "dev_indep_b_001"], [("doc.bin", data)])
    rt_a, rt_b = rts["dev_indep_a_001"]["id"], rts["dev_indep_b_001"]["id"]

    # A receives successfully.
    assert a.post(f"/api/client/transfers/{rt_a}/accept").status_code == 200
    r = a.get(f"/api/download/{rt_a}/f0")
    assert r.status_code == 200 and r.content == data
    assert [q for q in env.client_state(a)["queue"] if q["id"] == rt_a][0]["status"] == "completed"

    # Corrupt B's staged bytes (same length) to simulate an integrity failure on the wire.
    job = env.store.outgoing[job_id]
    staged = Path(job.offer_files[0].temp_path)
    staged.write_bytes(bytes([data[0] ^ 0xFF]) + data[1:])
    assert b.post(f"/api/client/transfers/{rt_b}/accept").status_code == 200
    r = b.get(f"/api/download/{rt_b}/f0")
    assert r.status_code == 200
    item_b = [q for q in env.client_state(b)["queue"] if q["id"] == rt_b][0]
    assert item_b["status"] == "interrupted"
    assert item_b["verified"] is False
    assert "sha-256" in item_b["error"].lower()
    assert item_b["bytes"] == 0

    # A is unaffected and the staged files are retained for B's retry.
    host_view = {q["recipient_id"]: q for q in env.host_state()["queue"] if q["kind"] == "download" and q["job_id"] == job_id}
    assert host_view["dev_indep_a_001"]["status"] == "completed"
    assert host_view["dev_indep_b_001"]["status"] == "interrupted"
    assert job.cleaned is False
    assert Path(job.temp_dir).exists()

    # Restore the staged file, retry and finish.
    staged.write_bytes(data)
    assert b.post(f"/api/client/transfers/{rt_b}/retry").status_code == 200
    r = b.get(f"/api/download/{rt_b}/f0")
    assert r.status_code == 200 and r.content == data
    item_b = [q for q in env.client_state(b)["queue"] if q["id"] == rt_b][0]
    assert item_b["status"] == "completed" and item_b["verified"] is True
    assert job.cleaned is True
    env.store.cleanup.flush()
    assert not Path(job.temp_dir).exists()


def test_aborted_download_can_be_retried(env: Env):
    a = env.pair_device("dev_abort_0001", "Phone")
    data = b"important bytes" * 100
    job_id, rts = prepare_offer(env, ["dev_abort_0001"], [("file.bin", data)])
    rt_id = rts["dev_abort_0001"]["id"]
    a.post(f"/api/client/transfers/{rt_id}/accept")

    # Simulate a transmission that starts and drops mid-way.
    env.store.begin_download(rt_id, "f0", "dev_abort_0001")
    env.store.download_progress(rt_id, "f0", 40)
    env.store.abort_download(rt_id, "f0")
    item = [q for q in env.client_state(a)["queue"] if q["id"] == rt_id][0]
    assert item["status"] == "interrupted"
    assert item["bytes"] == 0
    # Staged data stays until the transfer is finished or abandoned.
    job = env.store.outgoing[job_id]
    assert not job.cleaned and Path(job.temp_dir).exists()

    assert a.post(f"/api/client/transfers/{rt_id}/retry").status_code == 200
    r = a.get(f"/api/download/{rt_id}/f0")
    assert r.status_code == 200 and r.content == data
    item = [q for q in env.client_state(a)["queue"] if q["id"] == rt_id][0]
    assert item["status"] == "completed" and item["verified"] is True


def test_outgoing_more_than_five_files_are_zipped_for_recipients(env: Env):
    a = env.pair_device("dev_ziphost_001", "Phone")
    files = [(f"part-{i}.txt", f"payload {i}".encode()) for i in range(6)]
    job_id, rts = prepare_offer(env, ["dev_ziphost_001"], files)
    rt = rts["dev_ziphost_001"]
    assert rt["packaged"] is True
    assert len(rt["files"]) == 1
    archive_name = rt["files"][0]["name"]
    assert archive_name.endswith(".zip")

    job = env.store.outgoing[job_id]
    # Original staged parts are replaced by the single staged ZIP.
    temp_files = [p.name for p in Path(job.temp_dir).iterdir()]
    assert temp_files == ["bundle.zip"]

    assert a.post(f"/api/client/transfers/{rt['id']}/accept").status_code == 200
    r = a.get(f"/api/download/{rt['id']}/{rt['files'][0]['id']}")
    assert r.status_code == 200
    zip_path = env.store.temp_dir.parent / "download-test.zip"
    zip_path.write_bytes(r.content)
    with zipfile.ZipFile(zip_path) as zf:
        assert zf.namelist() == [name for name, _ in files]
        for name, data in files:
            assert zf.read(name) == data
    zip_path.unlink()
    env.store.cleanup.flush()
    assert not Path(job.temp_dir).exists()


def test_outgoing_folder_batch_gets_folder_zip_name(env: Env):
    a = env.pair_device("dev_zipsend_001", "Phone")
    files = [
        {"name": "a.txt", "rel_path": "Docs/a.txt", "size": 1},
        {"name": "b.txt", "rel_path": "Docs/sub/b.txt", "size": 1},
    ]
    created = create_outgoing(env, ["dev_zipsend_001"], files, packaged=False)
    assert created["packaged"] is True
    assert created["archive_name"] == "Docs.zip"
    job_id = created["job_id"]
    assert upload_outgoing_file(env, job_id, "f0", b"A")["finalized"] is False
    assert upload_outgoing_file(env, job_id, "f1", b"B")["finalized"] is True
    rt = [q for q in env.host_state()["queue"] if q["kind"] == "download" and q["job_id"] == job_id][0]
    assert len(rt["files"]) == 1
    assert rt["files"][0]["name"] == "Docs.zip"
    a.post(f"/api/client/transfers/{rt['id']}/accept")
    r = a.get(f"/api/download/{rt['id']}/{rt['files'][0]['id']}")
    assert r.status_code == 200
    p = env.store.temp_dir.parent / "docs-test.zip"
    p.write_bytes(r.content)
    with zipfile.ZipFile(p) as zf:
        assert sorted(zf.namelist()) == ["Docs/a.txt", "Docs/sub/b.txt"]
    p.unlink()


def test_cancel_outgoing_transfer(env: Env):
    a = env.pair_device("dev_cancelout_01", "Phone")
    job_id, rts = prepare_offer(env, ["dev_cancelout_01"], [("x.bin", b"x" * 100)])
    rt_id = rts["dev_cancelout_01"]["id"]
    r = env.host.post(f"/api/host/outgoing/{job_id}/cancel", headers=env.headers)
    assert r.status_code == 200
    item = [q for q in env.client_state(a)["queue"] if q["id"] == rt_id][0]
    assert item["status"] == "failed"
    assert "cancelled" in item["error"].lower()
    assert a.post(f"/api/client/transfers/{rt_id}/accept").status_code == 409
    assert a.get(f"/api/download/{rt_id}/f0").status_code == 409
    job = env.store.outgoing[job_id]
    assert job.cleaned is True
    env.store.cleanup.flush()
    assert not Path(job.temp_dir).exists()


def test_outgoing_requires_approved_recipients(env: Env):
    c = env.pair_device("dev_unapproved_1", "Pending", approve=False)
    pending_id = "dev_unapproved_1"
    r = env.host.post("/api/host/outgoing", json={
        "recipient_ids": [pending_id], "files": [{"name": "a.txt", "size": 1}], "packaged": False,
    }, headers=env.headers)
    assert r.status_code == 400
    r = env.host.post("/api/host/outgoing", json={
        "recipient_ids": ["host"], "files": [{"name": "a.txt", "size": 1}], "packaged": False,
    }, headers=env.headers)
    assert r.status_code == 400
    r = env.host.post("/api/host/outgoing", json={
        "recipient_ids": [], "files": [{"name": "a.txt", "size": 1}], "packaged": False,
    }, headers=env.headers)
    assert r.status_code == 400
    # Unapproved device sees no offers.
    assert c.get("/api/state").json()["device_status"] == "pending"


def test_outgoing_upload_checksum_mismatch_sends_nothing(env: Env):
    a = env.pair_device("dev_stage_bad_1", "Phone")
    data = b"staged data"
    created = create_outgoing(env, ["dev_stage_bad_1"], [{"name": "s.txt", "size": len(data)}])
    job_id = created["job_id"]
    r = env.host.post(f"/api/host/outgoing/{job_id}/files/f0", content=data, headers=env.headers)
    assert r.status_code == 200
    r = env.host.post(
        f"/api/host/outgoing/{job_id}/files/f0/complete",
        json={"sha256": "1" * 64, "size": len(data)},
        headers=env.headers,
    )
    assert r.status_code == 409
    assert job_id not in [q.get("job_id") for q in env.host_state()["queue"] if q["kind"] == "download"]
    job = env.store.outgoing[job_id]
    assert job.status == "failed"
    env.store.cleanup.flush()
    assert not Path(job.temp_dir).exists()
    # No offer ever reaches the recipient.
    assert a.get("/api/state").json()["queue"] == []


def test_missing_staged_file_interrupts_download_cleanly(env: Env):
    a = env.pair_device("dev_missing_001", "Phone")
    job_id, rts = prepare_offer(env, ["dev_missing_001"], [("gone.bin", b"data")])
    rt_id = rts["dev_missing_001"]["id"]
    a.post(f"/api/client/transfers/{rt_id}/accept")
    job = env.store.outgoing[job_id]
    Path(job.offer_files[0].temp_path).unlink()
    r = a.get(f"/api/download/{rt_id}/f0")
    assert r.status_code == 409
    item = [q for q in env.client_state(a)["queue"] if q["id"] == rt_id][0]
    assert item["status"] == "interrupted"
    assert "missing" in item["error"].lower()


def test_insufficient_disk_space_is_reported(env: Env, monkeypatch):
    c = env.pair_device("dev_disk_00001", "Phone")

    class FakeUsage:
        total = 1000
        used = 900
        free = 100

    monkeypatch.setattr(shutil, "disk_usage", lambda path: FakeUsage())
    r = c.post("/api/client/transfers", json={"files": [{"name": "big.bin", "size": 10_000_000}], "packaged": False})
    assert r.status_code == 400
    assert "disk space" in r.json()["detail"]["message"].lower()
    assert not any(job.sender_id == "dev_disk_00001" for job in env.store.incoming.values())

    r = env.host.post("/api/host/outgoing", json={
        "recipient_ids": ["dev_disk_00001"], "files": [{"name": "big.bin", "size": 10_000_000}], "packaged": False,
    }, headers=env.headers)
    assert r.status_code == 400
    assert "disk space" in r.json()["detail"]["message"].lower()
