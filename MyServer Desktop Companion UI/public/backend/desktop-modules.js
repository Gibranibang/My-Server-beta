/**
 * MyServer Desktop Native Backend — Route Manager, Session Mode & Live Sync
 *
 * Implements locked Desktop decisions:
 * - Connects backendOrigin to Rust Axum loopback proxy (`http://127.0.0.1:<port>`).
 * - Sets window.__MYSERVER_ACTIVE_SERVER_URL__ for Listen Together WebSocket sync.
 * - Supports 2 explicit login modes:
 *     1. follow_file_manager: syncs session from File Manager Backend card (`backend_smb_auth`)
 *     2. independent: isolated multi-account localStorage vault per server (like Android)
 * - Displays compact LAN / WAN / P2P route pill & Desktop Connection Settings modal.
 * - Auto-rechecks route on `online`, `offline`, window focus/visible, and every 35s.
 */
(function () {
  'use strict';

  var SERVER_TOKEN_PREFIX = 'myserver_desktop_server_token_v1::';
  var LAST_SYNCED_FM_TOKEN_PREFIX = 'myserver_desktop_last_fm_tok_v1::';

  var desktopState = {
    bootstrapped: false,
    proxyBaseUrl: '',
    servers: [],
    activeServerId: '',
    loginMode: 'follow_file_manager',
    preloadOnStartup: false,
    deviceId: '',
    deviceName: 'MyServer Desktop',
    resolveInFlight: null,
    netTimer: null,
    lastFocused: null
  };

  function isIdLang() {
    try {
      return typeof currentLang !== 'undefined' && currentLang === 'id';
    } catch (_) {
      return false;
    }
  }

  function dt(en, id) {
    return isIdLang() ? id : en;
  }

  function escapeHtml(val) {
    return String(val == null ? '' : val)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function notify(title, message, variant) {
    if (typeof showToast === 'function') {
      showToast(title, message, variant || 'ok');
    }
  }

  function routeLabel(route) {
    var r = String(route || 'primary').toLowerCase();
    if (r === 'secondary') return 'WAN';
    if (r === 'remote') return 'P2P';
    return 'LAN';
  }

  function routeClass(route) {
    var r = String(route || 'primary').toLowerCase();
    if (r === 'secondary') return 'is-wan';
    if (r === 'remote') return 'is-p2p';
    return '';
  }

  function getActiveServer() {
    if (!desktopState.servers.length) return null;
    for (var i = 0; i < desktopState.servers.length; i++) {
      if (desktopState.servers[i].id === desktopState.activeServerId) {
        return desktopState.servers[i];
      }
    }
    return desktopState.servers[0];
  }

  function applySnapshot(snap) {
    if (!snap || typeof snap !== 'object') return;
    if (snap.proxy_base_url) {
      desktopState.proxyBaseUrl = String(snap.proxy_base_url).replace(/\/+$/, '');
      try {
        if (typeof backendOrigin !== 'undefined') {
          backendOrigin = desktopState.proxyBaseUrl;
        }
      } catch (_) {}
    }
    if (Array.isArray(snap.servers)) desktopState.servers = snap.servers;
    if (typeof snap.active_server_id === 'string') desktopState.activeServerId = snap.active_server_id;
    if (snap.login_mode === 'follow_file_manager' || snap.login_mode === 'independent') {
      desktopState.loginMode = snap.login_mode;
    }
    if (typeof snap.preload_on_startup === 'boolean') {
      desktopState.preloadOnStartup = snap.preload_on_startup;
    }
    if (snap.device_id || snap.device_name) {
      desktopState.deviceId = String(snap.device_id || desktopState.deviceId || '');
      desktopState.deviceName = String(snap.device_name || desktopState.deviceName || 'MyServer Desktop');
      if (window.MyServerDesktopBridge && typeof window.MyServerDesktopBridge.setDeviceIdentity === 'function') {
        window.MyServerDesktopBridge.setDeviceIdentity(desktopState.deviceId, desktopState.deviceName);
      }
    }
    updateIndicators();
  }

  function updateIndicators() {
    var active = getActiveServer();
    var effUrl = active ? String(active.active_base_url || active.primary_base_url || '').replace(/\/+$/, '') : '';
    window.__MYSERVER_ACTIVE_SERVER_URL__ = effUrl;

    var pill = document.getElementById('msdRoutePill');
    if (pill) {
      var dot = document.getElementById('msdRouteDot');
      var srvEl = document.getElementById('msdRouteServer');
      var metaEl = document.getElementById('msdRouteMeta');
      var badgeEl = document.getElementById('msdRouteBadge');
      var routeKey = active ? String(active.active_route || 'primary').toLowerCase() : 'primary';
      var rCls = routeClass(routeKey);
      var rLbl = routeLabel(routeKey);
      var lat = active && active.last_latency_ms != null ? String(active.last_latency_ms) + ' ms' : '';
      var hostShort = effUrl ? effUrl.replace(/^https?:\/\//i, '') : dt('Not configured', 'Belum diatur');

      if (srvEl) srvEl.textContent = active ? active.name : dt('No Server', 'Belum Ada Server');
      if (metaEl) metaEl.textContent = lat ? (hostShort + ' · ' + lat) : hostShort;
      if (badgeEl) {
        badgeEl.textContent = rLbl;
        badgeEl.className = 'msd-route-badge' + (rCls ? ' ' + rCls : '');
      }
      if (dot) {
        dot.className = 'msd-route-dot' + (!active || !effUrl ? ' is-offline' : (rCls ? ' ' + rCls : ''));
      }
      pill.title = (active ? active.name + ' — ' : '') + rLbl + (effUrl ? ' (' + effUrl + ')' : '');
    }
  }

  function stashIndependentSession(serverId) {
    if (!serverId) return;
    try {
      localStorage.setItem(SERVER_TOKEN_PREFIX + serverId, JSON.stringify({
        tok: localStorage.getItem('myserver_auth_token') || '',
        vault: localStorage.getItem('myserver_account_vault_v1') || ''
      }));
    } catch (_) {}
  }

  function restoreIndependentSession(serverId) {
    try {
      var raw = serverId ? localStorage.getItem(SERVER_TOKEN_PREFIX + serverId) : null;
      if (raw) {
        var parsed = JSON.parse(raw);
        if (parsed.tok) localStorage.setItem('myserver_auth_token', parsed.tok);
        else localStorage.removeItem('myserver_auth_token');
        if (parsed.vault) localStorage.setItem('myserver_account_vault_v1', parsed.vault);
        else localStorage.removeItem('myserver_account_vault_v1');
        if (typeof authToken !== 'undefined') authToken = parsed.tok || '';
      } else {
        localStorage.removeItem('myserver_auth_token');
        localStorage.removeItem('myserver_account_vault_v1');
        if (typeof authToken !== 'undefined') authToken = '';
      }
    } catch (_) {}
  }

  function clearFollowFileManagerVault() {
    try {
      localStorage.removeItem('myserver_account_vault_v1');
    } catch (_) {}
  }

  // Handles server/mode/FM-account transitions in strict order:
  // stash previous independent session -> resetWorkspaceStateForSwitch() -> apply new token -> return true to trigger checkAuthOnLoad().
  function applySessionTransition(prevServerId, prevLoginMode, nextActive, opts) {
    var o = opts || {};
    var nextId = nextActive ? String(nextActive.id || '') : '';
    var serverSwitched = Boolean(prevServerId && nextId && prevServerId !== nextId);
    var modeSwitched = Boolean(prevLoginMode && desktopState.loginMode !== prevLoginMode);

    if (prevLoginMode === 'independent' && (serverSwitched || modeSwitched)) {
      stashIndependentSession(prevServerId);
    }

    if (desktopState.loginMode === 'follow_file_manager') {
      clearFollowFileManagerVault();
      var incomingTok = (nextActive && nextActive.auth && nextActive.auth.access_token)
        ? String(nextActive.auth.access_token).trim()
        : '';
      var key = nextId ? (LAST_SYNCED_FM_TOKEN_PREFIX + nextId) : '';
      var lastSynced = '';
      var curTok = '';
      try {
        lastSynced = key ? (localStorage.getItem(key) || '') : '';
        curTok = localStorage.getItem('myserver_auth_token') || '';
      } catch (_) {}

      if (o.isInitialBoot) {
        if (incomingTok) {
          try {
            localStorage.setItem('myserver_auth_token', incomingTok);
            if (key) localStorage.setItem(key, incomingTok);
          } catch (_) {}
          try { if (typeof authToken !== 'undefined') authToken = incomingTok; } catch (_) {}
        } else {
          try { localStorage.removeItem('myserver_auth_token'); } catch (_) {}
          try { if (typeof authToken !== 'undefined') authToken = ''; } catch (_) {}
        }
        return false;
      }

      if (serverSwitched || modeSwitched) {
        if (typeof resetWorkspaceStateForSwitch === 'function') {
          try { resetWorkspaceStateForSwitch(); } catch (_) {}
        }
        if (incomingTok) {
          try {
            localStorage.setItem('myserver_auth_token', incomingTok);
            if (key) localStorage.setItem(key, incomingTok);
          } catch (_) {}
          try { if (typeof authToken !== 'undefined') authToken = incomingTok; } catch (_) {}
        } else {
          try {
            localStorage.removeItem('myserver_auth_token');
            if (key) localStorage.removeItem(key);
          } catch (_) {}
          try { if (typeof authToken !== 'undefined') authToken = ''; } catch (_) {}
        }
        return true;
      }

      // Same server & mode: skip if user signed out manually (incomingTok === lastSynced).
      if (!incomingTok || incomingTok === lastSynced || curTok === incomingTok) {
        return false;
      }
      if (typeof resetWorkspaceStateForSwitch === 'function') {
        try { resetWorkspaceStateForSwitch(); } catch (_) {}
      }
      try {
        localStorage.setItem('myserver_auth_token', incomingTok);
        if (key) localStorage.setItem(key, incomingTok);
      } catch (_) {}
      try { if (typeof authToken !== 'undefined') authToken = incomingTok; } catch (_) {}
      return true;
    }

    if (serverSwitched || modeSwitched) {
      if (typeof resetWorkspaceStateForSwitch === 'function') {
        try { resetWorkspaceStateForSwitch(); } catch (_) {}
      }
      restoreIndependentSession(nextId);
      return true;
    }
    return false;
  }

  function applyRouteUpdateEvent(detail) {
    if (!detail || !detail.server_id) return;
    var target = null;
    for (var i = 0; i < desktopState.servers.length; i++) {
      if (desktopState.servers[i].id === detail.server_id) {
        target = desktopState.servers[i];
        break;
      }
    }
    if (!target) return;
    var prevUrl = String(target.active_base_url || '');
    if (detail.active_route) target.active_route = String(detail.active_route);
    if (detail.active_base_url) target.active_base_url = String(detail.active_base_url);
    if (detail.latency_ms !== undefined && detail.latency_ms !== null) {
      target.last_latency_ms = detail.latency_ms;
    }
    updateIndicators();
    if (target.id === desktopState.activeServerId && prevUrl && prevUrl !== String(target.active_base_url || '')) {
      if (typeof fetchDashboardSummary === 'function' && typeof authToken !== 'undefined' && authToken) {
        try { fetchDashboardSummary(true); } catch (_) {}
      }
      if (window.MusicPlayerUI && typeof window.MusicPlayerUI.reconnectSyncWs === 'function') {
        try { window.MusicPlayerUI.reconnectSyncWs(); } catch (_) {}
      }
      try {
        if (
          typeof remoteCtrlWs !== 'undefined' &&
          remoteCtrlWs &&
          remoteCtrlWs.readyState <= WebSocket.OPEN &&
          typeof disconnectRemoteControlSession === 'function' &&
          typeof toggleRemoteControlSession === 'function'
        ) {
          disconnectRemoteControlSession();
          toggleRemoteControlSession();
        }
      } catch (_) {}
    }
  }

  function syncRouteFromHeader(hdrRoute) {
    var clean = String(hdrRoute || '').trim().toLowerCase();
    if (clean !== 'primary' && clean !== 'secondary' && clean !== 'remote') return;
    var active = getActiveServer();
    if (!active) return;
    var nextUrl = clean === 'secondary'
      ? active.secondary_base_url
      : (clean === 'remote' ? active.remote_base_url : active.primary_base_url);
    if (!nextUrl) return;
    if (active.active_route === clean && active.active_base_url === nextUrl) return;
    active.active_route = clean;
    active.active_base_url = nextUrl;
    updateIndicators();
  }

  function resolveActiveRouteAndSync(silent, forceLeaveLan) {
    if (!window.MyServerDesktopBridge || !window.MyServerDesktopBridge.isNativeTauri()) {
      return Promise.resolve(null);
    }
    if (desktopState.resolveInFlight) return desktopState.resolveInFlight;

    var prevActiveId = desktopState.activeServerId;
    var prevLoginMode = desktopState.loginMode;
    var p = window.MyServerDesktopBridge.syncProfiles()
      .then(function (snap) {
        applySnapshot(snap);
        var active = getActiveServer();
        var shouldReauth = applySessionTransition(prevActiveId, prevLoginMode, active, { isInitialBoot: false });
        if (shouldReauth && typeof checkAuthOnLoad === 'function') {
          checkAuthOnLoad();
        }
        return window.MyServerDesktopBridge.resolveActiveRoute(Boolean(forceLeaveLan));
      })
      .then(function (res) {
        if (res && res.server_id) {
          var latVal = res.active_route === 'secondary'
            ? res.secondary_latency_ms
            : (res.active_route === 'remote' ? res.remote_latency_ms : res.primary_latency_ms);
          applyRouteUpdateEvent({
            server_id: res.server_id,
            active_route: res.active_route,
            active_base_url: res.active_base_url,
            latency_ms: latVal
          });
          if (!silent) {
            notify(
              dt('Connection Route', 'Rute Koneksi'),
              routeLabel(res.active_route) + ' — ' + (res.active_base_url || dt('Unreachable', 'Tidak terjangkau')),
              'info'
            );
          }
        }
        return res;
      })
      .catch(function () {
        return null;
      })
      .then(function (finalRes) {
        desktopState.resolveInFlight = null;
        return finalRes;
      });

    desktopState.resolveInFlight = p;
    return p;
  }

  function onNetworkChanged() {
    if (desktopState.netTimer) clearTimeout(desktopState.netTimer);
    desktopState.netTimer = setTimeout(function () {
      desktopState.netTimer = null;
      resolveActiveRouteAndSync(true, false);
    }, 260);
  }

  function mountRoutePill() {
    if (document.getElementById('msdRoutePillWrap')) return;
    var sidebar = document.getElementById('appSidebar');
    if (!sidebar) return;
    var footer = sidebar.querySelector('.sb-footer') || sidebar.lastElementChild;
    var wrap = document.createElement('div');
    wrap.id = 'msdRoutePillWrap';
    wrap.className = 'msd-route-pill-wrap';
    wrap.innerHTML =
      '<button type="button" id="msdRoutePill" class="msd-route-pill" aria-haspopup="dialog" aria-label="Backend connection and route settings">' +
      '  <span id="msdRouteDot" class="msd-route-dot" aria-hidden="true"></span>' +
      '  <span class="msd-route-text">' +
      '    <span id="msdRouteServer" class="msd-route-server">MyServer</span>' +
      '    <span id="msdRouteMeta" class="msd-route-meta">LAN</span>' +
      '  </span>' +
      '  <span id="msdRouteBadge" class="msd-route-badge">LAN</span>' +
      '</button>';
    if (footer && footer.parentNode === sidebar) {
      sidebar.insertBefore(wrap, footer);
    } else {
      sidebar.appendChild(wrap);
    }
    var btn = document.getElementById('msdRoutePill');
    if (btn) btn.addEventListener('click', openSettingsModal);
    updateIndicators();
  }

  function ensureSettingsModal() {
    var existing = document.getElementById('msdSettingsModal');
    if (existing) return existing;
    var el = document.createElement('div');
    el.id = 'msdSettingsModal';
    el.className = 'msd-modal-backdrop';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-modal', 'true');
    el.setAttribute('aria-labelledby', 'msdSettingsTitle');
    el.innerHTML =
      '<div class="msd-modal-card">' +
      '  <div class="msd-modal-head">' +
      '    <div>' +
      '      <h2 id="msdSettingsTitle" class="msd-modal-title">' + escapeHtml(dt('Desktop Connection & Backend', 'Koneksi Desktop & Backend')) + '</h2>' +
      '      <p class="msd-modal-sub">' + escapeHtml(dt('Auto-route keeps you locked on fast LAN at home and switches to WAN/P2P outside.', 'Auto-route mengunci jalur LAN di rumah dan pindah otomatis ke WAN/P2P di luar rumah.')) + '</p>' +
      '    </div>' +
      '    <button type="button" id="msdModalCloseBtn" class="msd-modal-close" aria-label="Close">×</button>' +
      '  </div>' +
      '  <div class="msd-field">' +
      '    <label class="msd-label" for="msdLanUrl">' + escapeHtml(dt('Backend LAN URL (optional)', 'URL Backend LAN (opsional)')) + '</label>' +
      '    <input id="msdLanUrl" class="msd-input" type="text" placeholder="http://192.168.x.x:8080">' +
      '    <span id="msdLanHint" class="msd-hint"></span>' +
      '  </div>' +
      '  <div class="msd-field">' +
      '    <label class="msd-label" for="msdWanUrl">' + escapeHtml(dt('Backend WAN URL (HTTPS / custom port)', 'URL Backend WAN (HTTPS / port kustom)')) + '</label>' +
      '    <input id="msdWanUrl" class="msd-input" type="text" placeholder="https://nas.example.com">' +
      '  </div>' +
      '  <div class="msd-field">' +
      '    <label class="msd-label" for="msdRoutePref">' + escapeHtml(dt('Route Preference', 'Preferensi Rute')) + '</label>' +
      '    <select id="msdRoutePref" class="msd-select">' +
      '      <option value="auto">' + escapeHtml(dt('Auto Failover (LAN → WAN → P2P)', 'Auto Failover (LAN → WAN → P2P)')) + '</option>' +
      '      <option value="primary">' + escapeHtml(dt('Primary (LAN only)', 'Utama (LAN saja)')) + '</option>' +
      '      <option value="secondary">' + escapeHtml(dt('Secondary (WAN HTTPS only)', 'Cadangan (WAN HTTPS saja)')) + '</option>' +
      '      <option value="remote">' + escapeHtml(dt('Remote (EasyTier / ZeroTier P2P)', 'Remote (EasyTier / ZeroTier P2P)')) + '</option>' +
      '    </select>' +
      '  </div>' +
      '  <div class="msd-field">' +
      '    <label class="msd-label" for="msdLoginMode">' + escapeHtml(dt('Login Mode', 'Mode Login')) + '</label>' +
      '    <select id="msdLoginMode" class="msd-select">' +
      '      <option value="follow_file_manager">' + escapeHtml(dt('Follow File Manager Backend login', 'Ikuti login Backend di File Manager')) + '</option>' +
      '      <option value="independent">' + escapeHtml(dt('Independent multi-account login', 'Login mandiri / terpisah')) + '</option>' +
      '    </select>' +
      '  </div>' +
      '  <label class="msd-toggle-row" for="msdPreloadToggle">' +
      '    <span class="msd-toggle-copy">' +
      '      <span class="msd-toggle-title">' + escapeHtml(dt('Pre-load Backend at startup', 'Pre-load Backend saat startup')) + '</span>' +
      '      <span class="msd-toggle-sub">' + escapeHtml(dt('Keep Listen Together online before opening this window (uses extra RAM).', 'Menjaga Listen Together online sebelum jendela dibuka (memakai RAM tambahan).')) + '</span>' +
      '    </span>' +
      '    <input id="msdPreloadToggle" type="checkbox">' +
      '  </label>' +
      '  <div id="msdModalStatus" class="msd-modal-status" role="status"></div>' +
      '  <div class="msd-modal-actions">' +
      '    <button type="button" id="msdCheckRouteBtn" class="msd-btn">' + escapeHtml(dt('Check Route', 'Cek Rute')) + '</button>' +
      '    <button type="button" id="msdCancelBtn" class="msd-btn">' + escapeHtml(dt('Cancel', 'Batal')) + '</button>' +
      '    <button type="button" id="msdSaveBtn" class="msd-btn is-primary">' + escapeHtml(dt('Save', 'Simpan')) + '</button>' +
      '  </div>' +
      '</div>';
    document.body.appendChild(el);

    el.addEventListener('click', function (ev) {
      if (ev.target === el) closeSettingsModal();
    });
    document.getElementById('msdModalCloseBtn').addEventListener('click', closeSettingsModal);
    document.getElementById('msdCancelBtn').addEventListener('click', closeSettingsModal);
    document.getElementById('msdCheckRouteBtn').addEventListener('click', function () {
      var stEl = document.getElementById('msdModalStatus');
      if (stEl) {
        stEl.className = 'msd-modal-status is-visible';
        stEl.textContent = dt('Checking LAN / WAN / P2P routes...', 'Memeriksa rute LAN / WAN / P2P...');
      }
      resolveActiveRouteAndSync(false, false).then(function (res) {
        if (!stEl) return;
        if (res && res.active_base_url) {
          var okAny = Boolean(res.primary_ok || res.secondary_ok || res.remote_ok);
          stEl.className = 'msd-modal-status is-visible ' + (okAny ? 'is-ok' : 'is-err');
          stEl.textContent = routeLabel(res.active_route) + ': ' + res.active_base_url + (okAny ? '' : ' (' + dt('Offline', 'Offline') + ')');
        } else {
          stEl.className = 'msd-modal-status is-visible is-err';
          stEl.textContent = dt('No reachable route found.', 'Tidak ada rute yang dapat dijangkau.');
        }
      });
    });
    document.getElementById('msdSaveBtn').addEventListener('click', saveSettingsFromModal);
    return el;
  }

  function openSettingsModal() {
    desktopState.lastFocused = document.activeElement;
    var modal = ensureSettingsModal();
    var active = getActiveServer();
    var lanIn = document.getElementById('msdLanUrl');
    var lanHint = document.getElementById('msdLanHint');
    var wanIn = document.getElementById('msdWanUrl');
    var prefSel = document.getElementById('msdRoutePref');
    var lmSel = document.getElementById('msdLoginMode');
    var plChk = document.getElementById('msdPreloadToggle');
    var stEl = document.getElementById('msdModalStatus');

    if (lanIn) lanIn.value = active ? (active.backend_lan_url || '') : '';
    if (lanHint) {
      lanHint.textContent = active && active.derived_lan_url
        ? dt('Auto-derived LAN: ', 'LAN otomatis: ') + active.derived_lan_url
        : dt('Leave blank to auto-derive port 8080 from server LAN route.', 'Kosongkan agar otomatis memakai port 8080 dari rute LAN server.');
    }
    if (wanIn) wanIn.value = active ? (active.backend_wan_url || '') : '';
    if (prefSel) prefSel.value = active ? (active.route_preference || 'auto') : 'auto';
    if (lmSel) lmSel.value = desktopState.loginMode || 'follow_file_manager';
    if (plChk) plChk.checked = Boolean(desktopState.preloadOnStartup);
    if (stEl) {
      stEl.className = 'msd-modal-status';
      stEl.textContent = '';
    }
    modal.classList.add('is-open');
    if (wanIn) setTimeout(function () { wanIn.focus(); }, 30);
  }

  function closeSettingsModal() {
    var modal = document.getElementById('msdSettingsModal');
    if (modal) modal.classList.remove('is-open');
    if (desktopState.lastFocused && typeof desktopState.lastFocused.focus === 'function') {
      try { desktopState.lastFocused.focus(); } catch (_) {}
    }
  }

  function saveSettingsFromModal() {
    var active = getActiveServer();
    var stEl = document.getElementById('msdModalStatus');
    var saveBtn = document.getElementById('msdSaveBtn');
    var prefVal = String((document.getElementById('msdRoutePref') || {}).value || 'auto');
    var payload = {
      server_id: active ? active.id : '',
      backend_lan_url: String((document.getElementById('msdLanUrl') || {}).value || '').trim(),
      backend_wan_url: String((document.getElementById('msdWanUrl') || {}).value || '').trim(),
      backend_route_preference: prefVal,
      backend_auto_failover: prefVal === 'auto',
      backend_login_mode: String((document.getElementById('msdLoginMode') || {}).value || 'follow_file_manager'),
      backend_preload_on_startup: Boolean((document.getElementById('msdPreloadToggle') || {}).checked)
    };
    if (saveBtn) saveBtn.disabled = true;
    var prevServerId = desktopState.activeServerId;
    var prevLoginMode = desktopState.loginMode;
    window.MyServerDesktopBridge.updateRouteConfig(payload)
      .then(function (snap) {
        applySnapshot(snap);
        var nextActive = getActiveServer();
        var shouldReauth = applySessionTransition(prevServerId, prevLoginMode, nextActive, { isInitialBoot: false });
        if (shouldReauth && typeof checkAuthOnLoad === 'function') {
          checkAuthOnLoad();
        }
        closeSettingsModal();
        notify(dt('Saved', 'Tersimpan'), dt('Backend connection settings updated.', 'Pengaturan koneksi Backend diperbarui.'), 'ok');
      })
      .catch(function (err) {
        if (stEl) {
          stEl.className = 'msd-modal-status is-visible is-err';
          stEl.textContent = (err && err.message) ? err.message : String(err || dt('Failed to save settings.', 'Gagal menyimpan pengaturan.'));
        }
      })
      .then(function () {
        if (saveBtn) saveBtn.disabled = false;
      });
  }

  function applyInitialThemeAndLang(boot) {
    try {
      if (boot && (boot.language === 'en' || boot.language === 'id') && !localStorage.getItem('myserver_lang')) {
        localStorage.setItem('myserver_lang', boot.language);
        if (typeof currentLang !== 'undefined') currentLang = boot.language;
      }
      if (boot && (boot.theme === 'dark' || boot.theme === 'light') && !localStorage.getItem('myserver_theme')) {
        localStorage.setItem('myserver_theme', boot.theme);
        document.documentElement.setAttribute('data-theme', boot.theme);
      }
    } catch (_) {}
  }

  function bootstrapDesktopShell() {
    if (desktopState.bootstrapped) return;
    desktopState.bootstrapped = true;
    mountRoutePill();

    if (!window.MyServerDesktopBridge || !window.MyServerDesktopBridge.isNativeTauri()) {
      if (typeof checkAuthOnLoad === 'function') checkAuthOnLoad();
      return;
    }

    window.MyServerDesktopBridge.getBootstrap()
      .then(function (boot) {
        applyInitialThemeAndLang(boot);
        applySnapshot(boot);
        var active = getActiveServer();
        applySessionTransition('', desktopState.loginMode, active, { isInitialBoot: true });
        return window.MyServerDesktopBridge.resolveActiveRoute(false).catch(function () { return null; });
      })
      .then(function (res) {
        if (res && res.server_id) {
          applyRouteUpdateEvent({
            server_id: res.server_id,
            active_route: res.active_route,
            active_base_url: res.active_base_url,
            latency_ms: res.active_route === 'secondary'
              ? res.secondary_latency_ms
              : (res.active_route === 'remote' ? res.remote_latency_ms : res.primary_latency_ms)
          });
        }
      })
      .catch(function () {})
      .then(function () {
        if (typeof checkAuthOnLoad === 'function') checkAuthOnLoad();
      });
  }

  window.addEventListener('myserver:backend-route-changed', function (ev) {
    applyRouteUpdateEvent(ev && ev.detail ? ev.detail : null);
  });
  window.addEventListener('myserver:backend-profiles-updated', function () {
    resolveActiveRouteAndSync(true, false);
  });
  window.addEventListener('online', onNetworkChanged);
  window.addEventListener('offline', onNetworkChanged);
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) onNetworkChanged();
  });
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape') {
      var modal = document.getElementById('msdSettingsModal');
      if (modal && modal.classList.contains('is-open')) closeSettingsModal();
    }
  });
  setInterval(function () {
    if (!document.hidden && desktopState.activeServerId) {
      resolveActiveRouteAndSync(true, false);
    }
  }, 35000);

  window.MyServerDesktopUI = {
    openSettingsModal: openSettingsModal,
    closeSettingsModal: closeSettingsModal,
    syncRouteFromHeader: syncRouteFromHeader,
    resolveActiveRouteAndSync: resolveActiveRouteAndSync,
    getActiveServer: getActiveServer,
    getActiveServerId: function () { return desktopState.activeServerId || ''; }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootstrapDesktopShell);
  } else {
    bootstrapDesktopShell();
  }
})();
