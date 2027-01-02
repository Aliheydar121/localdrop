"""Optional browser end-to-end test (Playwright + Chromium).

Run with: python tests/e2e_ui.py  (requires `pip install playwright` and `playwright install chromium`)
"""
import atexit, json, time, os, zipfile, sys, subprocess, shutil, tempfile, socket
from pathlib import Path
from playwright.sync_api import sync_playwright

def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p
PORT_PREF = free_port()
DATA = Path(tempfile.mkdtemp(prefix="ld_e2e_data_"))
env = dict(os.environ, LOCALDROP_DATA_DIR=str(DATA))
ROOT = Path(__file__).resolve().parent.parent
server_proc = subprocess.Popen([sys.executable, str(ROOT/"run.py"), "--no-browser", "--allow-multi", "--port", str(PORT_PREF)], cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
atexit.register(lambda: server_proc.poll() is None and server_proc.terminate())
deadline = time.time() + 20
while time.time() < deadline and not (DATA/"runtime.json").exists():
    time.sleep(0.2)
rt = json.loads((DATA/"runtime.json").read_text())
PORT = rt['port']
LAN = None
work = Path(tempfile.mkdtemp(prefix="ld_e2e_files_"))
(work/'alpha.txt').write_text('hello alpha localdrop')
(work/'beta.bin').write_bytes(os.urandom(2*1024*1024))
six = []
for i in range(6):
    p = work/f'part-{i}.txt'; p.write_text(f'part {i} content\n'*10); six.append(str(p))

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    host_ctx = browser.new_context(viewport={'width': 1280, 'height': 1000}, accept_downloads=True)
    host = host_ctx.new_page()
    host_errors = []
    host.on('console', lambda m: host_errors.append((m.type, m.text)) if m.type in ('error',) else None)
    host.on('pageerror', lambda e: host_errors.append(('pageerror', str(e))))
    host.goto(rt['url'], wait_until='networkidle')
    host.wait_for_selector('#pair-token')
    token = host.locator('#pair-token').inner_text().strip()
    pair_url = host.locator('#pair-url').inner_text().strip()
    LAN = pair_url.replace('http://', '').rsplit(':', 1)[0]
    print('token', token, 'LAN', LAN, 'port', PORT)

    phone_ctx = browser.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True, accept_downloads=True,
        user_agent='Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36')
    phone = phone_ctx.new_page()
    phone_errors = []
    phone.on('console', lambda m: phone_errors.append((m.type, m.text)) if m.type in ('error',) else None)
    phone.on('pageerror', lambda e: phone_errors.append(('pageerror', str(e))))
    phone.goto(f'http://{LAN}:{PORT}/', wait_until='networkidle')
    phone.wait_for_selector('#pair-token-input')
    phone.fill('#pair-token-input', token)
    phone.fill('#pair-name-input', 'Test Pixel')
    phone.click('#pair-btn')
    phone.locator('.screen-title', has_text='Waiting for approval').wait_for(timeout=8000)
    print('after pair screen:', phone.locator('.screen-title').inner_text())
    phone.screenshot(path='e2e_phone_pending.png')

    host.wait_for_selector('.pending-item', timeout=8000)
    print('host pending:', host.locator('.pending-item').inner_text().replace('\n',' | '))
    host.click('[data-action="approve-device"]')
    phone.wait_for_selector('#dropzone', timeout=8000)
    phone.wait_for_timeout(600)
    print('phone main brand:', phone.locator('.brand-name').inner_text(), '| devices:', phone.locator('#device-list').inner_text().replace('\n',' | ')[:160])
    phone.screenshot(path='e2e_phone_main.png', full_page=True)

    # ---- text share host -> phone
    host.fill('#text-input', 'Hello from the Windows PC 👋\nline 2')
    host.click('[data-action="send-text"]')
    phone.wait_for_selector('.text-msg', timeout=6000)
    txt = phone.locator('.text-body').first.inner_text()
    print('phone got text:', repr(txt))
    assert 'Hello from the Windows PC' in txt
    phone.click('[data-action="copy-text"]')
    phone.wait_for_timeout(500)
    print('phone copy toast:', phone.locator('#toasts').inner_text().replace('\n',' | '))

    # ---- host sends 2 files -> phone (multi-file sequence)
    # Only the phone is connected, so it should already be auto-selected.
    if host.locator('[data-action="toggle-recipient"].selected').count() == 0:
        host.click('[data-action="toggle-recipient"]')
    host.set_input_files('#file-input', [str(work/'alpha.txt'), str(work/'beta.bin')])
    host.wait_for_selector('.tray-item')
    print('host tray summary:', host.locator('#tray-summary').inner_text())
    host.click('#send-btn')
    phone.wait_for_selector('.approval-card.client-offer', timeout=10000)
    print('phone offer:', phone.locator('.approval-card.client-offer').inner_text().replace('\n',' | ')[:220])
    phone.screenshot(path='e2e_phone_offer.png')
    downloads = []
    def on_dl(d):
        path = work / ('dl_' + d.suggested_filename)
        d.save_as(str(path))
        downloads.append((d.suggested_filename, path))
    phone.on('download', on_dl)
    phone.click('[data-action="accept-offer"]')
    deadline = time.time() + 40
    while time.time() < deadline and len(downloads) < 2:
        phone.wait_for_timeout(300)
        host.wait_for_timeout(100)
    print('downloads:', [(n, p.stat().st_size) for n,p in downloads])
    assert len(downloads) == 2, f'expected 2 downloads got {downloads}'
    assert (work/'dl_alpha.txt').read_text() == 'hello alpha localdrop'
    assert (work/'dl_beta.bin').read_bytes() == (work/'beta.bin').read_bytes()
    phone.wait_for_timeout(1800)
    print('host send queue:', host.locator('#queue-list').inner_text().replace('\n',' | ')[:300])
    print('phone download queue:', phone.locator('#queue-list').inner_text().replace('\n',' | ')[:300])
    assert 'Delivered' in host.locator('#queue-list').inner_text()
    assert 'Downloaded' in phone.locator('#queue-list').inner_text()
    phone.screenshot(path='e2e_phone_downloaded.png', full_page=True)

    # ---- phone sends 6 files -> host => auto ZIP
    phone.set_input_files('#file-input', six)
    phone.wait_for_selector('.tray-item')
    print('phone tray note:', phone.locator('#tray-note').inner_text().replace('\n',' | '))
    phone.click('#send-btn')
    host.wait_for_selector('.approval-card', timeout=10000)
    print('host incoming prompt:', host.locator('.approval-card').first.inner_text().replace('\n',' | ')[:250])
    host.screenshot(path='e2e_host_approval.png', full_page=True)
    host.click('[data-action="accept-incoming"]')
    # wait for zip in Received newer than start
    start = time.time()
    zips = []
    deadline = time.time() + 60
    while time.time() < deadline:
        zips = sorted((DATA/'Received').glob('*.zip'), key=lambda x: x.stat().st_mtime)
        if zips and zips[-1].stat().st_mtime >= start - 2:
            break
        phone.wait_for_timeout(400); host.wait_for_timeout(200)
    print('received zips:', [(z.name, z.stat().st_size) for z in zips])
    assert zips, 'no zip received'
    z = zips[-1]
    with zipfile.ZipFile(z) as zf:
        names = zf.namelist()
        print('zip entries:', names)
        assert len(names) == 6
        assert zf.read('part-3.txt').decode().startswith('part 3 content')
    host.wait_for_timeout(1500)
    print('host queue after receive:', host.locator('#queue-list').inner_text().replace('\n',' | ')[:500])
    print('phone upload queue:', phone.locator('#queue-list').inner_text().replace('\n',' | ')[:400])
    assert 'Received' in host.locator('#queue-list').inner_text()
    assert 'SHA-256 verified' in host.locator('#queue-list').inner_text()
    host.screenshot(path='e2e_host_received.png', full_page=True)
    phone.screenshot(path='e2e_phone_uploaded.png', full_page=True)

    # ---- paste image on phone -> tray
    phone.evaluate("""() => {
      const dt = new DataTransfer();
      const bytes = new Uint8Array([137,80,78,71,13,10,26,10,1,2,3,4]);
      const file = new File([bytes], 'screenshot.png', {type: 'image/png'});
      dt.items.add(file);
      const ev = new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true});
      document.dispatchEvent(ev);
    }""")
    phone.wait_for_timeout(600)
    print('phone tray after paste:', phone.locator('#tray').inner_text().replace('\n',' | '))
    assert 'pasted-' in phone.locator('#tray').inner_text()

    # ---- QR/token link auto-registers without manual token entry
    qr_ctx = browser.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True,
        user_agent='Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36')
    qrpage = qr_ctx.new_page()
    qr_errors = []
    qrpage.on('console', lambda m: qr_errors.append((m.type, m.text)) if m.type == 'error' else None)
    qrpage.goto(f'http://{LAN}:{PORT}/?token={token}', wait_until='networkidle')
    qrpage.locator('.screen-title', has_text='Waiting for approval').wait_for(timeout=8000)
    print('QR link auto-registered:', qrpage.locator('.screen-sub').inner_text()[:80].replace('\n',' '))
    print('QR page errors:', qr_errors)
    qr_ctx.close()

    # ---- diagnostics visible
    print('phone diag:', phone.locator('#diag-body').inner_text().replace('\n',' | ')[:220])
    print('HOST ERRORS:', host_errors)
    print('PHONE ERRORS:', phone_errors)
    browser.close()
print('E2E_OK')
try:
    server_proc.wait(timeout=12)
except Exception:
    server_proc.terminate()
