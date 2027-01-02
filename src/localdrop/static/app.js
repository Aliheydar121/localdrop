/* LocalDrop frontend — vanilla JS, no external dependencies. */
(function () {
  'use strict';

  var app = document.getElementById('app');
  var toastsEl = document.getElementById('toasts');

  var S = {
    screen: 'boot',
    role: null,
    state: null,
    serverInfo: null,
    deviceId: null,
    deviceName: '',
    mainBuilt: false,
    pollTimer: null,
    pollingBusy: false,
    pollFailures: 0,
    pendingKey: '',
    pairMessage: '',
    selectedRecipients: new Set(),
    recipientOptOut: new Set(),
    lastAvailableKey: '',
    tray: [],
    trayFolder: false,
    creatingTransfer: false,
    texts: [],
    textsVersion: -1,
    fetchingTexts: false,
    localProgress: new Map(),
    uploadMeta: new Map(),
    uploadErrors: new Map(),
    uploading: new Set(),
    autoDownload: new Set(),
    triggering: new Map(),
    sse: null,
    qrIp: null,
    lastQrSrc: '',
    lastIpOptionsKey: '',
    logOpen: false,
    logText: '',
    queueRenderScheduled: false,
    hostStopping: false
  };

  var STATUS_META = {
    awaiting_approval: { cls: 'st-wait', label: 'Waiting for approval' },
    awaiting_confirmation: { cls: 'st-wait', label: 'Waiting for confirmation' },
    accepted: { cls: 'st-wait', label: 'Ready' },
    uploading: { cls: 'st-active', label: 'Uploading' },
    staging: { cls: 'st-active', label: 'Preparing' },
    finalizing: { cls: 'st-active', label: 'Packaging' },
    downloading: { cls: 'st-active', label: 'Downloading' },
    completed: { cls: 'st-ok', label: 'Completed' },
    declined: { cls: 'st-err', label: 'Declined' },
    failed: { cls: 'st-err', label: 'Failed' },
    interrupted: { cls: 'st-err', label: 'Interrupted' },
    cancelled: { cls: 'st-muted', label: 'Cancelled' },
    expired: { cls: 'st-muted', label: 'Expired' }
  };

  // ------------------------------------------------------------------ utils
  function $(sel, root) { return (root || document).querySelector(sel); }
  function $all(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function fmtBytes(n) {
    n = Number(n) || 0;
    if (n < 1024) return Math.round(n) + ' B';
    var units = ['KB', 'MB', 'GB', 'TB'];
    var v = n / 1024;
    var i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return (v >= 100 ? v.toFixed(0) : v.toFixed(v >= 10 ? 1 : 2)) + ' ' + units[i];
  }
  function fmtSpeed(bps) {
    if (!bps || bps <= 0) return '—';
    return fmtBytes(bps) + '/s';
  }
  function fmtEta(sec) {
    if (sec == null || !isFinite(sec) || sec <= 0) return '—';
    sec = Math.ceil(sec);
    if (sec < 60) return sec + 's';
    var m = Math.floor(sec / 60), s = sec % 60;
    if (m < 60) return m + 'm ' + s + 's';
    return Math.floor(m / 60) + 'h ' + (m % 60) + 'm';
  }
  function fmtUptime(sec) {
    sec = Math.max(0, Math.floor(Number(sec) || 0));
    if (sec < 60) return sec + 's';
    var m = Math.floor(sec / 60);
    if (m < 60) return m + 'm ' + (sec % 60) + 's';
    var h = Math.floor(m / 60);
    if (h < 24) return h + 'h ' + (m % 60) + 'm';
    return Math.floor(h / 24) + 'd ' + (h % 24) + 'h';
  }
  function fmtClock(ts) {
    if (!ts) return '';
    try {
      return new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    } catch (e) { return ''; }
  }
  function fmtShortTime(ts) {
    if (!ts) return '';
    try {
      return new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    } catch (e) { return ''; }
  }
  function fmtTime(ts) { return fmtShortTime(ts); }
  function basename(p) {
    if (!p) return '';
    var parts = String(p).split(/[\\/]/);
    return parts[parts.length - 1];
  }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  // Avoid replacing DOM nodes (and losing clicks/focus) when the markup is unchanged.
  function setHtml(el, html) {
    if (!el || el.innerHTML === html) return false;
    el.innerHTML = html;
    return true;
  }
  function plural(n, one, many) { return n === 1 ? one : (many || one + 's'); }
  function platformIcon(platform) {
    var p = String(platform || '').toLowerCase();
    if (p === 'android' || p === 'ios') {
      return '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="2.5" width="10" height="19" rx="2.2"/><path d="M11 18.5h2"/></svg>';
    }
    return '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4.5" width="18" height="12" rx="2"/><path d="M8 20h8M12 16.5V20"/></svg>';
  }
  function logoSvg(size) {
    var s = size || 34;
    return '<svg width="' + s + '" height="' + s + '" viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="9" fill="#4f46e5"/><path d="M16 5.5c3.7 4.4 6.8 7.7 6.8 11.8A6.8 6.8 0 0 1 16 24.1a6.8 6.8 0 0 1-6.8-6.8C9.2 13.2 12.3 9.9 16 5.5z" fill="#ffffff"/><path d="M16 11.2v8.8m0 0l-3.2-3.2m3.2 3.2l3.2-3.2" fill="none" stroke="#4f46e5" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  }
  var ICON_UPLOAD = '<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4m0 0L7 9m5-5l5 5"/><path d="M4 16.5v2A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5v-2"/></svg>';
  var ICON_DOWNLOAD = '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v12m0 0l-5-5m5 5l5-5"/><path d="M4 16.5v2A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5v-2"/></svg>';
  var ICON_SEND = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4m0 0L7 9m5-5l5 5"/><path d="M4 16.5v2A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5v-2"/></svg>';
  var ICON_RECV = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v12m0 0l-5-5m5 5l5-5"/><path d="M4 16.5v2A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5v-2"/></svg>';
  var ICON_FILE = '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/></svg>';
  var ICON_BELL = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8a6 6 0 1 0-12 0c0 6-2 7-2 7h16s-2-1-2-7"/><path d="M10.5 20a1.8 1.8 0 0 0 3 0"/></svg>';
  var ICON_CHECK = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7"/></svg>';

  function toast(message, type, ms) {
    if (!toastsEl) return;
    var el = document.createElement('div');
    el.className = 'toast ' + (type || 'info');
    el.textContent = message;
    toastsEl.appendChild(el);
    setTimeout(function () {
      el.classList.add('out');
      setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 300);
    }, ms || 3600);
  }

  function applyWidths(root) {
    $all('[data-width]', root || document).forEach(function (el) {
      var w = parseFloat(el.getAttribute('data-width'));
      if (!isFinite(w)) w = 0;
      el.style.width = Math.max(0, Math.min(100, w)) + '%';
    });
  }

  async function errorFromResponse(res) {
    var message = 'Request failed (' + res.status + ')';
    try {
      var data = await res.json();
      if (data && data.detail) {
        message = (typeof data.detail === 'string') ? data.detail : (data.detail.message || message);
      }
    } catch (e) { /* ignore */ }
    var err = new Error(message);
    err.status = res.status;
    err.fatal = res.status >= 400 && res.status < 500 && res.status !== 408 && res.status !== 429;
    return err;
  }

  async function api(path, opts) {
    opts = opts || {};
    var init = {
      method: opts.method || 'GET',
      headers: Object.assign({}, opts.headers || {}),
      cache: 'no-store',
      credentials: 'same-origin'
    };
    if (opts.body !== undefined) {
      if (typeof opts.body === 'string') {
        init.body = opts.body;
      } else {
        init.body = JSON.stringify(opts.body);
        if (!init.headers['Content-Type']) init.headers['Content-Type'] = 'application/json';
      }
    }
    var res;
    try {
      res = await fetch(path, init);
    } catch (e) {
      var ne = new Error('Cannot reach LocalDrop. Check the network connection.');
      ne.network = true;
      throw ne;
    }
    var data = null;
    var ct = res.headers.get('content-type') || '';
    if (ct.indexOf('application/json') !== -1) {
      try { data = await res.json(); } catch (e) { data = null; }
    }
    if (!res.ok) {
      var detail = (data && data.detail) || {};
      var err = new Error((typeof detail === 'string' ? detail : detail.message) || ('Request failed (' + res.status + ')'));
      err.status = res.status;
      err.code = (detail && detail.code) || 'error';
      throw err;
    }
    return data;
  }

  // ------------------------------------------------------------------ polling / lifecycle
  function stopPolling() {
    if (S.pollTimer) { clearInterval(S.pollTimer); S.pollTimer = null; }
  }

  function closePresence() {
    if (S.sse) {
      try { S.sse.close(); } catch (e) { /* ignore */ }
      S.sse = null;
    }
  }

  function startPolling() {
    stopPolling();
    var tick = async function () {
      if (!S.pollTimer || S.pollingBusy) return;
      if (S.screen === 'pairing' || S.screen === 'stopped' || S.screen === 'boot') return;
      S.pollingBusy = true;
      try {
        var st = await api('/api/state');
        S.pollFailures = 0;
        updateConnBanner(false);
        handleState(st);
      } catch (e) {
        if (e.status === 401) {
          if (e.code === 'device_unknown' && S.role === 'client') {
            try {
              await clientHello();
            } catch (e2) {
              handlePairingLost(e2.message);
            }
          } else {
            handlePairingLost();
          }
        } else if (e.network) {
          S.pollFailures++;
          if (S.pollFailures >= 3) {
            if (S.role === 'host') {
              if (!S.hostStopping) showStopped('LocalDrop has stopped or can no longer be reached.');
              return;
            }
            updateConnBanner(true);
          }
        } else if (e.status === 403 && (e.code === 'approval_pending' || e.code === 'approval_rejected')) {
          // Next poll will show the appropriate screen.
        } else {
          console.warn('LocalDrop state error:', e.message);
        }
      } finally {
        S.pollingBusy = false;
      }
    };
    S.pollTimer = setInterval(tick, 900);
    tick();
  }

  function updateConnBanner(show) {
    var el = document.getElementById('conn-banner');
    if (el) el.classList.toggle('hidden', !show);
  }

  function handlePairingLost(message) {
    stopPolling();
    closePresence();
    if (S.role === 'host') {
      showStopped('This LocalDrop session is no longer active. Start LocalDrop.exe again on the Windows PC.');
    } else {
      showPairing(message || 'The connection to the host was reset. Scan the new QR code or enter the new pairing token shown on the Windows PC.');
    }
  }

  async function refreshStateQuiet() {
    try {
      var st = await api('/api/state');
      handleState(st);
      return st;
    } catch (e) {
      return null;
    }
  }

  function handleState(st) {
    if (!st || !st.role) return;
    if (S.role === 'host' && st.role === 'host') {
      S.state = st;
      S.serverInfo = st.server;
      pruneRecipients();
      reconcileUploads();
      renderHostUI();
      maybeFetchTexts(st.texts_version);
      return;
    }
    if (S.role === 'client') {
      if (st.role !== 'client') return;
      if (st.device_status !== 'approved') {
        S.state = st;
        if (st.device_status === 'pending') showPendingScreen(st);
        else if (st.device_status === 'rejected') showRejectedScreen(st);
        return;
      }
      var first = !S.mainBuilt || S.screen !== 'main';
      S.state = st;
      S.serverInfo = st.server;
      if (first) {
        S.screen = 'main';
        if (!S.mainBuilt) buildMainShell('client');
      }
      reconcileDownloads();
      reconcileUploads();
      renderClientUI();
      maybeFetchTexts(st.texts_version);
    }
  }

  // ------------------------------------------------------------------ boot / pairing / screens
  function defaultDeviceName() {
    var ua = navigator.userAgent || '';
    var plat = /Android/i.test(ua) ? 'Android' : (/Windows/i.test(ua) ? 'Windows PC' : (/iPhone|iPad/i.test(ua) ? 'iPhone' : (/Mac/i.test(ua) ? 'Mac' : 'My device')));
    var br = /Edg\//.test(ua) ? 'Edge' : (/Chrome\//.test(ua) ? 'Chrome' : (/Firefox\//.test(ua) ? 'Firefox' : (/Safari\//.test(ua) ? 'Safari' : 'Browser')));
    return plat + (br ? ' · ' + br : '');
  }

  function showPairing(message) {
    stopPolling();
    closePresence();
    S.screen = 'pairing';
    S.role = null;
    S.mainBuilt = false;
    var savedName = '';
    try { savedName = localStorage.getItem('ld_device_name') || ''; } catch (e) { /* ignore */ }
    var msg = message || S.pairMessage || '';
    S.pairMessage = '';
    app.innerHTML =
      '<div class="screen"><div class="screen-card">' +
        '<div class="screen-logo">' + logoSvg(46) + '</div>' +
        '<h1 class="screen-title">Connect to LocalDrop</h1>' +
        '<p class="screen-sub">Enter the pairing token shown on the Windows PC. Both devices must be on the same local network.</p>' +
        '<div class="field-row"><label class="label" for="pair-token-input">Pairing token</label>' +
          '<input id="pair-token-input" class="input" type="text" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="Paste the token or link" maxlength="300"></div>' +
        '<div class="field-row"><label class="label" for="pair-name-input">Device name (optional)</label>' +
          '<input id="pair-name-input" class="input" type="text" maxlength="40" placeholder="' + esc(defaultDeviceName()) + '" value="' + esc(savedName) + '"></div>' +
        '<div id="pair-error" class="error-text' + (msg ? '' : ' hidden') + '">' + esc(msg) + '</div>' +
        '<button class="btn btn-primary btn-block pair-btn" id="pair-btn" data-action="pair-submit">Connect</button>' +
        '<p class="screen-foot">You can also scan the QR code with your camera. The host PC must approve this device before files can be sent.</p>' +
      '</div></div>';
    var input = document.getElementById('pair-token-input');
    if (input) {
      input.focus();
      input.addEventListener('keydown', function (e) { if (e.key === 'Enter') submitPair(); });
    }
    var nameInput = document.getElementById('pair-name-input');
    if (nameInput) nameInput.addEventListener('keydown', function (e) { if (e.key === 'Enter') submitPair(); });
  }

  async function submitPair() {
    var input = document.getElementById('pair-token-input');
    var nameInput = document.getElementById('pair-name-input');
    var errEl = document.getElementById('pair-error');
    var btn = document.getElementById('pair-btn');
    if (!input || !btn) return;
    var raw = input.value.trim();
    if (!raw) { showPairError('Enter the pairing token shown on the Windows PC.'); return; }
    // Accept a pasted full link as a convenience.
    var token = raw;
    if (/^https?:\/\//i.test(raw)) {
      try {
        var u = new URL(raw);
        token = u.searchParams.get('token') || u.searchParams.get('t') || raw;
      } catch (e) { /* use raw */ }
    }
    var name = nameInput ? nameInput.value.trim() : '';
    btn.disabled = true;
    btn.textContent = 'Connecting…';
    if (errEl) errEl.classList.add('hidden');
    try {
      await api('/api/pair', { method: 'POST', body: { token: token } });
      try { if (name) localStorage.setItem('ld_device_name', name); } catch (e) { /* ignore */ }
      S.deviceName = name;
      await clientHello({ name: name });
      S.role = 'client';
      S.screen = 'pending';
      S.pendingKey = '';
      startPolling();
    } catch (e) {
      showPairError(e.message || 'Could not connect. Check the token and try again.');
      btn.disabled = false;
      btn.textContent = 'Connect';
    }
  }

  function showPairError(msg) {
    var errEl = document.getElementById('pair-error');
    if (errEl) { errEl.textContent = msg; errEl.classList.remove('hidden'); }
    else toast(msg, 'err');
  }

  async function clientHello(extra) {
    extra = extra || {};
    var deviceId = '';
    try { deviceId = localStorage.getItem('ld_device_id') || ''; } catch (e) { /* ignore */ }
    var savedName = '';
    try { savedName = localStorage.getItem('ld_device_name') || ''; } catch (e) { /* ignore */ }
    var headers = {};
    if (deviceId) headers['X-Device-Id'] = deviceId;
    var body = { name: (extra.name !== undefined ? extra.name : (S.deviceName || savedName)) };
    if (extra.retry) body.retry = true;
    var res = await api('/api/client/hello', { method: 'POST', headers: headers, body: body });
    if (res.device_id) {
      try { localStorage.setItem('ld_device_id', res.device_id); } catch (e) { /* ignore */ }
      S.deviceId = res.device_id;
    }
    return res;
  }

  function showPendingScreen(st) {
    var name = (st.device && st.device.name) || S.deviceName || 'This device';
    var ip = (st.device && st.device.ip) || '';
    var key = 'pending|' + name + '|' + ip;
    if (S.screen === 'pending' && S.pendingKey === key) return;
    S.mainBuilt = false;
    S.screen = 'pending';
    S.pendingKey = key;
    app.innerHTML =
      '<div class="screen"><div class="screen-card center">' +
        '<div class="screen-logo">' + logoSvg(46) + '</div>' +
        '<h1 class="screen-title">Waiting for approval</h1>' +
        '<p class="screen-sub">Ask the host to approve <strong>' + esc(name) + '</strong> on the Windows PC. This page will continue automatically.</p>' +
        '<div class="screen-actions"><div class="spinner"></div></div>' +
        '<div class="screen-actions"><span class="chip chip-warn">' + esc(name) + (ip ? ' · ' + esc(ip) : '') + '</span></div>' +
        '<p class="screen-foot">Connected to ' + esc(st.host_label || st.host_name || 'the host PC') + '. Keep this page open.</p>' +
      '</div></div>';
  }

  function showRejectedScreen(st) {
    var name = (st.device && st.device.name) || S.deviceName || 'This device';
    var key = 'rejected|' + name;
    if (S.screen === 'rejected' && S.pendingKey === key) return;
    S.mainBuilt = false;
    S.screen = 'rejected';
    S.pendingKey = key;
    app.innerHTML =
      '<div class="screen"><div class="screen-card center">' +
        '<div class="screen-logo">' + logoSvg(46) + '</div>' +
        '<h1 class="screen-title">Request declined</h1>' +
        '<p class="screen-sub">The host declined the connection request for <strong>' + esc(name) + '</strong>. You can ask to join again.</p>' +
        '<button class="btn btn-primary btn-block" data-action="retry-join">Request access again</button>' +
        '<p class="screen-foot">Connected to ' + esc(st.host_label || st.host_name || 'the host PC') + '</p>' +
      '</div></div>';
  }

  function showStopped(message) {
    stopPolling();
    closePresence();
    S.screen = 'stopped';
    S.mainBuilt = false;
    app.innerHTML =
      '<div class="screen"><div class="screen-card center">' +
        '<div class="screen-logo">' + logoSvg(46) + '</div>' +
        '<h1 class="screen-title">LocalDrop has stopped</h1>' +
        '<p class="screen-sub">' + esc(message || 'The LocalDrop server is no longer running.') + '</p>' +
        '<p class="screen-sub">Start <strong>LocalDrop.exe</strong> again on the Windows PC to create a new session and pairing token.</p>' +
        '<button class="btn btn-secondary btn-block" data-action="reload-page">Reload page</button>' +
      '</div></div>';
  }

  async function handleBootError(e) {
    if (e && e.network) {
      showStopped('The LocalDrop server is not reachable. It may have been stopped, or this device is not on the same network.');
      return;
    }
    if (e && e.status === 401 && e.code === 'device_unknown') {
      // Opened from a QR/manual token link: register this browser and wait for host approval.
      S.role = 'client';
      try {
        await clientHello();
        S.screen = 'pending';
        S.pendingKey = '';
        startPolling();
      } catch (e2) {
        S.role = null;
        showPairing(e2 && e2.status === 401 ? 'The pairing link is invalid or has expired. Scan the current QR code or enter the token shown on the Windows PC.' : (e2 && e2.message) || '');
      }
      return;
    }
    if (e && e.status === 401) {
      showPairing();
      return;
    }
    showPairing(e && e.message ? e.message : '');
  }

  async function boot() {
    if (location.search.indexOf('pair=invalid') !== -1) {
      S.pairMessage = 'That pairing link is invalid or has expired. Scan the current QR code or enter the token shown on the Windows PC.';
    }
    if (location.search) {
      try { history.replaceState(null, '', location.pathname); } catch (e) { /* ignore */ }
    }
    try {
      var session = await api('/api/session');
      if (session.role === 'host') {
        enterHost();
      } else if (session.role === 'client') {
        S.role = 'client';
        S.deviceName = (session.device && session.device.name) || '';
        S.deviceId = session.device_id;
        S.screen = 'pending';
        if (session.device_status === 'unregistered') {
          // Arrived from a QR/manual token link: register this browser and wait for host approval.
          try {
            await clientHello();
          } catch (helloErr) {
            S.role = null;
            showPairing(helloErr && helloErr.status === 401
              ? 'The pairing link is invalid or has expired. Scan the current QR code or enter the token shown on the Windows PC.'
              : ((helloErr && helloErr.message) || ''));
            return;
          }
        } else if (session.device_status === 'approved') {
          S.screen = 'main';
          S.mainBuilt = true;
          buildMainShell('client');
          renderClientHeader();
        }
        startPolling();
      } else {
        showPairing();
      }
    } catch (e) {
      await handleBootError(e);
    }
  }

  function enterHost() {
    S.role = 'host';
    S.screen = 'main';
    S.deviceId = 'host';
    S.mainBuilt = true;
    S.pendingKey = '';
    buildMainShell('host');
    renderMainScaffold();
    startHostPresence();
    startPolling();
  }

  function startHostPresence() {
    closePresence();
    try {
      var es = new EventSource('/api/host/presence');
      S.sse = es;
      es.onerror = function () { /* EventSource reconnects automatically */ };
    } catch (e) { /* ignore */ }
  }

  // ------------------------------------------------------------------ shell
  function connectionCardHost() {
    return '<section class="card connection-card">' +
      '<div class="card-head"><h2>Connect a device</h2><span id="srv-status" class="chip chip-ok">Server running</span></div>' +
      '<div class="qr-wrap" id="qr-box"><div class="qr-placeholder">Loading QR code…</div></div>' +
      '<p class="hint">Scan with your Android camera or open the address below in Chrome on any device connected to the same network.</p>' +
      '<div class="field-row"><span class="field-label">Address &amp; port</span>' +
        '<div class="copy-row"><code id="pair-url">…</code><button class="btn btn-ghost btn-sm" data-action="copy-url">Copy</button></div></div>' +
      '<div class="field-row"><span class="field-label">Pairing token</span>' +
        '<div class="copy-row"><code id="pair-token">…</code><button class="btn btn-ghost btn-sm" data-action="copy-token">Copy</button></div></div>' +
      '<div class="field-row" id="ip-select-wrap"><label class="field-label" for="ip-select">Network interface for QR code</label><select id="ip-select"></select></div>' +
      '<div class="field-row"><button class="btn btn-secondary btn-sm btn-block" data-action="copy-link">Copy full pairing link</button></div>' +
      '<div id="network-warning" class="alert alert-warn hidden"></div>' +
      '</section>';
  }

  function clientInfoCard() {
    return '<section class="card connection-card">' +
      '<div class="card-head"><h2>Connection</h2><span class="chip chip-ok">Connected</span></div>' +
      '<div id="client-info-body"></div>' +
      '</section>';
  }

  function devicesCard() {
    return '<section class="card devices-card">' +
      '<div class="card-head"><h2>Connected devices</h2><span id="device-count" class="muted"></span></div>' +
      '<div id="pending-list" class="pending-list"></div>' +
      '<ul id="device-list" class="device-list"></ul>' +
      '</section>';
  }

  function textCard() {
    return '<section class="card text-card">' +
      '<div class="card-head"><h2>Clipboard &amp; text</h2><span class="muted">Paste images with Ctrl + V</span></div>' +
      '<div class="text-send-row">' +
        '<textarea id="text-input" rows="2" maxlength="4000" placeholder="Type or paste text to share with connected devices…"></textarea>' +
        '<button class="btn btn-primary" data-action="send-text">Send text</button>' +
      '</div>' +
      '<div id="text-feed" class="text-feed"></div>' +
      '</section>';
  }

  function sendCard(role) {
    var isHost = role === 'host';
    return '<section class="card send-card">' +
      '<div class="card-head"><h2>' + (isHost ? 'Send files' : 'Send files to Windows PC') + '</h2><span class="muted" id="send-hint">' + (isHost ? 'Up to 5 files stay separate; more are zipped automatically' : 'The host must approve each transfer') + '</span></div>' +
      (isHost ? '<div id="recipient-block"><span class="field-label">Recipients</span><div id="recipient-chips" class="chips"></div></div>' : '') +
      '<div id="dropzone" class="dropzone" tabindex="0" role="button" aria-label="Choose files or drop them here">' +
        '<div class="dropzone-icon">' + ICON_UPLOAD + '</div>' +
        '<div><strong>Drop files here</strong><span>or click to choose files</span></div>' +
      '</div>' +
      '<div class="send-tools">' +
        '<button class="btn btn-secondary" data-action="pick-files">Choose files</button>' +
        '<button class="btn btn-secondary" data-action="pick-folder">Choose folder</button>' +
      '</div>' +
      '<p class="hint send-hint">Folders are zipped automatically in Chrome, Edge or Brave. If folder selection is unavailable, zip the folder yourself and send the .zip file.</p>' +
      '<input id="file-input" type="file" multiple class="hidden" aria-hidden="true">' +
      '<input id="folder-input" type="file" webkitdirectory multiple class="hidden" aria-hidden="true">' +
      '<div id="tray" class="tray"></div>' +
      '<div id="tray-note"></div>' +
      '<div class="send-footer"><span id="tray-summary" class="muted">No files selected. You can also paste a screenshot.</span>' +
        '<button id="send-btn" class="btn btn-primary" data-action="send-files">Send</button></div>' +
      '</section>';
  }

  function queueCard() {
    return '<section class="card queue-card">' +
      '<div class="card-head"><h2>Transfers</h2><span id="queue-count" class="muted"></span></div>' +
      '<div id="queue-list" class="queue-list"></div>' +
      '</section>';
  }

  function diagCard() {
    var openAttr = (window.innerWidth > 700) ? ' open' : '';
    return '<details class="card diag-card full"' + openAttr + '><summary>Diagnostics &amp; troubleshooting</summary><div class="diag-body" id="diag-body"></div></details>';
  }

  function buildMainShell(role) {
    S.mainBuilt = true;
    var top =
      '<header class="topbar"><div class="topbar-inner">' +
        '<div class="brand">' + logoSvg(34) + '<div class="brand-text"><span class="brand-name">LocalDrop</span>' +
          '<span class="brand-sub" id="brand-sub">' + (role === 'host' ? 'Local file sharing · Host PC' : 'Local file sharing · Connected device') + '</span></div></div>' +
        '<div class="top-actions">' +
          (role === 'host'
            ? '<span class="role-badge">Host PC</span><button class="btn btn-danger-soft btn-sm" data-action="stop-host">Stop LocalDrop</button>'
            : '<span class="role-badge client" id="client-role-badge">Connected device</span>') +
        '</div>' +
      '</div></header>';
    var layout =
      '<div class="layout">' +
        '<div id="conn-banner" class="conn-banner hidden"><span class="spinner sm"></span><span>Connection lost — reconnecting…</span></div>' +
        '<div id="banners" class="banners"></div>' +
        '<div class="grid">' +
          '<div class="col side">' +
            (role === 'host' ? connectionCardHost() : clientInfoCard()) +
            devicesCard() +
            textCard() +
          '</div>' +
          '<div class="col main">' +
            sendCard(role) +
            queueCard() +
          '</div>' +
        '</div>' +
        diagCard() +
        '<div class="footer"><strong>LocalDrop</strong> · Local network only · No internet required · Transfers verified with SHA-256</div>' +
      '</div>';
    app.innerHTML = top + layout;

    var dz = document.getElementById('dropzone');
    if (dz) {
      dz.addEventListener('click', function () { var fi = document.getElementById('file-input'); if (fi) fi.click(); });
      dz.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); var fi = document.getElementById('file-input'); if (fi) fi.click(); }
      });
      ['dragenter', 'dragover'].forEach(function (ev) {
        dz.addEventListener(ev, function (e) { e.preventDefault(); e.stopPropagation(); dz.classList.add('dragover'); });
      });
      ['dragleave', 'drop'].forEach(function (ev) {
        dz.addEventListener(ev, function (e) { e.preventDefault(); e.stopPropagation(); dz.classList.remove('dragover'); });
      });
      dz.addEventListener('drop', function (e) {
        var files = e.dataTransfer && e.dataTransfer.files;
        if (files && files.length) addFiles(files, false);
      });
    }
    var textInput = document.getElementById('text-input');
    if (textInput) {
      textInput.addEventListener('keydown', function (e) {
        if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); sendText(); }
      });
    }
    renderTray();
  }

  function renderMainScaffold() {
    if (!S.mainBuilt) return;
    if (S.role === 'host') renderHostUI();
    else renderClientUI();
  }

  // ------------------------------------------------------------------ rendering: host
  function pruneRecipients() {
    if (!S.state) return;
    var availList = (S.state.devices || []).filter(function (d) {
      return d.role === 'client' && d.status === 'approved' && d.online;
    });
    var available = new Set(availList.map(function (d) { return d.id; }));
    var key = availList.map(function (d) { return d.id; }).sort().join(',');
    if (key !== S.lastAvailableKey) {
      S.lastAvailableKey = key;
      S.recipientOptOut.clear();
    }
    Array.from(S.selectedRecipients).forEach(function (id) {
      if (!available.has(id)) S.selectedRecipients.delete(id);
    });
    Array.from(S.recipientOptOut).forEach(function (id) {
      if (!available.has(id)) S.recipientOptOut.delete(id);
    });
    // With exactly one available device, pre-select it so no extra click is needed.
    if (available.size === 1) {
      var onlyId = availList[0].id;
      if (!S.recipientOptOut.has(onlyId)) S.selectedRecipients.add(onlyId);
    }
  }

  function renderHostUI() {
    if (!S.mainBuilt) return;
    renderHostConnection();
    renderDevices();
    renderRecipients();
    renderHostBanners();
    renderQueue();
    renderDiagnostics();
    updateSendButton();
  }

  function renderHostConnection() {
    var info = S.serverInfo;
    if (!info) return;
    var pairIps = info.pair_ips || [];
    var primary = info.primary_ip || pairIps[0] || null;
    if (!pairIps.length) pairIps = [];
    if (!S.qrIp || pairIps.indexOf(S.qrIp) === -1) S.qrIp = primary || pairIps[0] || null;

    var urlEl = document.getElementById('pair-url');
    if (urlEl) urlEl.textContent = S.qrIp ? ('http://' + S.qrIp + ':' + info.port) : ('No LAN address · port ' + info.port);
    var tokenEl = document.getElementById('pair-token');
    if (tokenEl) tokenEl.textContent = info.token || '';

    var qrBox = document.getElementById('qr-box');
    if (qrBox) {
      var src = S.qrIp ? ('/api/host/qr.svg?ip=' + encodeURIComponent(S.qrIp)) : '';
      if (src !== S.lastQrSrc) {
        S.lastQrSrc = src;
        if (src) {
          qrBox.innerHTML = '<img id="qr-img" alt="QR code to connect to LocalDrop" src="' + esc(src) + '">';
          var img = document.getElementById('qr-img');
          if (img) {
            img.addEventListener('error', function () {
              qrBox.innerHTML = '<div class="qr-placeholder">Could not generate the QR code. Use the address and token below instead.</div>';
            });
          }
        } else {
          qrBox.innerHTML = '<div class="qr-placeholder">No active LAN address found. Connect this PC to Wi-Fi, Ethernet or a hotspot.</div>';
        }
      }
    }

    var selWrap = document.getElementById('ip-select-wrap');
    var sel = document.getElementById('ip-select');
    if (selWrap && sel) {
      if (pairIps.length > 1) {
        selWrap.classList.remove('hidden');
        var opts = (info.addresses || []).filter(function (a) { return pairIps.indexOf(a.ip) !== -1; });
        var key = opts.map(function (a) { return a.ip + '|' + a.name; }).join(';');
        if (key !== S.lastIpOptionsKey) {
          S.lastIpOptionsKey = key;
          sel.innerHTML = opts.map(function (a) {
            return '<option value="' + esc(a.ip) + '">' + esc(a.ip) + ' · ' + esc(a.name) + '</option>';
          }).join('');
        }
        if (S.qrIp) sel.value = S.qrIp;
      } else {
        selWrap.classList.add('hidden');
      }
    }

    var warn = document.getElementById('network-warning');
    if (warn) {
      if (info.network_warning) { warn.textContent = info.network_warning; warn.classList.remove('hidden'); }
      else warn.classList.add('hidden');
    }
  }

  function renderDevices() {
    var st = S.state;
    if (!st) return;
    var devices = st.devices || [];
    var pending = devices.filter(function (d) { return d.status === 'pending'; });
    var clients = devices.filter(function (d) { return d.role === 'client'; });
    var onlineClients = clients.filter(function (d) { return d.online; }).length;

    var countEl = document.getElementById('device-count');
    if (countEl) countEl.textContent = onlineClients ? (onlineClients + ' connected') : 'None connected';

    var pendingEl = document.getElementById('pending-list');
    if (pendingEl) {
      setHtml(pendingEl, pending.map(function (d) {
        return '<div class="pending-item">' +
          '<div class="device-icon">' + platformIcon(d.platform) + '</div>' +
          '<div class="device-info"><div class="device-name">' + esc(d.name) + '</div>' +
          '<div class="device-meta">' + esc(d.platform) + ' · ' + esc(d.browser) + (d.ip ? ' · ' + esc(d.ip) : '') + ' wants to connect</div></div>' +
          '<div class="pending-actions">' +
            '<button class="btn btn-ok btn-sm" data-action="approve-device" data-id="' + esc(d.id) + '">Approve</button>' +
            '<button class="btn btn-danger-soft btn-sm" data-action="reject-device" data-id="' + esc(d.id) + '">Reject</button>' +
          '</div></div>';
      }).join(''));
    }

    var listEl = document.getElementById('device-list');
    if (!listEl) return;
    var items = [];
    devices.filter(function (d) { return d.is_host; }).forEach(function (d) { items.push(deviceRow(d, true)); });
    clients.filter(function (d) { return d.status === 'approved'; }).forEach(function (d) { items.push(deviceRow(d, false)); });
    if (!items.length) {
      setHtml(listEl, '<li class="empty-hint">No devices connected yet. Scan the QR code with your phone to connect.</li>');
    } else {
      setHtml(listEl, items.join(''));
    }
  }

  function deviceRow(d, isHost) {
    var meta;
    if (isHost) {
      meta = 'Windows host · ' + esc(d.ip) + ' · Server running';
      return '<li class="device-item"><span class="device-dot online"></span>' +
        '<div class="device-icon">' + platformIcon('windows') + '</div>' +
        '<div class="device-info"><div class="device-name">' + esc(d.name) + ' <span class="device-tag">This PC</span></div>' +
        '<div class="device-meta">' + meta + '</div></div></li>';
    }
    meta = esc(d.platform) + ' · ' + esc(d.browser) + (d.ip ? ' · ' + esc(d.ip) : '') + ' · ' + (d.online ? 'Online' : 'Offline');
    return '<li class="device-item"><span class="device-dot ' + (d.online ? 'online' : 'offline') + '"></span>' +
      '<div class="device-icon">' + platformIcon(d.platform) + '</div>' +
      '<div class="device-info"><div class="device-name">' + esc(d.name) + '</div><div class="device-meta">' + meta + '</div></div>' +
      '<button class="btn btn-ghost btn-sm" data-action="remove-device" data-id="' + esc(d.id) + '" title="Disconnect this device">Disconnect</button></li>';
  }

  function renderRecipients() {
    var el = document.getElementById('recipient-chips');
    if (!el) return;
    var st = S.state;
    if (!st) return;
    var available = (st.devices || []).filter(function (d) {
      return d.role === 'client' && d.status === 'approved' && d.online;
    });
    if (!available.length) {
      setHtml(el, '<div class="empty-hint">No devices are connected yet. Scan the QR code with your phone, then approve it above.</div>');
      return;
    }
    setHtml(el, available.map(function (d) {
      var sel = S.selectedRecipients.has(d.id);
      return '<button class="chip-btn' + (sel ? ' selected' : '') + '" data-action="toggle-recipient" data-id="' + esc(d.id) + '" aria-pressed="' + (sel ? 'true' : 'false') + '">' +
        '<span class="check"></span><span class="dev-dot"></span><span>' + esc(d.name) + '</span></button>';
    }).join(''));
  }

  function filesSummary(files, packaged, archiveName) {
    var list = files || [];
    var names = list.slice(0, 4).map(function (f) { return basename(f.name); });
    var extra = list.length - names.length;
    var text = names.join(' · ') + (extra > 0 ? ' · +' + extra + ' more' : '');
    if (packaged) {
      return (archiveName ? '<strong>' + esc(archiveName) + '</strong> · ' : '') +
        list.length + ' ' + plural(list.length, 'file') + ' · ' + fmtBytes(list.reduce(function (a, f) { return a + (f.size || 0); }, 0)) +
        (list.length ? '<br><span class="muted">' + esc(text) + '</span>' : '');
    }
    return esc(text);
  }

  function renderHostBanners() {
    var el = document.getElementById('banners');
    if (!el) return;
    var requests = (S.state && S.state.incoming_requests) || [];
    setHtml(el, requests.map(function (job) {
      return '<div class="approval-card" role="alert">' +
        '<div class="approval-head"><div class="approval-icon">' + ICON_BELL + '</div>' +
          '<div><p class="approval-title">' + esc(job.sender_name) + ' wants to send you files</p>' +
          '<p class="approval-sub">' + job.files.length + ' ' + plural(job.files.length, 'file') + ' · ' + fmtBytes(job.total_size) + (job.packaged ? ' · will be packaged as a ZIP' : '') + '</p></div>' +
          '<span class="pulse-dot"></span></div>' +
        '<div class="approval-files">' + filesSummary(job.files, job.packaged, job.archive_name) + '</div>' +
        '<div class="approval-actions">' +
          '<button class="btn btn-primary" data-action="accept-incoming" data-id="' + esc(job.id) + '">Accept transfer</button>' +
          '<button class="btn btn-secondary" data-action="decline-incoming" data-id="' + esc(job.id) + '">Decline</button>' +
        '</div></div>';
    }).join(''));
  }

  function renderClientHeader() {
    var badge = document.getElementById('client-role-badge');
    if (badge) badge.textContent = 'Connected device';
    var sub = document.getElementById('brand-sub');
    if (sub && S.state && S.state.server) sub.textContent = 'Connected to ' + (S.state.server.host_label || 'Windows PC');
  }

  function renderClientUI() {
    if (!S.mainBuilt) return;
    renderClientHeader();
    renderClientInfo();
    renderDevicesForClient();
    renderClientBanners();
    renderQueue();
    renderDiagnostics();
    updateSendButton();
  }

  function renderClientInfo() {
    var el = document.getElementById('client-info-body');
    if (!el) return;
    var st = S.state || {};
    var info = st.server || {};
    var dev = st.device || {};
    el.innerHTML =
      '<div class="t-file-list info-rows">' +
        '<div class="t-file-row"><span class="device-dot online"></span><span class="name"><strong>Connected to ' + esc(info.host_label || info.host_name || 'Windows PC') + '</strong></span></div>' +
        '<div class="t-file-row"><span class="muted">This device</span><span class="name">' + esc(dev.name || S.deviceName || 'Device') + ' · ' + esc(dev.platform || '') + ' ' + esc(dev.browser || '') + '</span></div>' +
        '<div class="t-file-row"><span class="muted">Address</span><span class="name mono">' + esc(dev.ip || location.host) + '</span></div>' +
      '</div>' +
      '<div class="alert alert-info">Incoming files always ask for your confirmation first. Received files are verified with SHA-256 before they are marked complete.</div>';
  }

  function renderDevicesForClient() {
    var el = document.getElementById('device-list');
    if (!el) return;
    var devices = (S.state && S.state.devices) || [];
    var host = devices.filter(function (d) { return d.is_host; })[0];
    var clientCount = devices.filter(function (d) { return d.role === 'client' && d.online; }).length;
    var countEl = document.getElementById('device-count');
    if (countEl) countEl.textContent = (clientCount + 1) + ' on network';
    var list = [];
    if (host) list.push(deviceRow(host, true));
    devices.filter(function (d) { return d.role === 'client' && d.id !== S.deviceId; }).forEach(function (d) {
      var online = d.online;
      list.push('<li class="device-item"><span class="device-dot ' + (online ? 'online' : 'offline') + '"></span>' +
        '<div class="device-icon">' + platformIcon(d.platform) + '</div>' +
        '<div class="device-info"><div class="device-name">' + esc(d.name) + '</div>' +
        '<div class="device-meta">' + esc(d.platform) + ' · ' + esc(d.browser) + ' · ' + (online ? 'Online' : 'Offline') + '</div></div></li>');
    });
    var me = devices.filter(function (d) { return d.id === S.deviceId; })[0];
    if (me) {
      list.push('<li class="device-item"><span class="device-dot online"></span>' +
        '<div class="device-icon">' + platformIcon(me.platform) + '</div>' +
        '<div class="device-info"><div class="device-name">' + esc(me.name) + ' <span class="device-tag">This device</span></div>' +
        '<div class="device-meta">' + esc(me.platform) + ' · ' + esc(me.browser) + ' · ' + esc(me.ip || '') + '</div></div></li>');
    }
    var pendingEl = document.getElementById('pending-list');
    if (pendingEl) setHtml(pendingEl, '');
    setHtml(el, list.join('') || '<li class="empty-hint">No devices connected.</li>');
  }

  function renderClientBanners() {
    var el = document.getElementById('banners');
    if (!el) return;
    var offers = (S.state && S.state.offers) || [];
    var hostLabel = (S.state && S.state.server && S.state.server.host_label) || 'Windows PC';
    el.innerHTML = offers.map(function (rt) {
      return '<div class="approval-card client-offer" role="alert">' +
        '<div class="approval-head"><div class="approval-icon">' + ICON_BELL + '</div>' +
          '<div><p class="approval-title">' + esc(hostLabel) + ' wants to send you files</p>' +
          '<p class="approval-sub">' + rt.files.length + ' ' + plural(rt.files.length, 'file') + ' · ' + fmtBytes(rt.total_size) + (rt.packaged ? ' · delivered as a ZIP' : '') + '</p></div>' +
          '<span class="pulse-dot"></span></div>' +
        '<div class="approval-files">' + filesSummary(rt.files, rt.packaged, rt.archive_name) + '</div>' +
        '<div class="approval-actions">' +
          '<button class="btn btn-primary" data-action="accept-offer" data-id="' + esc(rt.id) + '">Accept &amp; download</button>' +
          '<button class="btn btn-secondary" data-action="decline-offer" data-id="' + esc(rt.id) + '">Decline</button>' +
        '</div></div>';
    }).join('');
  }

  // ------------------------------------------------------------------ queue rendering
  function findQueueItem(id) {
    if (!S.state || !S.state.queue) return null;
    for (var i = 0; i < S.state.queue.length; i++) {
      if (S.state.queue[i].id === id) return S.state.queue[i];
    }
    return null;
  }

  function mergeLocal(item) {
    if (item.kind !== 'stage' && item.kind !== 'upload') return item;
    var copy = Object.assign({}, item);
    var lp = S.localProgress.get(item.id);
    if (lp && (item.status === 'staging' || item.status === 'uploading' || item.status === 'finalizing')) {
      if (lp.status === 'finalizing' && item.status !== 'finalizing') {
        copy.status = 'finalizing';
        copy.progress = 100;
        copy.bytes = copy.total_size;
        copy.speed = 0;
        copy.eta = null;
        copy.current_phase = '';
      } else if (item.status !== 'finalizing') {
        copy.bytes = lp.bytes;
        copy.total_size = lp.total || copy.total_size;
        copy.progress = lp.progress;
        copy.speed = lp.speed;
        copy.eta = lp.eta;
        copy.current_file = lp.currentFile || copy.current_file;
        copy.current_phase = lp.phase || '';
      }
    }
    var le = S.uploadErrors.get(item.id);
    if (le && (copy.status === 'staging' || copy.status === 'uploading')) {
      copy.localError = le;
    }
    return copy;
  }

  function statusBadge(item, role) {
    var meta = STATUS_META[item.status] || { cls: 'st-muted', label: item.status };
    var label = meta.label;
    if (item.kind === 'download') {
      if (item.status === 'awaiting_confirmation') label = role === 'host' ? 'Awaiting recipient' : 'Action needed';
      else if (item.status === 'accepted') label = role === 'host' ? 'Accepted' : 'Ready to download';
      else if (item.status === 'downloading') label = role === 'host' ? 'Sending' : 'Downloading';
      else if (item.status === 'completed') label = role === 'host' ? 'Delivered' : 'Downloaded';
    } else if (item.kind === 'incoming') {
      if (item.status === 'awaiting_approval') label = 'Needs approval';
      else if (item.status === 'uploading') label = 'Receiving';
      else if (item.status === 'finalizing') label = 'Packaging';
      else if (item.status === 'completed') label = 'Received';
    } else if (item.kind === 'upload') {
      if (item.status === 'awaiting_approval') label = 'Awaiting host approval';
      else if (item.status === 'uploading') label = 'Uploading';
      else if (item.status === 'finalizing') label = 'Packaging';
      else if (item.status === 'completed') label = 'Received';
    } else if (item.kind === 'stage') {
      if (item.status === 'staging') label = 'Preparing';
      else if (item.status === 'finalizing') label = 'Packaging';
    }
    return '<span class="status-badge ' + meta.cls + '">' + esc(label) + '</span>';
  }

  function dirIcon(item, role) {
    var cls = 't-dir-icon';
    if (item.kind === 'incoming' || (item.kind === 'download' && role === 'client')) return cls + '">' + ICON_RECV;
    if (item.kind === 'upload' || item.kind === 'stage' || (item.kind === 'download' && role === 'host')) return cls + '">' + ICON_SEND;
    return cls + '">' + ICON_SEND;
  }

  function progressBlock(item) {
    var pct = Math.max(0, Math.min(100, Number(item.progress) || 0));
    var fillCls = '';
    if (item.status === 'completed') fillCls = 'ok';
    else if (item.status === 'failed' || item.status === 'declined' || item.status === 'interrupted') fillCls = 'err';
    else if (item.status === 'awaiting_approval' || item.status === 'awaiting_confirmation' || item.status === 'accepted') fillCls = 'wait';
    var metrics = [];
    metrics.push('<span><strong>' + fmtBytes(item.bytes) + '</strong> / ' + fmtBytes(item.total_size) + '</span>');
    metrics.push('<span>' + (item.status === 'completed' ? '100' : pct.toFixed(pct >= 10 ? 0 : 1)) + '%</span>');
    if (item.status === 'downloading' || item.status === 'uploading' || item.status === 'staging') {
      metrics.push('<span>' + fmtSpeed(item.speed) + '</span>');
      if (item.eta != null) metrics.push('<span>ETA ' + fmtEta(item.eta) + '</span>');
    }
    if (item.current_file) metrics.push('<span class="mono">' + esc(basename(item.current_file)) + '</span>');
    if (item.current_phase) metrics.push('<span>' + esc(item.current_phase) + '</span>');
    return '<div class="t-progress-wrap"><div class="progress"><div class="progress-fill ' + fillCls + '" data-width="' + pct + '"></div></div>' +
      '<div class="t-metrics">' + metrics.join('') + '</div></div>';
  }

  function fileListBlock(files, withStatus) {
    if (!files || !files.length) return '';
    return '<div class="t-file-list">' + files.map(function (f) {
      var statusMark = '';
      if (withStatus) statusMark = f.delivered ? '<span class="done">' + ICON_CHECK + '</span>' : '<span class="pending">○</span>';
      return '<div class="t-file-row"><span class="name">' + esc(basename(f.name)) + '</span><span class="sz">' + fmtBytes(f.size) + '</span>' + statusMark + '</div>';
    }).join('') + '</div>';
  }

  function renderQueue() {
    var list = document.getElementById('queue-list');
    if (!list || !S.state) return;
    var role = S.role;
    var items = (S.state.queue || []).map(mergeLocal);
    var countEl = document.getElementById('queue-count');
    if (countEl) countEl.textContent = items.length ? (items.length + ' ' + plural(items.length, 'item')) : '';
    if (!items.length) {
      setHtml(list, '<div class="queue-empty">No transfers yet. ' +
        (role === 'host' ? 'Add files above or wait for a device to send something.' : 'Send files or wait for the host to offer some.') + '</div>');
      return;
    }
    if (setHtml(list, items.map(function (item) { return queueItemHtml(item, role); }).join(''))) {
      applyWidths(list);
    }
  }

  function queueItemHtml(item, role) {
    var status = item.status;
    var cls = 't-item';
    if (status === 'completed') cls += ' ok';
    else if (status === 'failed' || status === 'declined' || status === 'interrupted') cls += ' err';
    else if (status === 'uploading' || status === 'downloading' || status === 'staging' || status === 'finalizing' || status === 'accepted') cls += ' active';

    var title = '';
    var sub = '';
    var filesLine = '';
    var body = '';
    var actions = '';
    var createdAt = item.created_at || 0;

    if (item.kind === 'incoming') {
      title = 'Receiving from ' + item.sender_name;
      sub = (item.packaged ? 'ZIP batch · ' : '') + item.files.length + ' ' + plural(item.files.length, 'file') + ' · ' + fmtTime(createdAt);
      filesLine = '<div class="t-files">' + filesSummary(item.files, item.packaged, item.archive_name) + '</div>';
      if (status === 'awaiting_approval') {
        body = '<div class="t-sub">Waiting for your approval. Accept to let the device upload its files.</div>';
        actions += '<button class="btn btn-primary btn-sm" data-action="accept-incoming" data-id="' + esc(item.id) + '">Accept</button>' +
          '<button class="btn btn-secondary btn-sm" data-action="decline-incoming" data-id="' + esc(item.id) + '">Decline</button>';
      } else {
        body += progressBlock(item);
        if (status === 'uploading') {
          actions += '<button class="btn btn-secondary btn-sm" data-action="cancel-incoming" data-id="' + esc(item.id) + '">Cancel</button>';
        }
      }
      if (status === 'completed') {
        body += '<div class="t-success">' + ICON_CHECK + ' Saved and verified with SHA-256</div>';
        if (item.final_files && item.final_files.length) {
          body += '<div class="t-file-list">' + item.final_files.map(function (f) {
            return '<div class="t-file-row"><span class="name">' + esc(f.name) + '</span><span class="sz">' + fmtBytes(f.size) + '</span></div>';
          }).join('') + '</div>';
        }
        actions += '<button class="btn btn-secondary btn-sm" data-action="open-folder" data-id="' + esc(item.id) + '">Open folder</button>';
      }
      if (item.error && status !== 'completed') body += '<div class="t-error">' + esc(item.error) + '</div>';
    } else if (item.kind === 'stage') {
      title = 'Preparing files for ' + (item.recipient_names || []).join(', ');
      sub = item.files.length + ' ' + plural(item.files.length, 'file') + ' · ' + fmtTime(createdAt) + (item.packaged ? ' · ZIP batch' : '');
      filesLine = '<div class="t-files">' + filesSummary(item.files, item.packaged, item.archive_name) + '</div>';
      body += progressBlock(item);
      if (item.localError) body += '<div class="t-error">' + esc(item.localError) + '</div>';
      if (item.error) body += '<div class="t-error">' + esc(item.error) + '</div>';
      if (item.localError) actions += '<button class="btn btn-secondary btn-sm" data-action="retry-upload" data-id="' + esc(item.id) + '">Retry upload</button>';
      if (status === 'staging' && !item.localError) actions += '<button class="btn btn-secondary btn-sm" data-action="cancel-outgoing" data-job="' + esc(item.id) + '">Cancel</button>';
      if (status === 'finalizing') body += '<div class="t-sub">Packaging and preparing recipient offers…</div>';
    } else if (item.kind === 'upload') {
      title = 'Sending to ' + ((S.state.server && S.state.server.host_label) || 'Windows PC');
      sub = item.files.length + ' ' + plural(item.files.length, 'file') + ' · ' + fmtTime(createdAt) + (item.packaged ? ' · ZIP batch' : '');
      filesLine = '<div class="t-files">' + filesSummary(item.files, item.packaged, item.archive_name) + '</div>';
      body += progressBlock(item);
      if (status === 'awaiting_approval') body += '<div class="t-sub">Waiting for the Windows PC to accept your transfer…</div>';
      if (item.localError) body += '<div class="t-error">' + esc(item.localError) + '</div>';
      if (item.error) body += '<div class="t-error">' + esc(item.error) + '</div>';
      if (item.localError) actions += '<button class="btn btn-secondary btn-sm" data-action="retry-upload" data-id="' + esc(item.id) + '">Retry upload</button>';
      if (status === 'awaiting_approval' || status === 'uploading') {
        actions += '<button class="btn btn-secondary btn-sm" data-action="cancel-transfer" data-id="' + esc(item.id) + '">Cancel</button>';
      }
      if (status === 'completed') body += '<div class="t-success">' + ICON_CHECK + ' Received by the host PC · SHA-256 verified</div>';
      if (status === 'finalizing') body += '<div class="t-sub">The host is packaging the received files…</div>';
    } else if (item.kind === 'download') {
      if (role === 'host') {
        title = 'Sending to ' + item.recipient_name;
        sub = (item.recipient_online ? 'Online' : 'Offline') + ' · ' + item.files.length + ' ' + plural(item.files.length, 'file') + ' · ' + fmtTime(createdAt) + (item.packaged ? ' · ZIP' : '');
        filesLine = '<div class="t-files">' + filesSummary(item.files, item.packaged, item.archive_name) + '</div>';
        if (status === 'awaiting_confirmation') body += '<div class="t-sub">Waiting for ' + esc(item.recipient_name) + ' to accept the transfer…</div>';
        else if (status === 'accepted') body += '<div class="t-sub">Accepted. The device is starting the download…</div>';
        body += progressBlock(item);
        if (status === 'completed') body += '<div class="t-success">' + ICON_CHECK + ' Delivered · SHA-256 verified</div>';
        if (item.error && status !== 'completed') body += '<div class="t-error">' + esc(item.error) + '</div>';
        if (status === 'awaiting_confirmation' || status === 'accepted' || status === 'downloading' || status === 'interrupted') {
          actions += '<button class="btn btn-secondary btn-sm" data-action="cancel-outgoing" data-job="' + esc(item.job_id) + '">Cancel</button>';
        }
        if (status === 'interrupted') actions += '<span class="copy-hint">The device can retry from its Transfers list.</span>';
      } else {
        title = 'From ' + ((S.state.server && S.state.server.host_label) || 'Windows PC');
        sub = (item.packaged ? 'ZIP batch · ' : '') + item.files.length + ' ' + plural(item.files.length, 'file') + ' · ' + fmtTime(createdAt);
        filesLine = '<div class="t-files">' + filesSummary(item.files, item.packaged, item.archive_name) + '</div>';
        if (status === 'awaiting_confirmation') {
          body += '<div class="t-sub">Confirm below to receive these files. Nothing is downloaded until you accept.</div>';
          actions += '<button class="btn btn-primary btn-sm" data-action="accept-offer" data-id="' + esc(item.id) + '">Accept &amp; download</button>' +
            '<button class="btn btn-secondary btn-sm" data-action="decline-offer" data-id="' + esc(item.id) + '">Decline</button>';
        } else if (status === 'accepted') {
          var remaining = item.files.filter(function (f) { return !f.delivered; }).length;
          body += progressBlock(item);
          body += '<div class="t-sub">' + remaining + ' ' + plural(remaining, 'file') + ' remaining. ' +
            (item.packaged ? 'The ZIP is saved to your browser downloads.' : 'Files are saved to your browser downloads folder.') + '</div>';
          actions += '<button class="btn btn-primary btn-sm" data-action="download-offer" data-id="' + esc(item.id) + '">Download' + (remaining > 1 ? ' remaining files' : '') + '</button>';
        } else {
          body += progressBlock(item);
          body += fileListBlock(item.files, true);
        }
        if (status === 'completed') body += '<div class="t-success">' + ICON_CHECK + ' Downloaded · SHA-256 verified</div>';
        if (item.error && status !== 'completed') body += '<div class="t-error">' + esc(item.error) + '</div>';
        if (status === 'interrupted') actions += '<button class="btn btn-primary btn-sm" data-action="retry-offer" data-id="' + esc(item.id) + '">Retry download</button>';
      }
    }

    return '<div class="' + cls + '">' +
      '<div class="t-head"><div class="' + dirIcon(item, role) + '</div>' +
        '<div class="t-titles"><div class="t-title">' + esc(title) + '</div><div class="t-sub">' + esc(sub) + '</div></div>' +
        statusBadge(item, role) + '</div>' +
      filesLine + body +
      (actions ? '<div class="t-actions">' + actions + '</div>' : '') +
      '</div>';
  }

  function scheduleQueueRender() {
    if (S.queueRenderScheduled) return;
    S.queueRenderScheduled = true;
    setTimeout(function () {
      S.queueRenderScheduled = false;
      if (S.screen === 'main') renderQueue();
      updateSendButton();
    }, 120);
  }

  // ------------------------------------------------------------------ tray / recipients
  function addFiles(fileList, isFolder) {
    if (S.screen !== 'main') return;
    var arr = Array.prototype.slice.call(fileList || []);
    if (!arr.length) return;
    var added = 0;
    arr.forEach(function (file) {
      if (!file || typeof file.name !== 'string') return;
      // Skip directory placeholders that some browsers include as 0-byte nameless entries.
      if (!file.name && !file.size) return;
      var rel = file.webkitRelativePath || file.name;
      S.tray.push({ file: file, name: file.name || rel, relPath: rel, size: file.size || 0, isFolder: !!isFolder });
      added++;
    });
    if (isFolder && added) S.trayFolder = true;
    if (added) {
      toast(added + ' ' + plural(added, 'file') + ' added.', 'ok', 2200);
      renderTray();
      updateSendButton();
    }
  }

  function trayNeedsZip() {
    if (!S.tray.length) return false;
    if (S.tray.length > 5 || S.trayFolder) return true;
    return S.tray.some(function (t) { return String(t.relPath || '').indexOf('/') !== -1; });
  }

  function trayArchiveName() {
    if (!S.tray.length) return null;
    var hasRel = S.tray.some(function (t) { return String(t.relPath || '').indexOf('/') !== -1; });
    if (!hasRel) return null;
    var allNested = S.tray.every(function (t) { return String(t.relPath || '').indexOf('/') !== -1; });
    var roots = {};
    S.tray.forEach(function (t) {
      var r = String(t.relPath || '').split('/')[0];
      if (r) roots[r] = true;
    });
    var keys = Object.keys(roots);
    if (allNested && keys.length === 1) return keys[0] + '.zip';
    return null;
  }

  function renderTray() {
    var trayEl = document.getElementById('tray');
    if (!trayEl) return;
    if (!S.tray.length) {
      trayEl.innerHTML = '';
    } else {
      trayEl.innerHTML = S.tray.map(function (t, idx) {
        var label = t.relPath && t.relPath !== t.name && t.relPath.indexOf('/') !== -1 ? t.relPath : t.name;
        return '<div class="tray-item"><span class="tray-file-icon">' + ICON_FILE + '</span>' +
          '<span class="tray-name" title="' + esc(label) + '">' + esc(label) + '</span>' +
          '<span class="tray-size">' + fmtBytes(t.size) + '</span>' +
          '<button class="tray-remove" data-action="remove-tray" data-index="' + idx + '" title="Remove" aria-label="Remove file">×</button></div>';
      }).join('');
    }
    var noteEl = document.getElementById('tray-note');
    if (noteEl) {
      if (S.tray.length && trayNeedsZip()) {
        var archive = trayArchiveName();
        var reason = S.tray.length > 5 ? 'More than 5 files are automatically packaged into one ZIP.' : 'Folder contents are automatically packaged into one ZIP.';
        noteEl.innerHTML = '<div class="alert alert-info tray-note">' + reason +
          (archive ? ' Archive: <strong>' + esc(archive) + '</strong>' : ' Archive name is chosen automatically when sending.') + '</div>';
      } else {
        noteEl.innerHTML = '';
      }
    }
    var summary = document.getElementById('tray-summary');
    if (summary) {
      if (!S.tray.length) {
        summary.textContent = 'No files selected. You can also paste a screenshot.';
      } else {
        var total = S.tray.reduce(function (a, t) { return a + (t.size || 0); }, 0);
        summary.textContent = S.tray.length + ' ' + plural(S.tray.length, 'file') + ' · ' + fmtBytes(total) +
          (trayNeedsZip() ? ' · ZIP' : ' · ' + plural(S.tray.length, 'separate transfer'));
      }
    }
    updateSendButton();
  }

  function updateSendButton() {
    var btn = document.getElementById('send-btn');
    if (!btn) return;
    if (S.creatingTransfer) {
      btn.disabled = true;
      btn.textContent = 'Preparing…';
      return;
    }
    if (S.role === 'host') {
      var n = S.selectedRecipients.size;
      btn.disabled = !S.tray.length || n === 0;
      btn.textContent = n > 0 ? ('Send to ' + n + ' ' + plural(n, 'device')) : 'Send files';
    } else {
      btn.disabled = !S.tray.length;
      btn.textContent = 'Send to Windows PC';
    }
  }

  function buildFilesPayload() {
    return S.tray.map(function (t) {
      return { name: t.name, rel_path: t.relPath, size: t.size };
    });
  }

  async function sendFiles() {
    if (S.creatingTransfer) return;
    if (!S.tray.length) { toast('Add files first.', 'err'); return; }
    if (S.role === 'host' && !S.selectedRecipients.size) { toast('Select at least one recipient device.', 'err'); return; }
    S.creatingTransfer = true;
    updateSendButton();
    try {
      var payload = buildFilesPayload();
      var archiveName = trayArchiveName();
      var packaged = trayNeedsZip();
      var res;
      if (S.role === 'host') {
        res = await api('/api/host/outgoing', {
          method: 'POST',
          body: { recipient_ids: Array.from(S.selectedRecipients), files: payload, packaged: packaged, archive_name: archiveName }
        });
      } else {
        res = await api('/api/client/transfers', {
          method: 'POST',
          body: { files: payload, packaged: packaged, archive_name: archiveName }
        });
      }
      var metaFiles = (res.files || []).map(function (sf, idx) {
        var t = S.tray[idx];
        return { id: sf.id, name: sf.name, size: sf.size, file: t ? t.file : null };
      });
      S.uploadMeta.set(res.job_id, { role: S.role === 'host' ? 'host' : 'client', files: metaFiles });
      S.localProgress.delete(res.job_id);
      S.uploadErrors.delete(res.job_id);
      S.tray = [];
      S.trayFolder = false;
      renderTray();
      toast(S.role === 'host' ? 'Preparing files for transfer…' : 'Waiting for the Windows PC to approve…', 'info', 2600);
      await refreshStateQuiet();
    } catch (e) {
      toast(e.message || 'Could not start the transfer.', 'err', 5000);
    } finally {
      S.creatingTransfer = false;
      updateSendButton();
    }
  }

  // ------------------------------------------------------------------ uploads
  function uploadUrl(role, jobId, fileId) {
    return role === 'host'
      ? '/api/host/outgoing/' + encodeURIComponent(jobId) + '/files/' + encodeURIComponent(fileId)
      : '/api/client/transfers/' + encodeURIComponent(jobId) + '/files/' + encodeURIComponent(fileId);
  }

  function reconcileUploads() {
    var queue = (S.state && S.state.queue) || [];
    // Clean up finished/cancelled local upload bookkeeping.
    S.uploadMeta.forEach(function (meta, jobId) {
      var item = null;
      for (var i = 0; i < queue.length; i++) if (queue[i].id === jobId) { item = queue[i]; break; }
      if (!item) {
        S.uploadMeta.delete(jobId);
        S.localProgress.delete(jobId);
        S.uploadErrors.delete(jobId);
        return;
      }
      var active = item && (
        (meta.role === 'host' && (item.status === 'staging' || item.status === 'finalizing')) ||
        (meta.role === 'client' && (item.status === 'uploading' || item.status === 'finalizing'))
      );
      if (!active) {
        if (item && (item.status === 'completed' || item.status === 'finalizing')) {
          S.localProgress.delete(jobId);
        }
        if (item && (item.status === 'completed' || item.status === 'offering' || item.status === 'finalizing' || item.status === 'failed' || item.status === 'declined' || item.status === 'cancelled' || item.status === 'expired')) {
          S.uploadMeta.delete(jobId);
          S.localProgress.delete(jobId);
          S.uploadErrors.delete(jobId);
        }
        return;
      }
      if (!S.uploading.has(jobId) && !S.uploadErrors.get(jobId) && meta.role === S.role) {
        startUploadJob(jobId);
      }
    });
    // Remove local progress entries whose jobs are gone.
    Array.from(S.localProgress.keys()).forEach(function (jobId) {
      var item = findQueueItem(jobId);
      if (!item || (item.status !== 'staging' && item.status !== 'uploading' && item.status !== 'finalizing')) {
        S.localProgress.delete(jobId);
      }
    });
  }

  async function startUploadJob(jobId) {
    var meta = S.uploadMeta.get(jobId);
    if (!meta || S.uploading.has(jobId) || S.uploadErrors.get(jobId)) return;
    var item = findQueueItem(jobId);
    if (!item) return;
    var expected = meta.role === 'host' ? 'staging' : 'uploading';
    if (item.status !== expected) return;

    S.uploading.add(jobId);
    S.uploadErrors.delete(jobId);
    var total = item.total_size || meta.files.reduce(function (a, f) { return a + (f.size || 0); }, 0);
    var verifiedIds = {};
    (item.files || []).forEach(function (f) { if (f.verified) verifiedIds[f.id] = true; });
    var base = (item.files || []).reduce(function (a, f) { return a + (f.verified ? f.size : 0); }, 0);
    var lastT = 0, lastB = 0, speed = 0;
    var currentFile = item.current_file || '';

    function setProgress(bytes, status, file, phase) {
      var now = performance.now();
      if (status === 'uploading' && phase !== 'hashing' && bytes > lastB) {
        if (lastT && now > lastT) {
          var inst = (bytes - lastB) / ((now - lastT) / 1000);
          if (inst >= 0) speed = speed ? (speed * 0.72 + inst * 0.28) : inst;
        }
        lastT = now;
        lastB = bytes;
      }
      if (total > 0) bytes = Math.min(total, Math.max(0, bytes));
      var pct = status === 'finalizing' ? 100 : (total > 0 ? Math.min(99.9, bytes / total * 100) : 0);
      var eta = (status === 'uploading' && phase !== 'hashing' && speed > 1 && bytes < total) ? (total - bytes) / speed : null;
      S.localProgress.set(jobId, {
        bytes: bytes, total: total, speed: (status === 'uploading' && phase !== 'hashing') ? speed : 0, eta: eta,
        progress: pct, currentFile: file || currentFile, phase: phase || '', status: status
      });
      scheduleQueueRender();
    }

    try {
      for (var i = 0; i < meta.files.length; i++) {
        var f = meta.files[i];
        if (!f || !f.file) throw new Error('The selected file is no longer available. Please send the files again.');
        if (verifiedIds[f.id]) { continue; }
        currentFile = f.name;
        var url = uploadUrl(meta.role, jobId, f.id);
        // Host staging goes to localhost, where the server hashes the received bytes
        // with hashlib and returns that digest; recomputing it in the browser would
        // only slow staging down. Guest uploads hash in a worker concurrently with
        // the network transfer so the digest is ready when finalizing the file.
        var hostStage = meta.role === 'host';
        var hashAbort = null;
        var hashProgress = 0;
        var uploadSent = 0;
        function hashPhase() {
          if (hashProgress <= 0 || hashProgress >= 1) return '';
          return 'Checking SHA-256… ' + Math.floor(hashProgress * 100) + '%';
        }
        var hashPromise = null;
        if (hostStage) {
          setProgress(base, 'uploading', f.name, '');
        } else {
          setProgress(base, 'uploading', f.name, 'Checking SHA-256…');
          hashAbort = (typeof AbortController !== 'undefined') ? new AbortController() : null;
          hashPromise = hashFile(f.file, function (done, total) {
            if (total > 0) {
              hashProgress = Math.min(1, done / total);
              setProgress(base + uploadSent, 'uploading', f.name, hashPhase());
            }
          }, hashAbort ? hashAbort.signal : undefined);
          // Avoid an unhandled rejection if the upload fails before we await the digest.
          hashPromise.catch(function () {});
        }
        var uploaded;
        try {
          uploaded = await uploadWithRetries(url, f.file, function (sent) {
            uploadSent = sent;
            setProgress(base + sent, 'uploading', f.name, hostStage ? '' : hashPhase());
          });
        } catch (uploadErr) {
          if (hashAbort) hashAbort.abort();
          throw uploadErr;
        }
        var sha;
        if (hostStage) {
          sha = uploaded && uploaded.sha256;
          if (!sha) { sha = await hashFile(f.file); }
        } else {
          sha = await hashPromise;
        }
        setProgress(base + f.size, 'uploading', f.name, '');
        base += f.size;
        setProgress(base, 'finalizing', f.name, '');
        var completeRes = await fetch(url + '/complete', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ sha256: sha, size: f.size })
        });
        if (!completeRes.ok) {
          throw await errorFromResponse(completeRes);
        }
      }
      var lp = S.localProgress.get(jobId);
      if (lp) { lp.status = 'finalizing'; lp.phase = ''; lp.bytes = total; lp.progress = 100; lp.speed = 0; lp.eta = null; }
      scheduleQueueRender();
    } catch (e) {
      // The server may have completed the job even if the final response was lost.
      await refreshStateQuiet();
      var nowItem = findQueueItem(jobId);
      var done = nowItem && (nowItem.status === 'completed' || nowItem.status === 'offering' || nowItem.status === 'done' || nowItem.status === 'finalizing');
      if (!done) {
        S.uploadErrors.set(jobId, e.message || 'Upload failed.');
        S.localProgress.delete(jobId);
        toast('Upload failed: ' + (e.message || 'Unknown error'), 'err', 5200);
      }
    } finally {
      S.uploading.delete(jobId);
      await refreshStateQuiet();
      var endItem = findQueueItem(jobId);
      if (!endItem || (endItem.status !== 'staging' && endItem.status !== 'uploading' && endItem.status !== 'finalizing')) {
        S.localProgress.delete(jobId);
      }
      if (S.screen === 'main') { renderQueue(); updateSendButton(); }
      if (S.role === 'host' && meta.files) {
        // keep upload meta until reconcile decides; force a reconcile pass
        reconcileUploads();
      }
    }
  }

  // Fallback used only when Web Workers are unavailable or fail to start.
  async function hashFileLocal(file, onProgress, signal) {
    var hasher = new Sha256();
    var CHUNK = 512 * 1024;
    function report(done, total) {
      if (onProgress) onProgress(done, total);
    }
    function checkAborted() {
      if (signal && signal.aborted) throw new Error('Hashing was cancelled.');
    }
    if (file.stream) {
      var reader = file.stream().getReader();
      while (true) {
        checkAborted();
        var r = await reader.read();
        if (r.done) break;
        hasher.update(r.value);
        report(hasher.total, file.size);
      }
    } else {
      for (var off = 0; off < file.size; off += CHUNK) {
        checkAborted();
        var ab = await file.slice(off, Math.min(file.size, off + CHUNK)).arrayBuffer();
        hasher.update(new Uint8Array(ab));
        report(Math.min(file.size, off + CHUNK), file.size);
      }
    }
    return hasher.hex();
  }

  function hashFile(file, onProgress, signal) {
    if (typeof Worker === 'undefined') {
      return hashFileLocal(file, onProgress, signal);
    }
    return new Promise(function (resolve, reject) {
      var worker;
      try {
        worker = new Worker('/static/hash-worker.js');
      } catch (e) {
        hashFileLocal(file, onProgress, signal).then(resolve, reject);
        return;
      }
      var id = 1;
      var done = false;
      var onAbort = null;
      function cleanup() {
        worker.onmessage = null;
        worker.onerror = null;
        try { worker.terminate(); } catch (e) { /* ignore */ }
        if (signal && onAbort) signal.removeEventListener('abort', onAbort);
      }
      function resolveOnce(hex) {
        if (done) return;
        done = true;
        cleanup();
        resolve(hex);
      }
      function rejectOnce(err) {
        if (done) return;
        done = true;
        cleanup();
        reject(err);
      }
      if (signal) {
        if (signal.aborted) {
          rejectOnce(new Error('Hashing was cancelled.'));
          return;
        }
        onAbort = function () {
          rejectOnce(new Error('Hashing was cancelled.'));
        };
        signal.addEventListener('abort', onAbort);
      }
      worker.onmessage = function (ev) {
        var msg = ev.data || {};
        if (msg.id !== id) return;
        if (msg.error) {
          rejectOnce(new Error(msg.error));
          return;
        }
        if (msg.sha256) {
          resolveOnce(msg.sha256);
          return;
        }
        if (onProgress && msg.total) {
          onProgress(msg.progress, msg.total);
        }
      };
      worker.onerror = function () {
        // Worker script failed to load or crashed: retry on the main thread.
        if (done) return;
        done = true;
        cleanup();
        hashFileLocal(file, onProgress, signal).then(resolve, reject);
      };
      try {
        worker.postMessage({ type: 'hash', id: id, file: file });
      } catch (e) {
        if (done) return;
        done = true;
        cleanup();
        hashFileLocal(file, onProgress, signal).then(resolve, reject);
      }
    });
  }

  async function uploadWithRetries(url, file, onProgress) {
    var lastErr = null;
    for (var attempt = 0; attempt < 3; attempt++) {
      if (attempt > 0) await sleep(attempt === 1 ? 1200 : 3200);
      try {
        return await xhrUpload(url, file, onProgress);
      } catch (e) {
        lastErr = e;
        if (e && e.fatal) throw e;
      }
    }
    throw lastErr || new Error('Upload failed.');
  }

  function xhrUpload(url, file, onProgress) {
    return new Promise(function (resolve, reject) {
      var xhr = new XMLHttpRequest();
      xhr.open('POST', url, true);
      xhr.setRequestHeader('Content-Type', 'application/octet-stream');
      xhr.upload.onprogress = function (e) {
        if (e.lengthComputable) onProgress(e.loaded);
      };
      xhr.onload = function () {
        if (xhr.status >= 200 && xhr.status < 300) {
          var body = null;
          try { body = JSON.parse(xhr.responseText); } catch (e) { body = null; }
          resolve(body);
          return;
        }
        var msg = 'Upload failed (' + xhr.status + ')';
        try {
          var d = JSON.parse(xhr.responseText);
          if (d && d.detail) msg = d.detail.message || (typeof d.detail === 'string' ? d.detail : msg);
        } catch (e) { /* ignore */ }
        var err = new Error(msg);
        err.status = xhr.status;
        err.fatal = xhr.status >= 400 && xhr.status < 500 && xhr.status !== 408 && xhr.status !== 429;
        reject(err);
      };
      xhr.onerror = function () { reject(new Error('Network error while uploading.')); };
      xhr.onabort = function () { reject(new Error('Upload cancelled.')); };
      xhr.send(file);
    });
  }

  // ------------------------------------------------------------------ downloads
  function deliveredSig(rt) {
    return (rt.files || []).map(function (f) { return f.delivered ? '1' : '0'; }).join('');
  }

  function reconcileDownloads() {
    if (S.role !== 'client' || !S.state) return;
    var rts = (S.state.queue || []).filter(function (i) { return i.kind === 'download'; });
    // First update in-flight triggers.
    rts.forEach(function (rt) {
      var rec = S.triggering.get(rt.id);
      if (!rec) return;
      var sig = deliveredSig(rt);
      if (rt.status === 'downloading') {
        rec.sawDownloading = true;
        return;
      }
      if (rt.status === 'accepted') {
        if (rec.sawDownloading || sig !== rec.sig) {
          S.triggering.delete(rt.id);
        } else if (Date.now() - rec.at > 12000) {
          S.triggering.delete(rt.id);
          S.autoDownload.delete(rt.id);
          toast('The download did not start automatically. Tap Download to try again.', 'err', 5200);
        }
        return;
      }
      // completed / interrupted / failed / declined / expired / awaiting
      S.triggering.delete(rt.id);
      if (rt.status !== 'completed' && rt.status !== 'accepted') {
        S.autoDownload.delete(rt.id);
      }
    });
    // Then trigger the next pending file where appropriate.
    rts.forEach(function (rt) {
      if (rt.status === 'completed' || rt.status === 'declined' || rt.status === 'failed' || rt.status === 'expired' || rt.status === 'interrupted' || rt.status === 'awaiting_confirmation') {
        S.autoDownload.delete(rt.id);
        return;
      }
      if (rt.status === 'accepted' && S.autoDownload.has(rt.id) && !S.triggering.has(rt.id)) {
        var next = (rt.files || []).filter(function (f) { return !f.delivered; })[0];
        if (next) triggerDownload(rt, next.id);
        else S.autoDownload.delete(rt.id);
      }
    });
  }

  function triggerDownload(rt, fileId) {
    if (S.triggering.has(rt.id)) return;
    S.triggering.set(rt.id, { at: Date.now(), sig: deliveredSig(rt), sawDownloading: false });
    var a = document.createElement('a');
    a.href = '/api/download/' + encodeURIComponent(rt.id) + '/' + encodeURIComponent(fileId);
    a.download = '';
    a.rel = 'noopener';
    a.className = 'hidden';
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { if (a.parentNode) a.parentNode.removeChild(a); }, 1500);
  }

  function startDownloadNow(rtId) {
    if (!S.state) return;
    S.autoDownload.add(rtId);
    var rt = (S.state.queue || []).filter(function (i) { return i.id === rtId; })[0];
    if (rt && rt.status === 'accepted' && !S.triggering.has(rtId)) {
      var next = (rt.files || []).filter(function (f) { return !f.delivered; })[0];
      if (next) triggerDownload(rt, next.id);
    }
  }

  // ------------------------------------------------------------------ texts
  function maybeFetchTexts(version) {
    if (S.textsVersion === version || S.fetchingTexts) return;
    S.fetchingTexts = true;
    api('/api/texts').then(function (data) {
      S.fetchingTexts = false;
      if (!data) return;
      S.textsVersion = data.version;
      S.texts = data.texts || [];
      renderTexts();
    }).catch(function () {
      S.fetchingTexts = false;
    });
  }

  function refreshTexts() {
    return api('/api/texts').then(function (data) {
      if (!data) return;
      S.textsVersion = data.version;
      S.texts = data.texts || [];
      renderTexts();
    }).catch(function () { /* ignore */ });
  }

  function actorId() {
    return S.role === 'host' ? 'host' : (S.deviceId || '');
  }

  function renderTexts() {
    var el = document.getElementById('text-feed');
    if (!el) return;
    if (!S.texts.length) {
      el.innerHTML = '<div class="text-empty">No shared text yet. Send text above or paste an image (Ctrl + V) to share it as a file.</div>';
      return;
    }
    el.innerHTML = S.texts.map(function (m) {
      var mine = m.sender_id === actorId();
      return '<div class="text-msg">' +
        '<div class="text-meta"><strong>' + esc(mine ? 'You' : m.sender_name) + '</strong><span>' + esc(fmtShortTime(m.created_at)) + '</span></div>' +
        '<div class="text-body" id="text-body-' + esc(m.id) + '">' + esc(m.text) + '</div>' +
        '<div class="text-actions"><button class="btn btn-ghost btn-sm" data-action="copy-text" data-id="' + esc(m.id) + '">Copy</button></div>' +
        '<textarea class="copy-fallback hidden" id="copy-fb-' + esc(m.id) + '" readonly aria-label="Copyable text"></textarea>' +
        '</div>';
    }).join('');
    el.scrollTop = el.scrollHeight;
  }

  async function sendText() {
    var input = document.getElementById('text-input');
    if (!input) return;
    var text = input.value;
    if (!text.trim()) { toast('Type some text first.', 'err', 2500); return; }
    var btn = document.querySelector('[data-action="send-text"]');
    if (btn) btn.disabled = true;
    try {
      await api('/api/text', { method: 'POST', body: { text: text } });
      input.value = '';
      toast('Text shared with connected devices.', 'ok', 2400);
      await refreshTexts();
    } catch (e) {
      toast(e.message || 'Could not share text.', 'err', 4500);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function copyMessageText(id) {
    var msg = null;
    for (var i = 0; i < S.texts.length; i++) if (S.texts[i].id === id) { msg = S.texts[i]; break; }
    if (!msg) return;
    var fb = document.getElementById('copy-fb-' + id);
    var body = document.getElementById('text-body-' + id);
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(msg.text);
        toast('Copied to clipboard.', 'ok', 2200);
        return;
      } catch (e) { /* fall through to fallback */ }
    }
    if (fb) {
      fb.value = msg.text;
      fb.classList.remove('hidden');
      fb.focus();
      fb.select();
      fb.setSelectionRange(0, fb.value.length);
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      if (ok) {
        fb.classList.add('hidden');
        toast('Copied to clipboard.', 'ok', 2200);
        return;
      }
      toast('Automatic copy is blocked by the browser. The text is selected — press Ctrl+C, or long-press to copy.', 'info', 5600);
    } else if (body) {
      try {
        var range = document.createRange();
        range.selectNodeContents(body);
        var sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
      } catch (e) { /* ignore */ }
      toast('Automatic copy is blocked. Select the text and copy it manually.', 'info', 5000);
    }
  }

  // ------------------------------------------------------------------ diagnostics
  function renderDiagnostics() {
    var el = document.getElementById('diag-body');
    if (!el || !S.state) return;
    if (S.role === 'host') renderHostDiagnostics(el);
    else renderClientDiagnostics(el);
    if (S.logOpen && S.role === 'host') {
      var pre = document.getElementById('log-tail');
      if (pre) pre.textContent = S.logText || 'Loading…';
    }
  }

  function troubleshootingHtml(role) {
    var hostItems = [
      'Both devices must be on the same local network (Wi-Fi, Ethernet or the same phone hotspot).',
      'Guest Wi-Fi and some routers use "AP isolation" or "client isolation", which blocks device-to-device connections. LocalDrop cannot bypass router restrictions — try a phone hotspot instead.',
      'Allow LocalDrop through Windows Firewall on <strong>Private</strong> networks. The button below creates a rule scoped to this program and TCP port only; nothing global is disabled.',
      'VPN, proxy or security software on either device can block local HTTP traffic.',
      'If the QR address is wrong, pick another interface above. Virtual adapters (WSL, Hyper-V, VPN) are not reachable from phones.',
      'For large batches make sure the LocalDrop drive has enough free space for temporary files and ZIP packaging.'
    ];
    var clientItems = [
      'Make sure this device is connected to the same Wi-Fi, Ethernet or hotspot as the Windows PC.',
      'If pages do not load, the router may block device-to-device traffic (AP/client isolation). Try a phone hotspot.',
      'Enter the Windows PC address and port shown on the host screen, or scan the QR code again. A new launch creates a new token.',
      'On Android, allow Chrome to download files and keep the screen on for very large transfers.',
      'VPN or private-DNS apps can block local network access.',
      'Ask the host to allow the app through Windows Firewall on Private networks if connections fail.'
    ];
    var items = role === 'host' ? hostItems : clientItems;
    return '<ul class="troubleshoot">' + items.map(function (t) { return '<li>' + t + '</li>'; }).join('') + '</ul>';
  }

  function renderHostDiagnostics(el) {
    var info = S.serverInfo || {};
    var st = S.state;
    var devices = (st && st.devices) || [];
    var errors = (st && st.errors) || [];
    var addresses = info.addresses || [];
    var html = '';

    html += '<div class="diag-section"><h3>Server</h3><div class="diag-grid">' +
      diagStat('Status', 'Running') +
      diagStat('Version', 'v' + (info.version || '')) +
      diagStat('Uptime', fmtUptime(info.uptime)) +
      diagStat('Port', String(info.port || '')) +
      diagStat('Temp files', (info.temp ? (info.temp.files + ' · ' + fmtBytes(info.temp.bytes)) : '0')) +
      diagStat('Free disk space', fmtBytes(info.free_bytes)) +
      '</div></div>';

    html += '<div class="diag-section"><h3>Network interfaces</h3>';
    if (addresses.length) {
      html += '<div class="table-scroll"><table class="iface-table"><thead><tr><th>Address</th><th>Interface</th><th>Type</th><th>Notes</th></tr></thead><tbody>' +
        addresses.map(function (a) {
          var notes = [];
          if (a.recommended) notes.push('Recommended');
          if (a.is_virtual) notes.push('Virtual');
          if (a.is_link_local) notes.push('Link-local');
          if (a.is_private) notes.push('Private');
          return '<tr><td class="mono">' + esc(a.ip) + '</td><td>' + esc(a.name) + '</td><td>' + esc(a.kind) + '</td><td>' + esc(notes.join(', ') || '—') + '</td></tr>';
        }).join('') + '</tbody></table></div>';
    } else {
      html += '<div class="t-error">No active LAN interfaces were detected. Connect this PC to Wi-Fi, Ethernet or a phone hotspot.</div>';
    }
    html += '<div class="diag-actions"><button class="btn btn-secondary btn-sm" data-action="copy-link">Copy pairing link</button></div></div>';

    html += '<div class="diag-section"><h3>Connected devices (' + devices.filter(function (d) { return d.role === 'client' && d.status === 'approved'; }).length + ')</h3>';
    var clientDevices = devices.filter(function (d) { return d.role === 'client'; });
    if (clientDevices.length) {
      html += '<div class="t-file-list">' + clientDevices.map(function (d) {
        return '<div class="t-file-row"><span class="device-dot ' + (d.online ? 'online' : 'offline') + '"></span>' +
          '<span class="name">' + esc(d.name) + '</span><span class="sz">' + esc(d.status) + (d.status === 'approved' ? (d.online ? ' · online' : ' · offline') : '') + ' · ' + esc(d.ip || '—') + '</span></div>';
      }).join('') + '</div>';
    } else {
      html += '<div class="muted small">No devices have connected yet.</div>';
    }
    html += '</div>';

    html += '<div class="diag-section"><h3>Recent connection &amp; transfer errors</h3>';
    if (errors.length) {
      html += '<ul class="error-list">' + errors.slice().reverse().map(function (e) {
        return '<li class="error-item"><span class="lvl ' + esc(e.level || 'error') + '">' + esc(e.level || 'error') + '</span>' +
          '<span class="msg">' + esc(e.message) + '</span><span class="when">' + esc(fmtClock(e.time)) + '</span></li>';
      }).join('') + '</ul>';
    } else {
      html += '<div class="muted small">No connection or transfer errors have been recorded.</div>';
    }
    html += '</div>';

    html += '<div class="diag-section"><h3>Folders &amp; logs</h3><div class="diag-grid">' +
      diagStat('Temp folder', info.temp_dir || '—') +
      diagStat('Received files', info.received_dir || '—') +
      diagStat('Log file', info.log_path || '—') +
      '</div>' +
      '<div class="diag-actions">' +
        '<button class="btn btn-secondary btn-sm" data-action="firewall">Allow through Windows Firewall…</button>' +
        '<button class="btn btn-secondary btn-sm" data-action="toggle-log">' + (S.logOpen ? 'Hide recent log' : 'Show recent log') + '</button>' +
      '</div>' +
      (S.logOpen ? '<pre class="log-pre" id="log-tail">' + esc(S.logText || 'Loading…') + '</pre>' : '') +
      '</div>';

    html += '<div class="diag-section"><h3>Troubleshooting</h3>' + troubleshootingHtml('host') + '</div>';
    el.innerHTML = html;
  }

  function diagStat(label, value) {
    return '<div class="diag-stat"><div class="diag-label">' + esc(label) + '</div><div class="diag-value">' + esc(value) + '</div></div>';
  }

  function renderClientDiagnostics(el) {
    var st = S.state || {};
    var info = st.server || {};
    var dev = st.device || {};
    var hostLabel = info.host_label || info.host_name || 'Windows PC';
    var queue = st.queue || [];
    var errors = queue.filter(function (i) { return i.error; });
    var html = '';
    html += '<div class="diag-section"><h3>Connection</h3><div class="diag-grid">' +
      diagStat('Server status', 'Connected') +
      diagStat('Host PC', hostLabel) +
      diagStat('LocalDrop version', 'v' + (info.version || '')) +
      diagStat('This device', (dev.name || S.deviceName || 'Device') + ' · ' + (dev.ip || '')) +
      '</div></div>';
    html += '<div class="diag-section"><h3>Relevant transfer &amp; connection errors</h3>';
    if (errors.length) {
      html += '<ul class="error-list">' + errors.map(function (i) {
        return '<li class="error-item"><span class="lvl error">error</span><span class="msg">' + esc(i.error) + '</span></li>';
      }).join('') + '</ul>';
    } else {
      html += '<div class="muted small">No connection or transfer errors on this device.</div>';
    }
    html += '</div>';
    html += '<div class="diag-section"><h3>Troubleshooting</h3>' + troubleshootingHtml('client') + '</div>';
    el.innerHTML = html;
  }

  // ------------------------------------------------------------------ actions
  async function refreshHostLog() {
    try {
      var data = await api('/api/host/log');
      S.logText = (data && data.log) || '';
    } catch (e) {
      S.logText = 'Could not load the log: ' + (e.message || 'error');
    }
    renderDiagnostics();
  }

  async function handleAction(action, el) {
    var id = el.getAttribute('data-id');
    var jobId = el.getAttribute('data-job');
    try {
      switch (action) {
        case 'pair-submit':
          await submitPair();
          break;
        case 'retry-join': {
          el.disabled = true;
          try {
            await clientHello({ retry: true });
            S.screen = 'pending';
            S.pendingKey = '';
            startPolling();
          } catch (e) { toast(e.message || 'Could not request access.', 'err'); el.disabled = false; }
          break;
        }
        case 'reload-page':
          location.reload();
          break;
        case 'stop-host': {
          if (!window.confirm('Stop the LocalDrop server? All connected devices will be disconnected and the pairing token will become invalid.')) break;
          S.hostStopping = true;
          try { await api('/api/host/shutdown', { method: 'POST' }); } catch (e) { /* server may already be stopping */ }
          showStopped('LocalDrop was stopped from the host page. You can close this tab. The temporary pairing token is no longer valid.');
          break;
        }
        case 'copy-url': {
          var urlEl = document.getElementById('pair-url');
          await uiCopy(urlEl ? urlEl.textContent : '', 'Address copied.');
          break;
        }
        case 'copy-token': {
          var tokEl = document.getElementById('pair-token');
          await uiCopy(tokEl ? tokEl.textContent : '', 'Pairing token copied.');
          break;
        }
        case 'copy-link': {
          var info = S.serverInfo || {};
          if (!S.qrIp) { toast('No LAN address is available.', 'err'); break; }
          await uiCopy('http://' + S.qrIp + ':' + info.port + '/?token=' + (info.token || ''), 'Full pairing link copied.');
          break;
        }
        case 'approve-device':
          await api('/api/host/devices/' + encodeURIComponent(id) + '/approve', { method: 'POST' });
          toast('Device approved.', 'ok');
          await refreshStateQuiet();
          break;
        case 'reject-device':
          await api('/api/host/devices/' + encodeURIComponent(id) + '/reject', { method: 'POST' });
          toast('Device request rejected.', 'info');
          await refreshStateQuiet();
          break;
        case 'remove-device': {
          if (!window.confirm('Disconnect this device? It will need to be approved again to reconnect.')) break;
          await api('/api/host/devices/' + encodeURIComponent(id), { method: 'DELETE' });
          toast('Device disconnected.', 'info');
          await refreshStateQuiet();
          break;
        }
        case 'toggle-recipient': {
          if (S.selectedRecipients.has(id)) {
            S.selectedRecipients.delete(id);
            S.recipientOptOut.add(id);
          } else {
            S.selectedRecipients.add(id);
            S.recipientOptOut.delete(id);
          }
          renderRecipients();
          updateSendButton();
          break;
        }
        case 'pick-files': {
          var fi = document.getElementById('file-input');
          if (fi) fi.click();
          break;
        }
        case 'pick-folder': {
          var di = document.getElementById('folder-input');
          if (di) di.click();
          break;
        }
        case 'remove-tray': {
          var idx = parseInt(el.getAttribute('data-index'), 10);
          if (!isNaN(idx) && idx >= 0 && idx < S.tray.length) {
            S.tray.splice(idx, 1);
            if (!S.tray.some(function (t) { return t.isFolder; })) S.trayFolder = S.tray.length > 0 ? S.trayFolder : false;
            renderTray();
          }
          break;
        }
        case 'send-files':
          await sendFiles();
          break;
        case 'send-text':
          await sendText();
          break;
        case 'copy-text':
          await copyMessageText(id);
          break;
        case 'accept-incoming':
          await api('/api/host/incoming/' + encodeURIComponent(id) + '/accept', { method: 'POST' });
          toast('Transfer accepted. The device will start uploading.', 'ok');
          await refreshStateQuiet();
          break;
        case 'decline-incoming':
          await api('/api/host/incoming/' + encodeURIComponent(id) + '/decline', { method: 'POST' });
          toast('Transfer declined.', 'info');
          await refreshStateQuiet();
          break;
        case 'cancel-incoming':
          await api('/api/host/incoming/' + encodeURIComponent(id) + '/cancel', { method: 'POST' });
          toast('Incoming transfer cancelled.', 'info');
          await refreshStateQuiet();
          break;
        case 'open-folder':
          await api('/api/host/incoming/' + encodeURIComponent(id) + '/open-folder', { method: 'POST' });
          break;
        case 'cancel-outgoing':
          await api('/api/host/outgoing/' + encodeURIComponent(jobId || id) + '/cancel', { method: 'POST' });
          toast('Outgoing transfer cancelled.', 'info');
          await refreshStateQuiet();
          break;
        case 'accept-offer': {
          await api('/api/client/transfers/' + encodeURIComponent(id) + '/accept', { method: 'POST' });
          S.autoDownload.add(id);
          await refreshStateQuiet();
          startDownloadNow(id);
          break;
        }
        case 'decline-offer':
          S.autoDownload.delete(id);
          await api('/api/client/transfers/' + encodeURIComponent(id) + '/decline', { method: 'POST' });
          toast('Transfer declined.', 'info');
          await refreshStateQuiet();
          break;
        case 'download-offer':
          startDownloadNow(id);
          break;
        case 'retry-offer':
          await api('/api/client/transfers/' + encodeURIComponent(id) + '/retry', { method: 'POST' });
          S.autoDownload.add(id);
          await refreshStateQuiet();
          startDownloadNow(id);
          break;
        case 'retry-upload': {
          if (!S.uploadMeta.has(id)) { toast('The original files are no longer available. Please add them and send again.', 'err', 4600); break; }
          S.uploadErrors.delete(id);
          S.localProgress.delete(id);
          await refreshStateQuiet();
          if (S.uploadMeta.has(id)) startUploadJob(id);
          break;
        }
        case 'cancel-transfer':
          S.autoDownload.delete(id);
          await api('/api/client/transfers/' + encodeURIComponent(id) + '/cancel', { method: 'POST' });
          toast('Transfer cancelled.', 'info');
          await refreshStateQuiet();
          break;
        case 'firewall': {
          var ok = window.confirm(
            'Create a narrowly scoped Windows Firewall rule for LocalDrop?\n\n' +
            'It allows inbound TCP port ' + ((S.serverInfo && S.serverInfo.port) || '') + ' for this program only, for Private networks and the local subnet only. ' +
            'Nothing else is changed. Windows may ask for administrator permission.'
          );
          if (!ok) break;
          var res = await api('/api/host/firewall', { method: 'POST', body: { confirm: true } });
          toast((res && res.message) || 'Firewall rule requested.', 'ok', 6500);
          break;
        }
        case 'toggle-log':
          S.logOpen = !S.logOpen;
          if (S.logOpen) { S.logText = ''; await refreshHostLog(); } else renderDiagnostics();
          break;
        default:
          break;
      }
    } catch (e) {
      if (e && e.status === 401) { handlePairingLost(); return; }
      toast((e && e.message) || 'Action failed.', 'err', 5000);
    }
  }

  async function uiCopy(text, okMessage) {
    if (!text) return;
    if (navigator.clipboard && window.isSecureContext) {
      try { await navigator.clipboard.writeText(text); toast(okMessage, 'ok', 2200); return; } catch (e) { /* fallback */ }
    }
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.className = 'hidden';
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, ta.value.length);
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    document.body.removeChild(ta);
    toast(ok ? okMessage : 'Automatic copy is blocked by the browser. Select the text and copy it manually.', ok ? 'ok' : 'info', ok ? 2200 : 4800);
  }

  // ------------------------------------------------------------------ global events
  document.addEventListener('click', function (e) {
    var el = e.target.closest ? e.target.closest('[data-action]') : null;
    if (!el) return;
    var action = el.getAttribute('data-action');
    if (action === 'download-offer' || action === 'accept-offer' || action === 'retry-offer') {
      // Handled asynchronously; avoids losing the user gesture for anchor downloads.
    }
    handleAction(action, el);
  });

  document.addEventListener('change', function (e) {
    var t = e.target;
    if (!t || !t.id) return;
    if (t.id === 'file-input') {
      if (t.files && t.files.length) addFiles(t.files, false);
      t.value = '';
    } else if (t.id === 'folder-input') {
      if (t.files && t.files.length) addFiles(t.files, true);
      t.value = '';
    } else if (t.id === 'ip-select') {
      S.qrIp = t.value;
      S.lastQrSrc = '';
      renderHostConnection();
    }
  });

  document.addEventListener('paste', function (e) {
    if (S.screen !== 'main') return;
    var cd = e.clipboardData;
    if (!cd) return;
    var items = cd.items ? Array.prototype.slice.call(cd.items) : [];
    var imgItems = items.filter(function (it) { return it.kind === 'file' && it.type && it.type.indexOf('image/') === 0; });
    if (!imgItems.length) return;
    e.preventDefault();
    var now = new Date();
    function pad(n) { return (n < 10 ? '0' : '') + n; }
    var stamp = now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate()) + '-' + pad(now.getHours()) + pad(now.getMinutes()) + pad(now.getSeconds());
    var files = [];
    imgItems.forEach(function (it, i) {
      var f = it.getAsFile();
      if (!f) return;
      var type = f.type || 'image/png';
      var ext = type === 'image/jpeg' ? 'jpg' : (type === 'image/svg+xml' ? 'svg' : (type.split('/')[1] || 'png').replace(/[^a-z0-9]/gi, ''));
      var name = 'pasted-' + stamp + (i > 0 ? '-' + (i + 1) : '') + '.' + ext;
      try { files.push(new File([f], name, { type: type })); } catch (err) { files.push(f); }
    });
    if (files.length) {
      addFiles(files, false);
      toast('Pasted ' + plural(files.length, 'image') + ' added to files.', 'ok', 2600);
    }
  });

  window.addEventListener('dragover', function (e) { e.preventDefault(); });
  window.addEventListener('drop', function (e) { e.preventDefault(); });
  window.addEventListener('beforeunload', function () {
    // No special handling: the host page's presence stream closing triggers clean shutdown.
  });

  // Start.
  boot();
})();
