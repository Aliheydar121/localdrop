"""Test helpers for driving LocalDrop API flows."""

from __future__ import annotations

import hashlib
from pathlib import Path


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def create_incoming(client, files, packaged=False, archive_name=None):
    r = client.post("/api/client/transfers", json={
        "files": files,
        "packaged": packaged,
        "archive_name": archive_name,
    })
    assert r.status_code == 200, r.text
    return r.json()


def accept_incoming(env, job_id):
    r = env.host.post(f"/api/host/incoming/{job_id}/accept", headers=env.headers)
    assert r.status_code == 200, r.text


def upload_incoming_file(client, job_id, file_id, data: bytes, sha_override: str | None = None):
    r = client.post(f"/api/client/transfers/{job_id}/files/{file_id}", content=data)
    assert r.status_code == 200, r.text
    body = r.json()
    digest = sha_override if sha_override is not None else body["sha256"]
    r = client.post(
        f"/api/client/transfers/{job_id}/files/{file_id}/complete",
        json={"sha256": digest, "size": len(data)},
    )
    return r


def create_outgoing(env, recipient_ids, files, packaged=False, archive_name=None):
    r = env.host.post("/api/host/outgoing", json={
        "recipient_ids": recipient_ids,
        "files": files,
        "packaged": packaged,
        "archive_name": archive_name,
    }, headers=env.headers)
    assert r.status_code == 200, r.text
    return r.json()


def upload_outgoing_file(env, job_id, file_id, data: bytes):
    r = env.host.post(f"/api/host/outgoing/{job_id}/files/{file_id}", content=data, headers=env.headers)
    assert r.status_code == 200, r.text
    r = env.host.post(
        f"/api/host/outgoing/{job_id}/files/{file_id}/complete",
        json={"sha256": sha(data), "size": len(data)},
        headers=env.headers,
    )
    assert r.status_code == 200, r.text
    return r.json()


def prepare_offer(env, recipients, files: list[tuple[str, bytes]], packaged=False, archive_name=None):
    """Create an outgoing job, stage all files and return (job_id, finalize_response, rt_map)."""
    meta = [{"name": name, "size": len(data)} for name, data in files]
    created = create_outgoing(env, recipients, meta, packaged=packaged, archive_name=archive_name)
    job_id = created["job_id"]
    for item, (_, data) in zip(created["files"], files):
        upload_outgoing_file(env, job_id, item["id"], data)
    state = env.host_state()
    rts = [q for q in state["queue"] if q["kind"] == "download" and q["job_id"] == job_id]
    rt_by_recipient = {rt["recipient_id"]: rt for rt in rts}
    return job_id, rt_by_recipient


def find_incoming(env, job_id=None):
    items = [q for q in env.host_state()["queue"] if q["kind"] == "incoming"]
    if job_id is not None:
        items = [q for q in items if q["id"] == job_id]
    return items


def find_client_upload(client, job_id=None):
    items = [q for q in client.get("/api/state").json()["queue"] if q["kind"] == "upload"]
    if job_id is not None:
        items = [q for q in items if q["id"] == job_id]
    return items


def received_files(env) -> list[Path]:
    return sorted(p for p in env.store.received_dir.rglob("*") if p.is_file())
