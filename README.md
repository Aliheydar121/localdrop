# LocalDrop

**Fast, private file sharing between a Windows PC and Android/other devices on the same local network.**

LocalDrop is a single portable Windows application. It starts a local HTTP server, opens a polished web interface in your browser, and lets phones (or other PCs) connect by scanning a QR code — no Android app, no accounts, no cloud, no internet connection, no installation.

Built with Python, FastAPI, Uvicorn, and a dependency-free HTML/CSS/vanilla-JS frontend. Everything is bundled into one `LocalDrop.exe` via PyInstaller.

---

## Quick start (portable EXE)

1. Put `dist/LocalDrop.exe` anywhere you like (for example a folder on your Desktop or a USB drive).
2. Double-click `LocalDrop.exe`.
3. LocalDrop starts its server on port `8765` (or the next free port), opens `http://127.0.0.1:<port>/?host=…` in your default browser, and shows the **host page** with a QR code and pairing token.
4. On Android (Chrome/Brave) or another Windows PC (Chrome/Edge/Brave), scan the QR code with the camera or open the shown address and enter the pairing token manually.
5. The new device appears under **Connected devices** on the host PC. Click **Approve**.
6. Start sending files or sharing text.

No console window is shown. There is no tray icon and no auto-start registration.

### Closing LocalDrop

- Click **Stop LocalDrop** in the host page header, **or**
- simply close the host browser tab/window. The server notices the host page is gone and shuts down cleanly after a few seconds. Refreshing the page does not stop it.
- Closing the app removes the temporary pairing token and cleans temporary files. A new launch generates completely new credentials.

Only one LocalDrop instance runs at a time. Starting the EXE while it is already running re-opens the existing host page in the browser.

---

## Using LocalDrop

### Connecting devices

- **QR code:** the host page shows a QR code containing `http://<LAN-IP>:<port>/?token=<temporary-token>`. Scanning it registers the browser as a pending device.
- **Manual access:** open `http://<LAN-IP>:<port>` in a browser and paste the pairing token (or the full pairing link) from the host page.
- If the PC has several network adapters, choose the correct LAN address from the **Network interface for QR code** dropdown. Virtual adapters (WSL, Hyper-V, VPN, etc.) are not reachable from phones.
- Every launch creates a new random token; it is only valid while that LocalDrop session is running.
- Unknown devices are held as **pending** until the host clicks **Approve**. Rejected devices see a clear message and can request access again.
- There is no permanent device registration and no automatic discovery.

### Sending files — host PC → devices

- Select one or more connected recipients (chips above the drag-and-drop area).
- Drag and drop files, click **Choose files**, click **Choose folder**, or paste a screenshot with **Ctrl + V**.
- Up to 5 files are sent as individual transfers. More than 5 files, or a folder, are automatically packaged into one ZIP on the PC before being offered.
- Click **Send**. The host first stages the files into `LocalDrop/temp/` (with progress). Each selected recipient then gets an independent offer and must click **Accept & download**.
- Each recipient receives its own progress, speed, ETA, status and error state. One recipient failing or declining never affects the others.
- Downloads use the browser's native downloader, so files of 5–10 GB or more are streamed to disk without being loaded into RAM. Save location is the browser's normal Downloads folder.
- If multiple files are sent separately, Chrome may ask for permission to download multiple files; accept it, or use **Download remaining files** for each step.

### Sending files — device → host PC

- On the phone/PC browser, add files with the drop area, **Choose files**, **Choose folder**, gallery picker, or **Ctrl + V** for pasted screenshots.
- Click **Send to Windows PC**. The host receives an approval prompt with sender name, file count and total size.
- After the host clicks **Accept transfer**, the device uploads files in order with progress, speed and ETA. Uploads automatically retry temporary network failures up to 3 times.
- The host saves completed transfers into `LocalDrop/Received/`. Click **Open folder** on the received item to open it in Explorer.
- More than 5 files or folder selections are packaged into one ZIP.

### Clipboard & text sharing

