"""In-memory state and transfer engine for LocalDrop.

All mutable state is guarded by a single re-entrant lock. Blocking file I/O
(streaming uploads/downloads) happens outside the lock; only short bookkeeping
sections are locked so polling stays responsive during large transfers.
"""

from __future__ import annotations

import os
import queue
import re
import secrets
import shutil
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__, network
from .security import (
    TransferError,
    build_zip,
    check_disk_space,
    choose_archive_name,
    format_size,
    is_valid_sha256,
    sanitize_filename,
    sanitize_rel_path,
    sha256_file,
    unique_arcname,
)

HOST_ID = "host"
DEVICE_ONLINE_SECONDS = 6.0
MAX_FILES_PER_BATCH = 2000
MAX_TEXT_LENGTH = 4000
MAX_TEXT_HISTORY = 100
MAX_PENDING_DEVICES = 20
INCOMING_APPROVAL_TTL = 10 * 60
INCOMING_UPLOAD_TTL = 10 * 60
STAGING_TTL = 10 * 60
RT_CONFIRM_TTL = 15 * 60
RT_STALL_TTL = 5 * 60
RT_ABANDONED_TTL = 2 * 60 * 60
META_RETENTION = 30 * 60
REJECTED_RETENTION = 10 * 60

TERMINAL_RT = {"completed", "declined", "expired", "failed"}
INCOMING_TERMINAL = {"completed", "declined", "cancelled", "failed", "expired"}

_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class SpeedTracker:
    """Rolling-window transfer speed estimator."""

    def __init__(self) -> None:
        self.samples: deque[tuple[float, int]] = deque()
        self.speed: float = 0.0

    def reset(self) -> None:
        self.samples.clear()
        self.speed = 0.0

    def update(self, bytes_done: int) -> None:
        now = time.monotonic()
        if self.samples and bytes_done < self.samples[-1][1]:
            self.samples.clear()
        self.samples.append((now, bytes_done))
        while len(self.samples) > 2 and now - self.samples[0][0] > 4.0:
            self.samples.popleft()
        if len(self.samples) >= 2:
            dt = self.samples[-1][0] - self.samples[0][0]
            db = self.samples[-1][1] - self.samples[0][1]
            if dt >= 0.35 and db >= 0:
                self.speed = db / dt