- Type or paste text in **Clipboard & text** and click **Send text**. It is shared with all approved connected devices and shown in the feed.
- **Copy** uses the clipboard API when allowed. On plain-HTTP LAN origins browsers usually block that API, so LocalDrop automatically falls back to selecting the text and `execCommand('copy')`; if that is also blocked, the text is shown selected in a read-only box with instructions to press Ctrl+C / long-press.
- **Ctrl + V** with an image on the page adds it to the file tray as `pasted-<timestamp>.png` (treated like any other file). On Android, use the normal file/gallery picker to select screenshots.

### Batches, folders and ZIP fallback

- 1–5 plain files: individual transfers.
- 6+ files: automatically zipped into a single archive (stored, no recompression, ZIP64-capable).
- Folder selection: automatically zipped preserving the folder structure. Folder picking uses the browser's `webkitdirectory` support (Chromium browsers). If a browser does not support it, zip the folder yourself and send the `.zip` file as a normal file.

### Transfers, integrity and temporary files

- Files are streamed in chunks (1 MiB server-side; 2 MiB JS hashing chunks). Entire large files are never loaded into RAM.
- **SHA-256 verification**
  - Device → host: the browser computes SHA-256 incrementally while reading the file, and the server computes SHA-256 while receiving it. The transfer is only accepted when both digests and the byte size match.
  - Host → device: staged files are hashed when staged; while streaming a download the server hashes the exact bytes sent and only marks the file delivered when the digest matches the staged SHA-256. A mismatch marks the transfer **Interrupted** with an error and it is not marked complete.
- Incoming data is written to a per-transfer temp directory first (`LocalDrop/temp/in_…`). Only after verification are files moved to `LocalDrop/Received/…` (or a verified ZIP is built in temp and moved into place).
- Outgoing staged files stay in `LocalDrop/temp/out_…` until all intended recipients have finished, declined, expired or failed. If the last recipient is interrupted, files remain available for retry.
- A background janitor cleans up completed/declined/cancelled jobs, timed-out approvals, stalled uploads, abandoned offers and old interrupted transfers. Active uploads and active downloads are never deleted.
- On startup, everything left in `LocalDrop/temp/` from a previous crash/unexpected shutdown is removed. `LocalDrop/Received/` is user data and is never auto-deleted.
- No pause/resume in this version. Interrupted downloads can be retried from the device's Transfers list.
- Unique transfer IDs, per-transfer temp directories and unique final directories prevent concurrent transfers from overwriting each other.
- Filenames and ZIP entry paths are sanitized; path traversal segments, drive letters and Windows reserved device names are neutralized. Received files are written using internal temp names.

### Data locations

For the portable EXE, everything lives next to the executable:

```
LocalDrop.exe
LocalDrop/
  temp/            temporary staged/incoming data (wiped on shutdown/startup)
  Received/        completed files received from devices
  logs/
    localdrop.log  lightweight rotating diagnostic log
  runtime.json     only while running (local host URL for single-instance reuse)
```

If the EXE folder is not writable (e.g. `Program Files`), LocalDrop falls back to `%LOCALAPPDATA%\LocalDrop`. Set `LOCALDROP_DATA_DIR` to override, or use `--data-dir <path>`.

---

## Security model