class CleanupWorker:
    """Deletes abandoned/complete temp directories off the request path."""

    def __init__(self, logger) -> None:
        self.log = logger
        self._q: queue.Queue[str] = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def submit(self, path: str) -> None:
        if not path:
            return
        self._q.put(path)
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="localdrop-cleanup", daemon=True)
                self._thread.start()

    def _run(self) -> None:
        while True:
            try:
                path = self._q.get(timeout=0.3)
            except queue.Empty:
                with self._lock:
                    if self._q.empty():
                        self._thread = None
                        return
                continue
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                    if os.path.exists(path):
                        self.log.warning("Temp cleanup could not fully remove %s", path)
                elif os.path.exists(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            finally:
                self._q.task_done()

    def flush(self, timeout: float = 15.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._q.unfinished_tasks == 0:
                with self._lock:
                    t = self._thread
                if t is None or not t.is_alive():
                    return
            time.sleep(0.01)


def parse_user_agent(ua: str) -> tuple[str, str]:
    ua_l = (ua or "").lower()
    if "android" in ua_l:
        platform = "Android"
    elif "iphone" in ua_l or "ipad" in ua_l or "ipod" in ua_l:
        platform = "iOS"
    elif "windows" in ua_l:
        platform = "Windows"
    elif "mac os" in ua_l or "macintosh" in ua_l:
        platform = "macOS"
    elif "linux" in ua_l:
        platform = "Linux"
    else:
        platform = "Device"

    if "edg/" in ua_l or "edga/" in ua_l or "edgios/" in ua_l:
        browser = "Edge"
    elif "opr/" in ua_l or "opera" in ua_l:
        browser = "Opera"
    elif "samsungbrowser" in ua_l:
        browser = "Samsung Internet"
    elif "chrome/" in ua_l or "crios/" in ua_l:
        browser = "Chrome"
    elif "firefox/" in ua_l or "fxios/" in ua_l:
        browser = "Firefox"
    elif "safari/" in ua_l:
        browser = "Safari"
    else:
        browser = "Browser"
    return platform, browser


def default_device_name(ua: str) -> str:
    platform, browser = parse_user_agent(ua)
    return f"{platform} · {browser}"


def clean_device_name(name: object, ua: str) -> str:
    if isinstance(name, str):
        cleaned = "".join(ch for ch in name if ch.isprintable()).strip()
        cleaned = " ".join(cleaned.split())[:40].strip()
        if cleaned:
            return cleaned
    return default_device_name(ua)


def clean_text(value: object, limit: int = 300) -> str:
    if not isinstance(value, str):
        value = str(value or "")
    value = "".join(ch for ch in value if ch.isprintable() or ch in "\n\t")
    return value[:limit]


@dataclass
class Device:
    id: str
    name: str
    role: str  # host | client
    platform: str
    browser: str
    status: str  # approved | pending | rejected
    ip: str
    user_agent: str
    created_at: float
    last_seen: float
    approved_at: float | None = None


@dataclass
class FileRec:
    id: str
    name: str
    rel_path: str
    size: int
    temp_path: str
    received: int = 0
    sha256: str | None = None
    verified: bool = False
    error: str | None = None


@dataclass
class IncomingJob:
    id: str
    sender_id: str
    sender_name: str
    files: list[FileRec]
    temp_dir: str
    packaged: bool
    archive_name: str
    total_size: int
    status: str = "awaiting_approval"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_activity: float = field(default_factory=time.time)
    error: str | None = None
    final_dir: str | None = None
    final_paths: list[str] = field(default_factory=list)
    speed: SpeedTracker = field(default_factory=SpeedTracker)
    active_upload: bool = False
    cleaned: bool = False
    accepted_at: float | None = None

    def progress_bytes(self) -> int:
        return sum(f.size if f.verified else f.received for f in self.files)


@dataclass
class RTFileState:
    delivered: bool = False
    verified: bool = False
    bytes: int = 0
    sha256_sent: str | None = None
    error: str | None = None


@dataclass
class RecipientTransfer:
    id: str
    job_id: str
    recipient_id: str
    recipient_name: str
    files: dict[str, RTFileState] = field(default_factory=dict)
    status: str = "awaiting_confirmation"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_activity: float = field(default_factory=time.time)
    accepted_at: float | None = None
    current_file_id: str | None = None
    active_attempt: bool = False
    error: str | None = None
    verified: bool = False
    speed: SpeedTracker = field(default_factory=SpeedTracker)

    def progress_bytes(self) -> int:
        return sum(fs.bytes for fs in self.files.values())


@dataclass
class OutgoingJob:
    id: str
    recipient_ids: list[str]
    temp_dir: str
    packaged: bool
    archive_name: str
    files: list[FileRec]
    declared_total: int
    status: str = "staging"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_activity: float = field(default_factory=time.time)
    error: str | None = None
    offer_files: list[FileRec] = field(default_factory=list)
    total_size: int = 0
    recipients: dict[str, RecipientTransfer] = field(default_factory=dict)
    speed: SpeedTracker = field(default_factory=SpeedTracker)
    active_upload: bool = False
    cleaned: bool = False

    def staging_progress_bytes(self) -> int:
        return sum(f.size if f.verified else f.received for f in self.files)


class Store:
    def __init__(self, config, logger) -> None:
        self.config = config
        self.log = logger
        self.data_dir = Path(config.data_dir)
        self.temp_dir = self.data_dir / "temp"
        self.received_dir = self.data_dir / "Received"
        self.log_dir = self.data_dir / "logs"
        self.lock = threading.RLock()
        self.cleanup = CleanupWorker(logger)
        self.hostname = socket.gethostname() or "Windows PC"
        now = time.time()
        self.host_device = Device(
            id=HOST_ID,
            name=f"{self.hostname} (Host)",
            role="host",
            platform="Windows",
            browser="Host",
            status="approved",
            ip="127.0.0.1",
            user_agent="LocalDrop host",
            created_at=now,
            last_seen=now,
            approved_at=now,
        )
        self.devices: dict[str, Device] = {HOST_ID: self.host_device}
        self.incoming: dict[str, IncomingJob] = {}
        self.outgoing: dict[str, OutgoingJob] = {}
        self.texts: list[dict] = []
        self.texts_version: int = 0
        self.errors: deque[dict] = deque(maxlen=80)
        self.interfaces: list[dict] = []
        self.primary_ip: str | None = None
        self.network_changed_at: float | None = None
        self.started_at = now

        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.received_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.cleanup_stale_temp()

    # ------------------------------------------------------------------ logging
    def log_event(self, level: str, message: str, source: str = "server") -> None:
        message = clean_text(message, 500)
        lvl = level.lower()
        if lvl == "info":
            self.log.info("[%s] %s", source, message)
        elif lvl == "warning":
            self.log.warning("[%s] %s", source, message)
        else:
            self.log.error("[%s] %s", source, message)
        if lvl != "info":
            with self.lock:
                self.errors.append({
                    "time": time.time(),
                    "level": lvl,
                    "source": source,
                    "message": message,
                })

    def add_error(self, message: str, source: str = "server", level: str = "error") -> None:
        self.log_event(level, message, source)

    # ------------------------------------------------------------- temp cleanup
    def cleanup_stale_temp(self) -> int:
        """Remove everything left in temp/ from a previous run (unexpected shutdown)."""
        removed = 0
        try:
            self.temp_dir.mkdir(parents=True, exist_ok=True)
            for child in list(self.temp_dir.iterdir()):
                try:
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
                    removed += 1
                except OSError as exc:
                    self.log.warning("Could not remove stale temp item %s: %s", child, exc)
        except OSError as exc:
            self.log.error("Could not clean temp directory: %s", exc)
        if removed:
            self.log.info("Cleaned %d stale temp item(s) on startup", removed)
        return removed

    def cleanup_all_temp(self) -> None:
        self.cleanup.flush()
        try:
            if self.temp_dir.is_dir():
                for child in list(self.temp_dir.iterdir()):
                    try:
                        if child.is_dir():
                            shutil.rmtree(child, ignore_errors=True)
                        else:
                            child.unlink(missing_ok=True)
                    except OSError:
                        pass
        except OSError as exc:
            self.log.warning("Could not clean temp directory on shutdown: %s", exc)

    def cleanup_status(self) -> dict:
        try:
            count = 0
            size = 0
            if self.temp_dir.is_dir():
                for root, _dirs, files in os.walk(self.temp_dir):
                    for name in files:
                        try:
                            size += os.path.getsize(os.path.join(root, name))
                            count += 1
                        except OSError:
                            pass
            return {"files": count, "bytes": size}
        except OSError:
            return {"files": 0, "bytes": 0}

    # ------------------------------------------------------------------ network
    def refresh_network(self) -> None:
        try:
            interfaces = network.list_interfaces()
        except Exception as exc:  # pragma: no cover - defensive
            interfaces = []
            self.add_error(f"Network interface detection failed: {exc}", "network", "warning")
        with self.lock:
            old_sig = network.signature(self.interfaces)
            new_sig = network.signature(interfaces)
            changed = bool(old_sig and old_sig != new_sig)
            self.interfaces = interfaces
            self.primary_ip = network.primary_ip(interfaces)
            if changed:
                self.network_changed_at = time.time()
                ips = ", ".join(i["ip"] for i in interfaces) or "none"
                self.log_event("info", f"Network interfaces changed. Active addresses: {ips}", "network")
                # Keep a small visible trace in diagnostics without calling it an error.
                with self.lock:
                    self.errors.append({
                        "time": time.time(),
                        "level": "info",
                        "source": "network",
                        "message": f"Network changed. Active addresses: {ips}",
                    })

    def network_snapshot(self) -> dict:
        with self.lock:
            interfaces = [dict(i) for i in self.interfaces]
            return {
                "interfaces": interfaces,
                "primary_ip": self.primary_ip,
                "changed_at": self.network_changed_at,
            }

    def pair_ips(self) -> list[str]:
        with self.lock:
            return [i["ip"] for i in self.interfaces if not i["is_virtual"] and not i["is_link_local"]]

    # ------------------------------------------------------------------ devices
    def _online_locked(self, device: Device) -> bool:
        if device.role == "host":
            return True
        return device.status == "approved" and (time.time() - device.last_seen) <= DEVICE_ONLINE_SECONDS

    def device_view(self, device: Device) -> dict:
        return {
            "id": device.id,
            "name": device.name,
            "role": device.role,
            "kind": "host" if device.role == "host" else "client",
            "platform": device.platform,
            "browser": device.browser,
            "status": device.status,
            "ip": device.ip,
            "online": self._online_locked(device),
            "is_host": device.id == HOST_ID,
            "created_at": device.created_at,
            "approved_at": device.approved_at,
            "last_seen": device.last_seen,
        }

    def register_device(self, device_id: object, name: object, ip: str, ua: str, retry: bool = False) -> Device:
        ua = clean_text(ua, 300)
        platform, browser = parse_user_agent(ua)
        with self.lock:
            now = time.time()
            did = device_id if isinstance(device_id, str) and _DEVICE_ID_RE.match(device_id) else None
            if did == HOST_ID:
                did = None
            existing = self.devices.get(did) if did else None
            if existing is not None:
                existing.ip = ip or existing.ip
                existing.user_agent = ua or existing.user_agent
                existing.last_seen = now
                existing.name = clean_device_name(name, ua) if name else existing.name
                if existing.status == "rejected" and retry:
                    existing.status = "pending"
                    existing.created_at = now
                    existing.approved_at = None
                    self.log_event("info", f"Device {existing.name} ({existing.ip}) requested access again", "devices")
                return existing
            pending = sum(1 for d in self.devices.values() if d.status == "pending")
            if pending >= MAX_PENDING_DEVICES:
                raise TransferError("Too many pending connection requests. Try again later.")
            new_id = did or ("dev_" + secrets.token_hex(6))
            device = Device(
                id=new_id,
                name=clean_device_name(name, ua),
                role="client",
                platform=platform,
                browser=browser,
                status="pending",
                ip=ip or "",
                user_agent=ua,
                created_at=now,
                last_seen=now,
            )
            self.devices[new_id] = device
            self.log_event("info", f"New device awaiting approval: {device.name} ({device.ip})", "devices")
            return device

    def get_device(self, device_id: str | None) -> Device | None:
        with self.lock:
            return self.devices.get(device_id or "")

    def touch_device(self, device_id: str) -> None:
        with self.lock:
            d = self.devices.get(device_id)
            if d is not None:
                d.last_seen = time.time()

    def touch_host(self) -> None:
        with self.lock:
            self.host_device.last_seen = time.time()

    def approve_device(self, device_id: str) -> Device:
        with self.lock:
            d = self.devices.get(device_id)
            if d is None or d.role != "client":
                raise TransferError("Device not found.")
            if d.status == "approved":
                return d
            if d.status != "pending":
                raise TransferError("Device is no longer waiting for approval.")
            d.status = "approved"
            d.approved_at = time.time()
            d.last_seen = time.time()
            self.log_event("info", f"Approved device: {d.name} ({d.ip})", "devices")
            return d

    def reject_device(self, device_id: str) -> Device:
        with self.lock:
            d = self.devices.get(device_id)
            if d is None or d.role != "client":
                raise TransferError("Device not found.")
            if d.status == "pending":
                d.status = "rejected"
                d.created_at = time.time()
                self.log_event("info", f"Rejected device request: {d.name} ({d.ip})", "devices")
            return d

    def remove_device(self, device_id: str) -> None:
        if device_id == HOST_ID:
            raise TransferError("The host device cannot be removed.")
        with self.lock:
            d = self.devices.pop(device_id, None)
            if d is None:
                raise TransferError("Device not found.")
            now = time.time()
            # Cancel anything still in flight from/to this device.
            for job in self.incoming.values():
                if job.sender_id == device_id and job.status in ("awaiting_approval", "uploading"):
                    job.status = "cancelled"
                    job.error = "Device was disconnected by the host."
                    job.updated_at = now
                    self._maybe_cleanup_incoming_locked(job)
            for job in self.outgoing.values():
                for rt in job.recipients.values():
                    if rt.recipient_id == device_id and rt.status not in TERMINAL_RT:
                        rt.status = "failed"
                        rt.error = "Device was disconnected by the host."
                        rt.active_attempt = False
                        rt.current_file_id = None
                        rt.updated_at = now
                        rt.last_activity = now
                self._maybe_cleanup_outgoing_locked(job)
            self.log_event("info", f"Disconnected device: {d.name} ({d.ip})", "devices")

    def approve_pending(self, device_id: str) -> None:
        self.approve_device(device_id)

    def devices_snapshot(self, for_host: bool) -> list[dict]:
        with self.lock:
            items = []
            for d in self.devices.values():
                if not for_host and d.role == "host":
                    items.append(self.device_view(d))
                elif d.role == "host":
                    items.append(self.device_view(d))
                elif for_host:
                    if d.status == "rejected":
                        continue
                    items.append(self.device_view(d))
                else:
                    if d.status == "approved":
                        items.append(self.device_view(d))

            def key(d: dict):
                if d["is_host"]:
                    return (0, 0, d["name"].lower())
                if d["status"] == "pending":
                    return (1, 0, d["created_at"])
                return (2, 0 if d["online"] else 1, d["name"].lower())

            return sorted(items, key=key)

    # ------------------------------------------------------------ payload utils
    def _normalize_files_payload(self, files_payload: object) -> list[dict]:
        if not isinstance(files_payload, list) or not files_payload:
            raise TransferError("No files were selected.")
        if len(files_payload) > MAX_FILES_PER_BATCH:
            raise TransferError(f"Too many files in one batch (maximum {MAX_FILES_PER_BATCH}).")
        normalized: list[dict] = []
        for raw in files_payload:
            if not isinstance(raw, dict):
                raise TransferError("Invalid file metadata.")
            raw_size = raw.get("size")
            if isinstance(raw_size, bool) or not isinstance(raw_size, (int, float)):
                raise TransferError("Invalid file size.")
            size = int(raw_size)
            if size < 0 or size > 100 * 1024**4:
                raise TransferError("Invalid file size.")
            raw_name = raw.get("name") if isinstance(raw.get("name"), str) else "file"
            name = sanitize_filename(raw_name, default="file")
            raw_rel = raw.get("rel_path")
            if isinstance(raw_rel, str) and raw_rel.strip():
                # Folder uploads supply a relative path; nothing else is trusted as a path.
                rel_path = sanitize_rel_path(raw_rel, fallback_name=name)
            else:
                rel_path = name
            normalized.append({"name": name, "rel_path": rel_path, "size": size})
        return normalized

    @staticmethod
    def _needs_packaging(files: list[dict], requested: bool) -> bool:
        if requested or len(files) > 5:
            return True
        return any("/" in f["rel_path"] for f in files)

    # --------------------------------------------------------------- incoming
    def create_incoming(self, device: Device, files_payload: object, packaged: bool, archive_name: object) -> IncomingJob:
        files_meta = self._normalize_files_payload(files_payload)
        is_packaged = self._needs_packaging(files_meta, bool(packaged))
        total = sum(f["size"] for f in files_meta)
        archive = choose_archive_name(files_meta, archive_name, prefix="LocalDrop") if is_packaged else ""
        with self.lock:
            if device.status != "approved":
                raise TransferError("This device is not approved.")
            check_disk_space(self.temp_dir, total, "incoming transfer")
            job_id = "in_" + secrets.token_hex(5)
            temp_dir = self.temp_dir / job_id
            temp_dir.mkdir(parents=True, exist_ok=True)
            files = [
                FileRec(
                    id=f"f{idx}",
                    name=meta["name"],
                    rel_path=meta["rel_path"],
                    size=meta["size"],
                    temp_path=str(temp_dir / f"f{idx}.part"),
                )
                for idx, meta in enumerate(files_meta)
            ]
            now = time.time()
            job = IncomingJob(
                id=job_id,
                sender_id=device.id,
                sender_name=device.name,
                files=files,
                temp_dir=str(temp_dir),
                packaged=is_packaged,
                archive_name=archive,
                total_size=total,
                created_at=now,
                updated_at=now,
                last_activity=now,
                speed=SpeedTracker(),
            )
            self.incoming[job_id] = job
            self.log_event(
                "info",
                f"Incoming request from {device.name}: {len(files)} file(s), {format_size(total)}"
                + (" (ZIP)" if is_packaged else ""),
                "transfer",
            )
            return job

    def accept_incoming(self, job_id: str) -> IncomingJob:
        with self.lock:
            job = self.incoming.get(job_id)
            if job is None:
                raise TransferError("Transfer request not found.")
            if job.status != "awaiting_approval":
                raise TransferError("This transfer request is no longer pending.")
            job.status = "uploading"
            job.accepted_at = time.time()
            job.updated_at = job.last_activity = time.time()
            job.speed.reset()
            self.log_event("info", f"Accepted incoming transfer from {job.sender_name}", "transfer")
            return job

    def decline_incoming(self, job_id: str) -> IncomingJob:
        with self.lock:
            job = self.incoming.get(job_id)
            if job is None:
                raise TransferError("Transfer request not found.")
            if job.status != "awaiting_approval":
                raise TransferError("This transfer request is no longer pending.")
            job.status = "declined"
            job.error = "Declined by the host."
            job.updated_at = job.last_activity = time.time()
            self._maybe_cleanup_incoming_locked(job)
            self.log_event("info", f"Declined incoming transfer from {job.sender_name}", "transfer")
            return job

    def cancel_incoming(self, job_id: str, reason: str, source: str = "transfer") -> IncomingJob:
        with self.lock:
            job = self.incoming.get(job_id)
            if job is None:
                raise TransferError("Transfer not found.")
            if job.status not in ("awaiting_approval", "uploading"):
                raise TransferError("This transfer can no longer be cancelled.")
            job.status = "cancelled"
            job.error = reason
            job.updated_at = job.last_activity = time.time()
            self._maybe_cleanup_incoming_locked(job)
            self.log_event("info", f"Transfer from {job.sender_name} cancelled: {reason}", source)
            return job

    def cancel_incoming_for_sender(self, job_id: str, device_id: str) -> IncomingJob:
        with self.lock:
            job = self.incoming.get(job_id)
            if job is None or job.sender_id != device_id:
                raise TransferError("Transfer not found.")
        return self.cancel_incoming(job_id, "Cancelled by the sender.")

    def _maybe_cleanup_incoming_locked(self, job: IncomingJob) -> None:
        if job.cleaned or job.active_upload:
            return
        if job.status in INCOMING_TERMINAL:
            job.cleaned = True
            self.cleanup.submit(job.temp_dir)

    def begin_incoming_upload(self, job_id: str, file_id: str, device_id: str) -> tuple[IncomingJob, FileRec]:
        with self.lock:
            job = self.incoming.get(job_id)
            if job is None or job.sender_id != device_id:
                raise TransferError("Transfer not found.")
            if job.status != "uploading":
                raise TransferError("The host has not accepted this transfer or it is no longer active.")
            if job.active_upload:
                raise TransferError("Another file upload is already in progress.")
            file = self._find_file(job.files, file_id)
            if file is None:
                raise TransferError("File not found in transfer.")
            if file.verified:
                raise TransferError("This file was already uploaded.")
            try:
                check_disk_space(self.temp_dir, file.size, f"file {file.name}")
            except TransferError as exc:
                job.status = "failed"
                job.error = str(exc)
                job.updated_at = time.time()
                self._maybe_cleanup_incoming_locked(job)
                raise
            file.received = 0
            file.sha256 = None
            file.error = None
            job.active_upload = True
            job.last_activity = time.time()
            job.speed.reset()
            job.speed.update(job.progress_bytes())
            return job, file

    @staticmethod
    def _find_file(files: list[FileRec], file_id: str) -> FileRec | None:
        for f in files:
            if f.id == file_id:
                return f
        return None

    def incoming_upload_progress(self, job_id: str, file_id: str, received: int) -> bool:
        """Update upload progress. Returns False if the job/file is no longer active."""
        with self.lock:
            job = self.incoming.get(job_id)
            if job is None or job.status != "uploading" or not job.active_upload:
                return False
            file = self._find_file(job.files, file_id)
            if file is None:
                return False
            file.received = received
            job.last_activity = time.time()
            job.updated_at = job.last_activity
            job.speed.update(job.progress_bytes())
            return True

    def finish_incoming_upload(self, job_id: str, file_id: str, sha256: str, received: int) -> IncomingJob:
        with self.lock:
            job = self.incoming.get(job_id)
            if job is None:
                raise TransferError("Transfer not found.")
            file = self._find_file(job.files, file_id)
            if file is None:
                raise TransferError("File not found in transfer.")
            job.active_upload = False
            job.last_activity = time.time()
            file.received = received
            file.sha256 = sha256
            job.updated_at = job.last_activity
            self._maybe_cleanup_incoming_locked(job)
            return job

    def abort_incoming_upload(self, job_id: str, file_id: str) -> None:
        with self.lock:
            job = self.incoming.get(job_id)
            if job is None:
                return
            file = self._find_file(job.files, file_id)
            if file is not None and not file.verified:
                file.received = 0
                file.sha256 = None
            job.active_upload = False
            job.last_activity = time.time()
            self._maybe_cleanup_incoming_locked(job)

    def complete_incoming_file(self, job_id: str, file_id: str, device_id: str, sha256: object, size: object) -> tuple[IncomingJob, bool]:
        """Verify the uploaded file against the sender-computed SHA-256.

        Returns (job, needs_finalize). Raises TransferError on mismatch.
        """
        with self.lock:
            job = self.incoming.get(job_id)
            if job is None or job.sender_id != device_id:
                raise TransferError("Transfer not found.")
            if job.status != "uploading":
                raise TransferError("Transfer is not accepting uploads.")
            file = self._find_file(job.files, file_id)
            if file is None:
                raise TransferError("File not found in transfer.")
            if file.verified:
                return job, all(f.verified for f in job.files) and job.status == "finalizing"
            if isinstance(size, bool) or not isinstance(size, (int, float)) or int(size) != file.size:
                self._fail_incoming_locked(job, f"Size mismatch for {file.name}.")
                raise TransferError(f"Size mismatch for {file.name}.")
            if file.received != file.size:
                self._fail_incoming_locked(job, f"Incomplete upload for {file.name}.")
                raise TransferError(f"Incomplete upload for {file.name}.")
            expected = (file.sha256 or "").lower()
            if not is_valid_sha256(sha256) or str(sha256).strip().lower() != expected:
                file.error = "SHA-256 checksum mismatch."
                self._fail_incoming_locked(job, f"SHA-256 checksum mismatch for {file.name}. The file was not accepted.")
                raise TransferError(f"SHA-256 checksum mismatch for {file.name}. The file was not accepted.")
            file.verified = True
            file.sha256 = expected
            file.received = file.size
            file.error = None
            job.updated_at = job.last_activity = time.time()
            if all(f.verified for f in job.files):
                job.status = "finalizing"
                job.updated_at = time.time()
                self.log_event("info", f"All files received and verified from {job.sender_name}; finalizing", "transfer")
                return job, True
            return job, False

    def _fail_incoming_locked(self, job: IncomingJob, message: str) -> None:
        job.status = "failed"
        job.error = message
        job.updated_at = job.last_activity = time.time()
        self.log_event("error", f"Transfer from {job.sender_name} failed: {message}", "transfer")
        self._maybe_cleanup_incoming_locked(job)

    def fail_incoming_job(self, job_id: str, message: str) -> None:
        with self.lock:
            job = self.incoming.get(job_id)
            if job is not None and job.status not in INCOMING_TERMINAL:
                self._fail_incoming_locked(job, message)

    def fail_outgoing_job(self, job_id: str, message: str) -> None:
        with self.lock:
            job = self.outgoing.get(job_id)
            if job is not None and job.status in ("staging", "finalizing"):
                job.status = "failed"
                job.error = message
                job.updated_at = job.last_activity = time.time()
                self.log_event("error", message, "transfer")
                self._maybe_cleanup_outgoing_locked(job)

    def finalize_incoming(self, job_id: str) -> None:
        """Move verified files to Received/ or build the batch ZIP (runs in worker thread)."""
        with self.lock:
            job = self.incoming.get(job_id)
            if job is None or job.status != "finalizing":
                return
            files = list(job.files)
            packaged = job.packaged
            archive_name = job.archive_name or "LocalDrop.zip"
            sender = sanitize_filename(job.sender_name, "device")[:30].strip().rstrip(". ") or "device"
            temp_dir = Path(job.temp_dir)

        try:
            self.received_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            short_id = job_id[3:9] if job_id.startswith("in_") else job_id[:6]
            if packaged:
                declared = sum(f.size for f in files)
                check_disk_space(self.temp_dir, declared, "ZIP packaging")
                zip_tmp = temp_dir / "bundle.zip"
                entries = [(f.temp_path, f.rel_path or f.name) for f in files]
                build_zip(zip_tmp, entries)
                safe_archive = sanitize_filename(archive_name, "LocalDrop.zip")
                if not safe_archive.lower().endswith(".zip"):
                    safe_archive += ".zip"
                final_path = self._unique_final_path(self.received_dir, f"{stamp}_{short_id}_{safe_archive}")
                os.replace(zip_tmp, final_path)
                final_paths = [str(final_path)]
                final_dir = str(self.received_dir)
            else:
                dest = self._unique_final_path(self.received_dir, f"{stamp}_{sender}_{short_id}")
                os.makedirs(dest, exist_ok=False)
                used: set[str] = set()
                final_paths = []
                for f in files:
                    safe_name = self._unique_name(f.name, used)
                    dest_path = os.path.join(dest, safe_name)
                    os.replace(f.temp_path, dest_path)
                    final_paths.append(dest_path)
                final_dir = str(dest)

            with self.lock:
                job.final_paths = final_paths
                job.final_dir = final_dir
                job.status = "completed"
                job.error = None
                job.updated_at = time.time()
                job.cleaned = False
                self._maybe_cleanup_incoming_locked(job)
                self.log_event(
                    "info",
                    f"Received {len(final_paths)} item(s) from {job.sender_name} into {final_dir}",
                    "transfer",
                )
        except Exception as exc:
            message = f"Could not save received files: {exc}"
            with self.lock:
                if job.status == "finalizing":
                    job.status = "failed"
                    job.error = message
                    job.updated_at = time.time()
                    self.log_event("error", f"{message}", "transfer")
                    self._maybe_cleanup_incoming_locked(job)

    @staticmethod
    def _unique_final_path(directory: Path, name: str) -> Path:
        candidate = directory / name
        if not candidate.exists():
            return candidate
        stem, ext = os.path.splitext(name)
        n = 2
        while True:
            candidate = directory / f"{stem} ({n}){ext}"
            if not candidate.exists():
                return candidate
            n += 1

    @staticmethod
    def _unique_name(name: str, used: set[str]) -> str:
        candidate = name
        stem, ext = os.path.splitext(name)
        n = 2
        while candidate.lower() in used:
            candidate = f"{stem} ({n}){ext}"
            n += 1
        used.add(candidate.lower())
        return candidate

    # --------------------------------------------------------------- outgoing
    def create_outgoing(self, recipient_ids: object, files_payload: object, packaged: bool, archive_name: object) -> OutgoingJob:
        if not isinstance(recipient_ids, list) or not recipient_ids:
            raise TransferError("Select at least one recipient device.")
        files_meta = self._normalize_files_payload(files_payload)
        is_packaged = self._needs_packaging(files_meta, bool(packaged))
        total = sum(f["size"] for f in files_meta)
        archive = choose_archive_name(files_meta, archive_name, prefix="LocalDrop") if is_packaged else ""
        with self.lock:
            unique_ids: list[str] = []
            for rid in recipient_ids:
                if not isinstance(rid, str) or rid in unique_ids:
                    continue
                if rid == HOST_ID:
                    continue
                dev = self.devices.get(rid)
                if dev is None or dev.role != "client" or dev.status != "approved":
                    raise TransferError("One of the selected recipients is not connected or approved anymore.")
                unique_ids.append(rid)
            if not unique_ids:
                raise TransferError("Select at least one connected recipient device.")
            check_disk_space(self.temp_dir, total, "outgoing transfer")
            job_id = "out_" + secrets.token_hex(5)
            temp_dir = self.temp_dir / job_id
            temp_dir.mkdir(parents=True, exist_ok=True)
            files = [
                FileRec(
                    id=f"f{idx}",
                    name=meta["name"],
                    rel_path=meta["rel_path"],
                    size=meta["size"],
                    temp_path=str(temp_dir / f"f{idx}.part"),
                )
                for idx, meta in enumerate(files_meta)
            ]
            now = time.time()
            job = OutgoingJob(
                id=job_id,
                recipient_ids=unique_ids,
                temp_dir=str(temp_dir),
                packaged=is_packaged,
                archive_name=archive,
                files=files,
                declared_total=total,
                created_at=now,
                updated_at=now,
                last_activity=now,
                speed=SpeedTracker(),
            )
            self.outgoing[job_id] = job
            self.log_event(
                "info",
                f"Preparing {len(files)} file(s) ({format_size(total)}) for {len(unique_ids)} recipient(s)"
                + (" as ZIP" if is_packaged else ""),
                "transfer",
            )
            return job

    def begin_outgoing_upload(self, job_id: str, file_id: str) -> tuple[OutgoingJob, FileRec]:
        with self.lock:
            job = self.outgoing.get(job_id)
            if job is None:
                raise TransferError("Transfer not found.")
            if job.status != "staging":
                raise TransferError("This transfer is not accepting staged files anymore.")
            if job.active_upload:
                raise TransferError("Another file upload is already in progress.")
            file = self._find_file(job.files, file_id)
            if file is None:
                raise TransferError("File not found in transfer.")
            if file.verified:
                raise TransferError("This file is already staged.")
            try:
                check_disk_space(self.temp_dir, file.size, f"file {file.name}")
            except TransferError as exc:
                job.status = "failed"
                job.error = str(exc)
                job.updated_at = time.time()
                self._maybe_cleanup_outgoing_locked(job)
                raise
            file.received = 0
            file.sha256 = None
            file.error = None
            job.active_upload = True
            job.last_activity = time.time()
            job.speed.reset()
            job.speed.update(job.staging_progress_bytes())
            return job, file

    def outgoing_upload_progress(self, job_id: str, file_id: str, received: int) -> bool:
        with self.lock:
            job = self.outgoing.get(job_id)
            if job is None or job.status != "staging" or not job.active_upload:
                return False
            file = self._find_file(job.files, file_id)
            if file is None:
                return False
            file.received = received
            job.last_activity = time.time()
            job.updated_at = job.last_activity
            job.speed.update(job.staging_progress_bytes())
            return True

    def finish_outgoing_upload(self, job_id: str, file_id: str, sha256: str, received: int) -> OutgoingJob:
        with self.lock:
            job = self.outgoing.get(job_id)
            if job is None:
                raise TransferError("Transfer not found.")
            file = self._find_file(job.files, file_id)
            if file is None:
                raise TransferError("File not found in transfer.")
            job.active_upload = False
            job.last_activity = time.time()
            file.received = received
            file.sha256 = sha256
            job.updated_at = job.last_activity
            self._maybe_cleanup_outgoing_locked(job)
            return job

    def abort_outgoing_upload(self, job_id: str, file_id: str) -> None:
        with self.lock:
            job = self.outgoing.get(job_id)
            if job is None:
                return
            file = self._find_file(job.files, file_id)
            if file is not None and not file.verified:
                file.received = 0
                file.sha256 = None
            job.active_upload = False
            job.last_activity = time.time()
            self._maybe_cleanup_outgoing_locked(job)

    def complete_outgoing_file(self, job_id: str, file_id: str, sha256: object, size: object) -> tuple[OutgoingJob, bool]:
        with self.lock:
            job = self.outgoing.get(job_id)
            if job is None:
                raise TransferError("Transfer not found.")
            if job.status != "staging":
                raise TransferError("Transfer is not accepting staged files.")
            file = self._find_file(job.files, file_id)
            if file is None:
                raise TransferError("File not found in transfer.")
            if file.verified:
                return job, job.status == "finalizing"
            if isinstance(size, bool) or not isinstance(size, (int, float)) or int(size) != file.size:
                self._fail_outgoing_locked(job, f"Size mismatch for {file.name}.")
                raise TransferError(f"Size mismatch for {file.name}.")
            if file.received != file.size:
                self._fail_outgoing_locked(job, f"Incomplete upload for {file.name}.")
                raise TransferError(f"Incomplete upload for {file.name}.")
            expected = (file.sha256 or "").lower()
            if not is_valid_sha256(sha256) or str(sha256).strip().lower() != expected:
                file.error = "SHA-256 checksum mismatch."
                self._fail_outgoing_locked(job, f"SHA-256 checksum mismatch for {file.name}. Nothing was sent.")
                raise TransferError(f"SHA-256 checksum mismatch for {file.name}. Nothing was sent.")
            file.verified = True
            file.sha256 = expected
            file.received = file.size
            file.error = None
            job.updated_at = job.last_activity = time.time()
            if all(f.verified for f in job.files):
                job.status = "finalizing"
                job.updated_at = time.time()
                self.log_event("info", "All outgoing files staged; packaging/preparing offers", "transfer")
                return job, True
            return job, False

    def _fail_outgoing_locked(self, job: OutgoingJob, message: str) -> None:
        job.status = "failed"
        job.error = message
        job.updated_at = job.last_activity = time.time()
        self.log_event("error", f"Preparing outgoing transfer failed: {message}", "transfer")
        self._maybe_cleanup_outgoing_locked(job)

    def finalize_outgoing(self, job_id: str) -> None:
        """Build ZIP if needed and create per-recipient offers (runs in worker thread)."""
        with self.lock:
            job = self.outgoing.get(job_id)
            if job is None or job.status != "finalizing":
                return
            files = list(job.files)
            packaged = job.packaged
            declared_total = job.declared_total
            archive_name = job.archive_name or "LocalDrop.zip"
            temp_dir = Path(job.temp_dir)
            recipient_ids = list(job.recipient_ids)

        try:
            valid: list[Device] = []
            with self.lock:
                for rid in recipient_ids:
                    dev = self.devices.get(rid)
                    if dev is not None and dev.role == "client" and dev.status == "approved":
                        valid.append(dev)
            if not valid:
                raise TransferError("No approved recipients are available anymore.")

            if packaged:
                check_disk_space(self.temp_dir, declared_total, "ZIP packaging")
                zip_tmp = temp_dir / "bundle.zip"
                entries = [(f.temp_path, f.rel_path or f.name) for f in files]
                build_zip(zip_tmp, entries)
                zip_size = os.path.getsize(zip_tmp)
                zip_sha = sha256_file(zip_tmp)
                safe_archive = sanitize_filename(archive_name, "LocalDrop.zip")
                if not safe_archive.lower().endswith(".zip"):
                    safe_archive += ".zip"
                offer = [FileRec(
                    id="zip",
                    name=safe_archive,
                    rel_path=safe_archive,
                    size=zip_size,
                    temp_path=str(zip_tmp),
                    received=zip_size,
                    sha256=zip_sha,
                    verified=True,
                )]
                # Original staged files are no longer needed once the ZIP exists.
                for f in files:
                    try:
                        if os.path.exists(f.temp_path):
                            os.remove(f.temp_path)
                    except OSError:
                        pass
            else:
                offer = [
                    FileRec(
                        id=f.id,
                        name=f.name,
                        rel_path=f.rel_path,
                        size=f.size,
                        temp_path=f.temp_path,
                        received=f.size,
                        sha256=f.sha256,
                        verified=True,
                    )
                    for f in files
                ]
            total = sum(f.size for f in offer)
            now = time.time()
            with self.lock:
                if job.status != "finalizing":
                    # Cancelled while packaging.
                    self._maybe_cleanup_outgoing_locked(job)
                    return
                job.offer_files = offer
                job.total_size = total
                job.recipients = {}
                for dev in valid:
                    rt_id = "rt_" + secrets.token_hex(5)
                    rt = RecipientTransfer(
                        id=rt_id,
                        job_id=job.id,
                        recipient_id=dev.id,
                        recipient_name=dev.name,
                        files={f.id: RTFileState() for f in offer},
                        created_at=now,
                        updated_at=now,
                        last_activity=now,
                    )
                    job.recipients[rt_id] = rt
                job.status = "offering"
                job.updated_at = job.last_activity = now
            self.log_event(
                "info",
                f"Offering {len(offer)} file(s) ({format_size(total)}) to {len(valid)} device(s)",
                "transfer",
            )
        except Exception as exc:
            message = f"Could not prepare outgoing transfer: {exc}"
            with self.lock:
                if job.status == "finalizing":
                    job.status = "failed"
                    job.error = message
                    job.updated_at = time.time()
                    self.log_event("error", message, "transfer")
                    self._maybe_cleanup_outgoing_locked(job)

    def _job_all_terminal_locked(self, job: OutgoingJob) -> bool:
        return all(rt.status in TERMINAL_RT for rt in job.recipients.values())

    def _maybe_cleanup_outgoing_locked(self, job: OutgoingJob) -> None:
        if job.cleaned or job.active_upload:
            return
        if job.status in ("staging", "finalizing"):
            return
        if any(rt.active_attempt for rt in job.recipients.values()):
            return
        if not self._job_all_terminal_locked(job):
            return
        job.cleaned = True
        self.cleanup.submit(job.temp_dir)

    def _find_rt_locked(self, rt_id: str) -> tuple[OutgoingJob, RecipientTransfer] | tuple[None, None]:
        for job in self.outgoing.values():
            rt = job.recipients.get(rt_id)
            if rt is not None:
                return job, rt
        return None, None

    def accept_rt(self, rt_id: str, device_id: str) -> RecipientTransfer:
        with self.lock:
            job, rt = self._find_rt_locked(rt_id)
            if job is None or rt is None or rt.recipient_id != device_id:
                raise TransferError("Transfer offer not found.")
            if rt.status == "awaiting_confirmation":
                rt.status = "accepted"
                rt.accepted_at = time.time()
                rt.updated_at = rt.last_activity = time.time()
                self.log_event("info", f"{rt.recipient_name} accepted transfer {job.id}", "transfer")
            elif rt.status in ("accepted", "downloading", "completed"):
                pass
            elif rt.status == "declined":
                raise TransferError("This offer was already declined.")
            elif rt.status == "expired":
                raise TransferError("This offer has expired.")
            else:
                raise TransferError("This transfer offer is no longer available.")
            return rt

    def decline_rt(self, rt_id: str, device_id: str) -> RecipientTransfer:
        with self.lock:
            job, rt = self._find_rt_locked(rt_id)
            if job is None or rt is None or rt.recipient_id != device_id:
                raise TransferError("Transfer offer not found.")
            if rt.status != "awaiting_confirmation":
                raise TransferError("This offer can no longer be declined.")
            rt.status = "declined"
            rt.error = "Declined by recipient."
            rt.updated_at = rt.last_activity = time.time()
            self.log_event("info", f"{rt.recipient_name} declined transfer {job.id}", "transfer")
            self._after_rt_change_locked(job)
            return rt

    def retry_rt(self, rt_id: str, device_id: str) -> RecipientTransfer:
        with self.lock:
            job, rt = self._find_rt_locked(rt_id)
            if job is None or rt is None or rt.recipient_id != device_id:
                raise TransferError("Transfer not found.")
            if job.cleaned:
                raise TransferError("These files are no longer available. Ask the host to send them again.")
            if rt.status == "completed":
                return rt
            if rt.status not in ("interrupted", "accepted", "downloading"):
                raise TransferError("This transfer cannot be retried.")
            if rt.active_attempt:
                raise TransferError("A download is already in progress.")
            rt.status = "accepted"
            rt.error = None
            rt.current_file_id = None
            rt.active_attempt = False
            rt.updated_at = rt.last_activity = time.time()
            rt.speed.reset()
            for fs in rt.files.values():
                if not fs.delivered:
                    fs.bytes = 0
                    fs.sha256_sent = None
                    fs.error = None
            job.status = "offering"
            job.updated_at = time.time()
            return rt

    def begin_download(self, rt_id: str, file_id: str, device_id: str | None = None) -> tuple[OutgoingJob, RecipientTransfer, FileRec]:
        with self.lock:
            job, rt = self._find_rt_locked(rt_id)
            if job is None or rt is None or (device_id is not None and rt.recipient_id != device_id):
                raise TransferError("Transfer not found.")
            if job.cleaned:
                raise TransferError("These files are no longer available. Ask the host to send them again.")
            if rt.status not in ("accepted", "downloading"):
                if rt.status == "awaiting_confirmation":
                    raise TransferError("Accept the transfer before downloading.")
                raise TransferError("This transfer is not ready for download.")
            if rt.active_attempt:
                raise TransferError("Another file download is already in progress for this transfer.")
            file = self._find_file(job.offer_files, file_id)
            if file is None:
                raise TransferError("File not found in transfer.")
            fs = rt.files[file_id]
            if fs.delivered:
                raise TransferError("This file was already delivered.")
            if not os.path.exists(file.temp_path):
                rt.status = "interrupted"
                rt.error = f"Staged file is missing: {file.name}"
                rt.updated_at = rt.last_activity = time.time()
                raise TransferError(rt.error)
            rt.status = "downloading"
            fs.bytes = 0
            fs.sha256_sent = None
            fs.error = None
            rt.active_attempt = True
            rt.current_file_id = file_id
            rt.last_activity = rt.updated_at = time.time()
            rt.speed.reset()
            rt.speed.update(rt.progress_bytes())
            return job, rt, file

    def download_progress(self, rt_id: str, file_id: str, sent: int) -> bool:
        with self.lock:
            job, rt = self._find_rt_locked(rt_id)
            if job is None or rt is None or not rt.active_attempt or rt.current_file_id != file_id:
                return False
            fs = rt.files.get(file_id)
            if fs is None:
                return False
            fs.bytes = sent
            rt.last_activity = rt.updated_at = time.time()
            rt.speed.update(rt.progress_bytes())
            return True

    def finish_download(self, rt_id: str, file_id: str, sent: int, sha256: str) -> None:
        with self.lock:
            job, rt = self._find_rt_locked(rt_id)
            if job is None or rt is None or not rt.active_attempt or rt.current_file_id != file_id:
                return
            file = self._find_file(job.offer_files, file_id)
            rt.active_attempt = False
            rt.current_file_id = None
            rt.last_activity = rt.updated_at = time.time()
            if file is None:
                rt.status = "interrupted"
                rt.error = "Staged file disappeared."
                self._after_rt_change_locked(job)
                return
            fs = rt.files[file_id]
            expected = (file.sha256 or "").lower()
            if sent == file.size and sha256.lower() == expected and expected:
                fs.delivered = True
                fs.verified = True
                fs.bytes = file.size
                fs.sha256_sent = expected
                fs.error = None
                if all(state.delivered for state in rt.files.values()):
                    rt.status = "completed"
                    rt.verified = True
                    rt.error = None
                    self.log_event(
                        "info",
                        f"Delivered {len(rt.files)} file(s) to {rt.recipient_name} - SHA-256 verified",
                        "transfer",
                    )
                else:
                    rt.status = "accepted"  # ready for the next file
            else:
                fs.bytes = 0
                fs.delivered = False
                fs.verified = False
                fs.error = "Checksum verification failed."
                rt.status = "interrupted"
                rt.verified = False
                rt.error = (
                    f"SHA-256 verification failed while sending {file.name}. "
                    "The transfer was not marked complete. Please retry."
                )
                self.log_event("error", f"Download verification failed for {rt.recipient_name}: {rt.error}", "transfer")
            self._after_rt_change_locked(job)

    def abort_download(self, rt_id: str, file_id: str, reason: str = "Download interrupted before completion.") -> None:
        with self.lock:
            job, rt = self._find_rt_locked(rt_id)
            if job is None or rt is None or not rt.active_attempt or rt.current_file_id != file_id:
                return
            fs = rt.files.get(file_id)
            rt.active_attempt = False
            rt.current_file_id = None
            if fs is not None and not fs.delivered:
                fs.bytes = 0
            rt.status = "interrupted"
            rt.verified = False
            rt.error = reason
            rt.last_activity = rt.updated_at = time.time()
            self._after_rt_change_locked(job)

    def _after_rt_change_locked(self, job: OutgoingJob) -> None:
        now = time.time()
        job.updated_at = now
        if self._job_all_terminal_locked(job) and job.status == "offering":
            job.status = "done"
        self._maybe_cleanup_outgoing_locked(job)

    def cancel_outgoing(self, job_id: str) -> OutgoingJob:
        with self.lock:
            job = self.outgoing.get(job_id)
            if job is None:
                raise TransferError("Transfer not found.")
            if job.status not in ("staging", "finalizing", "offering"):
                raise TransferError("This transfer can no longer be cancelled.")
            now = time.time()
            job.status = "cancelled"
            job.error = "Cancelled by the host."
            job.updated_at = job.last_activity = now
            for rt in job.recipients.values():
                if rt.status not in TERMINAL_RT:
                    rt.status = "failed"
                    rt.error = "Cancelled by the host."
                    rt.active_attempt = False
                    rt.current_file_id = None
                    rt.updated_at = rt.last_activity = now
            self._maybe_cleanup_outgoing_locked(job)
            self.log_event("info", f"Outgoing transfer {job_id} cancelled by host", "transfer")
            return job

    # -------------------------------------------------------------------- text
    def add_text(self, sender_id: str, sender_name: str, text: object) -> dict:
        if not isinstance(text, str) or not text.strip():
            raise TransferError("Text cannot be empty.")
        if len(text) > MAX_TEXT_LENGTH:
            raise TransferError(f"Text is too long (maximum {MAX_TEXT_LENGTH} characters).")
        message = {
            "id": "txt_" + secrets.token_hex(5),
            "sender_id": sender_id,
            "sender_name": sender_name,
            "text": text,
            "created_at": time.time(),
        }
        with self.lock:
            self.texts.append(message)
            if len(self.texts) > MAX_TEXT_HISTORY:
                self.texts = self.texts[-MAX_TEXT_HISTORY:]
            self.texts_version += 1
            self.log_event("info", f"Shared text from {sender_name} ({len(text)} chars)", "text")
        return message

    def texts_snapshot(self) -> dict:
        with self.lock:
            return {"version": self.texts_version, "texts": list(self.texts[-60:])}

    # ------------------------------------------------------------------ state
    def _incoming_view_locked(self, job: IncomingJob) -> dict:
        total = job.total_size
        progress = job.progress_bytes()
        if job.status == "completed":
            progress = total
        pct = 100.0 if job.status == "completed" else (min(99.9, progress / total * 100.0) if total > 0 else 0.0)
        speed = job.speed.speed if job.status == "uploading" else 0.0
        eta = None
        if job.status == "uploading" and speed > 1 and progress < total:
            eta = (total - progress) / speed
        final_files = []
        if job.status == "completed":
            for p in job.final_paths:
                try:
                    final_files.append({"name": os.path.basename(p), "size": os.path.getsize(p)})
                except OSError:
                    final_files.append({"name": os.path.basename(p), "size": 0})
        return {
            "kind": "incoming",
            "id": job.id,
            "direction": "to_host",
            "sender_id": job.sender_id,
            "sender_name": job.sender_name,
            "files": [
                {"id": f.id, "name": f.name, "size": f.size, "verified": f.verified, "received": f.received}
                for f in job.files
            ],
            "packaged": job.packaged,
            "archive_name": job.archive_name,
            "total_size": total,
            "bytes": progress,
            "progress": round(pct, 1),
            "speed": round(speed, 1),
            "eta": eta,
            "status": job.status,
            "error": job.error,
            "final_dir": job.final_dir,
            "final_files": final_files,
            "created_at": job.created_at,
            "updated_at": job.updated_at,
            "accepted_at": job.accepted_at,
        }

    def _upload_view_locked(self, job: IncomingJob) -> dict:
        view = self._incoming_view_locked(job)
        view["kind"] = "upload"
        view.pop("final_dir", None)
        view.pop("final_files", None)
        return view

    def _stage_view_locked(self, job: OutgoingJob) -> dict:
        total = job.declared_total
        progress = job.staging_progress_bytes()
        pct = 100.0 if job.status == "finalizing" else (min(99.9, progress / total * 100.0) if total > 0 else 0.0)
        speed = job.speed.speed if job.status == "staging" else 0.0
        eta = None
        if job.status == "staging" and speed > 1 and progress < total:
            eta = (total - progress) / speed
        names = []
        with self.lock:
            for rid in job.recipient_ids:
                dev = self.devices.get(rid)
                names.append(dev.name if dev is not None else "Device")
        return {
            "kind": "stage",
            "id": job.id,
            "direction": "to_clients",
            "recipient_names": names,
            "files": [{"id": f.id, "name": f.name, "size": f.size, "verified": f.verified} for f in job.files],
            "packaged": job.packaged,
            "archive_name": job.archive_name,
            "total_size": total,
            "bytes": progress,
            "progress": round(pct, 1),
            "speed": round(speed, 1),
            "eta": eta,
            "status": job.status,
            "error": job.error,
            "created_at": job.created_at,
            "updated_at": job.updated_at,
        }

    def _rt_view_locked(self, job: OutgoingJob, rt: RecipientTransfer) -> dict:
        total = sum(f.size for f in job.offer_files)
        progress = rt.progress_bytes()
        if rt.status == "completed":
            progress = total
            pct = 100.0
        else:
            pct = min(99.9, progress / total * 100.0) if total > 0 else 0.0
        speed = rt.speed.speed if rt.status == "downloading" else 0.0
        eta = None
        if rt.status == "downloading" and speed > 1 and progress < total:
            eta = (total - progress) / speed
        current_name = None
        if rt.current_file_id:
            for f in job.offer_files:
                if f.id == rt.current_file_id:
                    current_name = f.name
                    break
        dev = self.devices.get(rt.recipient_id)
        return {
            "kind": "download",
            "id": rt.id,
            "job_id": job.id,
            "direction": "from_host",
            "recipient_id": rt.recipient_id,
            "recipient_name": dev.name if dev is not None else rt.recipient_name,
            "recipient_online": self._online_locked(dev) if dev is not None else False,
            "files": [
                {
                    "id": f.id,
                    "name": f.name,
                    "size": f.size,
                    "delivered": rt.files[f.id].delivered,
                    "verified": rt.files[f.id].verified,
                    "bytes": rt.files[f.id].bytes,
                }
                for f in job.offer_files
            ],
            "packaged": job.packaged,
            "archive_name": job.archive_name,
            "total_size": total,
            "bytes": progress,
            "progress": round(pct, 1),
            "speed": round(speed, 1),
            "eta": eta,
            "current_file": current_name,
            "status": rt.status,
            "error": rt.error,
            "verified": rt.verified,
            "created_at": rt.created_at,
            "updated_at": rt.updated_at,
            "accepted_at": rt.accepted_at,
        }

    def _errors_snapshot(self) -> list[dict]:
        with self.lock:
            return list(self.errors)[-40:]

    def host_state(self, runtime) -> dict:
        with self.lock:
            devices = self.devices_snapshot(for_host=True)
            queue: list[dict] = []
            # Incoming client -> host transfers
            for job in sorted(self.incoming.values(), key=lambda j: j.created_at, reverse=True):
                queue.append(self._incoming_view_locked(job))
            # Outgoing staging items (only while not yet offering)
            for job in sorted(self.outgoing.values(), key=lambda j: j.created_at, reverse=True):
                if job.status in ("staging", "finalizing") or (
                    job.status in ("failed", "cancelled") and not job.offer_files
                ):
                    queue.append(self._stage_view_locked(job))
                for rt in sorted(job.recipients.values(), key=lambda r: r.created_at, reverse=True):
                    queue.append(self._rt_view_locked(job, rt))
            queue.sort(key=lambda item: item.get("created_at", 0), reverse=True)
            incoming_requests = [
                self._incoming_view_locked(j)
                for j in sorted(self.incoming.values(), key=lambda j: j.created_at, reverse=True)
                if j.status == "awaiting_approval"
            ]
            return {
                "role": "host",
                "queue": queue,
                "incoming_requests": incoming_requests,
                "devices": devices,
                "texts_version": self.texts_version,
                "errors": self._errors_snapshot(),
                "network": self.network_snapshot(),
                "temp": self.cleanup_status(),
            }

    def client_state(self, runtime, device: Device) -> dict:
        with self.lock:
            queue: list[dict] = []
            for job in sorted(self.incoming.values(), key=lambda j: j.created_at, reverse=True):
                if job.sender_id == device.id:
                    queue.append(self._upload_view_locked(job))
            for job in sorted(self.outgoing.values(), key=lambda j: j.created_at, reverse=True):
                for rt in sorted(job.recipients.values(), key=lambda r: r.created_at, reverse=True):
                    if rt.recipient_id != device.id:
                        continue
                    v = self._rt_view_locked(job, rt)
                    v["direction"] = "to_client"
                    queue.append(v)
            queue.sort(key=lambda item: item.get("created_at", 0), reverse=True)
            offers = [item for item in queue if item["kind"] == "download" and item["status"] == "awaiting_confirmation"]
            return {
                "role": "client",
                "device_status": device.status,
                "device_id": device.id,
                "device": self.device_view(device),
                "queue": queue,
                "offers": offers,
                "devices": self.devices_snapshot(for_host=False),
                "texts_version": self.texts_version,
            }

    # ---------------------------------------------------------------- janitor
    def janitor(self) -> None:
        now = time.time()
        with self.lock:
            for did in list(self.devices.keys()):
                d = self.devices[did]
                if d.role == "client" and d.status == "rejected" and now - d.created_at > REJECTED_RETENTION:
                    self.devices.pop(did, None)

            for job in list(self.incoming.values()):
                if job.status == "awaiting_approval" and now - job.created_at > INCOMING_APPROVAL_TTL:
                    job.status = "expired"
                    job.error = "Transfer request expired (the host did not respond)."
                    job.updated_at = now
                    self._maybe_cleanup_incoming_locked(job)
                elif job.status == "uploading" and not job.active_upload and now - job.last_activity > INCOMING_UPLOAD_TTL:
                    job.status = "failed"
                    job.error = "Upload timed out because the sender stopped responding."
                    job.updated_at = now
                    self._maybe_cleanup_incoming_locked(job)
                elif job.status in INCOMING_TERMINAL and now - job.updated_at > META_RETENTION and not job.active_upload:
                    self.incoming.pop(job.id, None)

            for job in list(self.outgoing.values()):
                if job.status == "staging" and not job.active_upload and now - job.last_activity > STAGING_TTL:
                    job.status = "failed"
                    job.error = "Preparing files timed out."
                    job.updated_at = now
                    self._maybe_cleanup_outgoing_locked(job)
                for rt in job.recipients.values():
                    if rt.active_attempt:
                        continue
                    if rt.status == "awaiting_confirmation" and now - rt.created_at > RT_CONFIRM_TTL:
                        rt.status = "expired"
                        rt.error = "The recipient did not respond in time."
                        rt.updated_at = now
                    elif rt.status in ("accepted", "downloading") and now - rt.last_activity > RT_STALL_TTL:
                        rt.status = "interrupted"
                        rt.error = "Download stalled or the device went offline. You can retry."
                        rt.updated_at = now
                        for fs in rt.files.values():
                            if not fs.delivered:
                                fs.bytes = 0
                    elif rt.status == "interrupted" and now - rt.last_activity > RT_ABANDONED_TTL:
                        rt.status = "expired"
                        rt.error = "The transfer was abandoned and temporary files were cleaned up."
                        rt.updated_at = now
                if job.status == "offering" and self._job_all_terminal_locked(job):
                    job.status = "done"
                    job.updated_at = now
                self._maybe_cleanup_outgoing_locked(job)
                if job.cleaned and now - job.updated_at > META_RETENTION:
                    self.outgoing.pop(job.id, None)