- The server listens on `0.0.0.0:<port>` (all LAN interfaces) but an HTTP middleware rejects any request whose source IP is not loopback, private (RFC 1918/ULA) or link-local. It is not reachable from the public internet by design.
- Host UI/actions require the per-launch **host secret**, which is only accepted from the local PC (loopback or one of its own interface addresses) and is exchanged for an HttpOnly `SameSite=Lax` cookie. The host secret is never included in the QR code or given to clients.
- Devices authenticate with the per-launch pairing token, exchanged for an HttpOnly cookie. Approval is required before any state, text, upload or download access.
- Host-only endpoints reject clients; client transfer endpoints are bound to the originating/recipient device.
- All state-changing browser requests use same-origin cookies; responses carry a strict Content-Security-Policy (`default-src 'self'`, no inline scripts), `X-Content-Type-Options`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`.
- No CDNs, fonts, scripts, images or external APIs are used. The app works without internet access.
- **HTTP is intentional** (simpler, no certificates); do not use it on untrusted networks.
- **Windows Firewall** is never disabled or globally modified. Windows may prompt to allow LocalDrop on first launch. The Diagnostics section also has an optional **Allow through Windows Firewall…** button: after confirmation it asks Windows (UAC) to add a rule scoped to the LocalDrop program, inbound TCP port, `profile=private` and `remoteip=localsubnet` only.
- LocalDrop never modifies, moves or deletes the sender's original files. Browser uploads read the selected files; source files remain untouched.

### Network limitations (by design)

LocalDrop cannot and does not try to bypass router **AP/client isolation**, guest-network restrictions, VLAN segmentation, VPNs or corporate firewalls. If devices cannot reach each other, the Diagnostics section explains what to check. A phone hotspot with both devices connected usually works. Ethernet ↔ Wi-Fi on the same LAN works when the router permits client-to-client traffic.

### Testing status & known limitations

This is **v1.0.0**, developed and tested by a single author on a limited set of devices. Be aware of the following real-world findings:

- **Hotspot required in testing:** in my testing, the PC and the phone had to be connected through a **phone hotspot** for file transfers to work at all. On the local Wi-Fi networks I had available, the devices could not reach each other reliably enough to transfer files.
- **Phone → PC works; PC → phone was not achievable in my setup:** I was able to send files **from the phone to the PC** successfully (upload path verified). However, I was **not** able to configure my phone's network in a way that let the phone properly **receive** files from the PC (download path), so that direction is **untested in practice**.
- **Theoretically both directions should work:** the download path is implemented, covered by the automated test suite, and uses standard streaming HTTP downloads. With a **properly configured network** (both devices on the same subnet, no AP/client isolation, firewall allowing the app, correct network interface selected in the QR dropdown), everything should work in both directions.
- **Your mileage may vary:** treat host → device transfers as *experimental* until they have been verified on your network. If a direction fails, check the **Diagnostics** card first (interface selection, firewall rule, AP isolation).
- Feedback, bug reports and pull requests with real-device results are very welcome.

---

## Diagnostics

The **Diagnostics & troubleshooting** card shows:

- Server status, version, uptime, port, temp usage, free disk space.
- Every detected IPv4 interface with address, adapter name, type and notes (Recommended / Virtual / Link-local / Private); refreshes automatically when network interfaces change.
- Connected devices and their online/offline/approval state.
- Recent connection and transfer errors/warnings (ring buffer) and the ability to view the recent log tail on the host.
- Troubleshooting checklist (same network, AP isolation, firewall, VPN, interface selection, disk space, Android downloads).
- Buttons to copy the pairing link and create the scoped private-network firewall rule.

Client devices get a compact diagnostics view with connection status, host info, device errors and client-specific troubleshooting.

---

## Build from source

Requirements: Windows 10/11, Python 3.11–3.14 (tested on 3.14), pip.

```powershell
# from the project root
py -m pip install -r requirements-dev.txt
py build.py
```

Output: `dist/LocalDrop.exe` (single-file, windowed, no console, ~18 MB). Frontend assets, Python runtime and all dependencies are embedded.

Development run (opens browser unless `--no-browser`):

```powershell
py run.py
py run.py --no-browser --port 8765
py run.py --data-dir C:\temp\LocalDropData --allow-multi
```

CLI options: `--no-browser`, `--port <n>`, `--data-dir <path>`, `--allow-multi` (skip single-instance mutex, dev only).

Manual PyInstaller command (equivalent to `build.py`):

```powershell
py -m PyInstaller --noconfirm --clean --distpath dist --workpath build localdrop.spec
```

---

## Tests

Backend automated tests (70 tests) cover uploads, downloads, checksum verification, authentication/pairing/approval, token rotation, multi-recipient independence, ZIP packaging, path safety, disk-space errors, clipboard text, and temp-file cleanup/shutdown lifecycle:

```powershell
py -m pytest -q
```

Optional browser end-to-end test (Playwright + Chromium, launches the dev server, drives a real host page and an Android-emulated client through pairing, text share, multi-file host→client downloads, 6-file auto-ZIP client→host upload, pasted image tray, and QR-link auto-registration):

```powershell
py -m pip install playwright
py -m playwright install chromium
py tests/e2e_ui.py
```

Manual test checklist:

1. Launch `dist/LocalDrop.exe`; host page opens with QR code, LAN address, token and diagnostics.
2. Scan QR on Android Chrome (or open LAN address and enter token); host sees pending device; Approve.
3. Host sends 2 files to the phone; accept on phone; both download and show SHA-256 verified.
4. Phone sends 6 files; accept on host; a single ZIP appears in `LocalDrop/Received/`, extracted files match.
5. Share text both ways; test Copy fallback on plain HTTP.
6. Paste a screenshot with Ctrl+V; it appears in the file tray as `pasted-*.png`.
7. Close host tab; server exits cleanly, token is invalid, temp folder is empty.
8. Kill the process while a transfer is in progress; on next launch stale temp data is removed while `Received/` is preserved.

---

## Project structure

```
localdrop/
  run.py                     entry point (dev and PyInstaller)
  build.py                   one-command PyInstaller build
  localdrop.spec             PyInstaller spec (onefile, windowed, bundled static assets)
  assets/localdrop.ico|png   application icon
  requirements.txt           runtime dependencies
  requirements-dev.txt       test/build dependencies
  src/localdrop/
    main.py                  single instance, logging, port selection, browser launch, uvicorn lifecycle
    app.py                   FastAPI app, auth, pairing, uploads/downloads, text, diagnostics, firewall, presence
    store.py                 thread-safe in-memory state, transfer engine, janitor, cleanup worker
    security.py              filename/path sanitization, SHA-256, disk-space checks, ZIP64 streaming
    network.py               local IPv4 interface detection and ranking (psutil)
    config.py                configuration dataclass
    static/
      index.html
      styles.css             responsive modern UI
      app.js                 vanilla JS UI, transfer queue, upload/hash logic, native download driver
      sha256.js              incremental SHA-256 for streaming upload verification
      favicon.svg
  tests/
    conftest.py, helpers.py
    test_auth.py, test_transfers.py, test_security.py, test_cleanup.py, test_text.py, test_lifecycle.py
    e2e_ui.py                optional Playwright browser end-to-end script
  dist/LocalDrop.exe         built portable application
```

### Architecture summary

- **Windows PC** runs Uvicorn/FastAPI on all interfaces and serves the bundled frontend; it is the host and relay.
- **Clients** are ordinary browsers; real-time updates use lightweight ~0.9 s state polling (`/api/state`), with separate `/api/texts` fetches only when the text version changes.
- **Browser uploads** hash the file locally in chunks with `sha256.js`, then send it via `XMLHttpRequest` (streamed from disk by the browser with native upload progress and Content-Length). Automatic retries reset the server-side temp file and re-upload from the start.
- **Browser downloads** use native `<a download>` links driven one file at a time from the Transfers list; the server streams with backpressure, tracks progress/speed/ETA and verifies the transmitted bytes against the staged SHA-256.
- **Long-running cleanup** runs in a tiny background thread; **network refresh** and **janitor** run in the asyncio monitor loop; **file I/O** for zipping and network enumeration runs in worker threads so polling stays responsive.
- **Shutdown** is triggered by the explicit Stop button or by the host browser page closing (detected through a small SSE presence stream with a 5-second grace period so refreshes don't stop the server).

### Known scope boundaries

- Tested primarily via a phone hotspot; device-to-device visibility depends heavily on the network (see **Testing status & known limitations**).
- Host → device (download) transfers are implemented and unit-tested but were not verifiable on the author's phone network configuration.
- No Android app, no permanent pairing, no discovery/mDNS, no cloud/relay, no pause/resume, no HTTPS.
- Folder drag-and-drop is not used; folder selection happens through the folder picker (or zip it yourself).
- Browser download location and multi-download prompts are controlled by the browser.
