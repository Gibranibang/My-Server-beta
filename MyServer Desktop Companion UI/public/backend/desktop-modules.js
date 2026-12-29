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
  var LAST_SYNCED_FM_USER_PREFIX = 'myserver_desktop_last_fm_user_v1::';
  var AUTO_RECHECK_COOLDOWN_MS = 15000;

  var desktopState = {
    bootstrapped: false,
    authChecked: false,
    proxyBaseUrl: '',
    servers: [],
    activeServerId: '',
    loginMode: 'follow_file_manager',
    preloadOnStartup: false,
    deviceId: '',
    deviceName: 'MyServer Desktop',
    resolveInFlight: null,
    netTimer: null,
    lastAutoCheckAt: 0,
    lastFocused: null
  };

  function parseJwtSubject(tok) {
    if (typeof tok !== 'string') return '';
    var parts = tok.trim().split('.');
    if (parts.length !== 3) return '';
    try {
      var b64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
      while (b64.length % 4) b64 += '=';
      var payload = JSON.parse(atob(b64));
      return (payload && typeof payload.sub === 'string') ? payload.sub.trim().toLowerCase() : '';
    } catch (_) {
      return '';
    }
  }

  function hasAlternateRoute(srv) {
    if (!srv) return false;
    var p = String(srv.primary_base_url || '').replace(/\/+$/, '');
    var s = String(srv.secondary_base_url || '').replace(/\/+$/, '');
    var r = String(srv.remote_base_url || '').replace(/\/+$/, '');
    return Boolean((s && s !== p) || (r && r !== p));
  }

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
    if (Array.isArray(snap.servers)) {
      var prevById = {};
      for (var pi = 0; pi < desktopState.servers.length; pi++) {
        var ps = desktopState.servers[pi];
        if (ps && ps.id) prevById[ps.id] = ps;
      }
      desktopState.servers = snap.servers.map(function (ns) {
        var prev = ns && ns.id ? prevById[ns.id] : null;
        if (!prev) return ns;
        var prevUrl = String(prev.active_base_url || '').replace(/\/+$/, '');
        var pUrl = String(ns.primary_base_url || '').replace(/\/+$/, '');
        var sUrl = String(ns.secondary_base_url || '').replace(/\/+$/, '');
        var rUrl = String(ns.remote_base_url || '').replace(/\/+$/, '');
        // Preserve already-resolved live route so a profile snapshot never clobbers it with a stale URL.
        if (prevUrl && (prevUrl === pUrl || prevUrl === sUrl || prevUrl === rUrl)) {
          return Object.assign({}, ns, {
            active_route: prev.active_route || ns.active_route,
            active_base_url: prevUrl,
            last_latency_ms: prev.last_latency_ms != null ? prev.last_latency_ms : ns.last_latency_ms
          });
        }
        return ns;
      });
    }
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
      var incomingUser = (nextActive && nextActive.auth && nextActive.auth.username)
        ? String(nextActive.auth.username).trim().toLowerCase()
        : '';
      var key = nextId ? (LAST_SYNCED_FM_TOKEN_PREFIX + nextId) : '';
      var userKey = nextId ? (LAST_SYNCED_FM_USER_PREFIX + nextId) : '';
      var lastSynced = '';
      var lastSyncedUser = '';
      var curTok = '';
      try {
        lastSynced = key ? (localStorage.getItem(key) || '') : '';
        lastSyncedUser = userKey ? (localStorage.getItem(userKey) || '') : '';
        curTok = localStorage.getItem('myserver_auth_token') || '';
      } catch (_) {}

      if (o.isInitialBoot) {
        if (incomingTok) {
          try {
            localStorage.setItem('myserver_auth_token', incomingTok);
            if (key) localStorage.setItem(key, incomingTok);
            if (userKey && incomingUser) localStorage.setItem(userKey, incomingUser);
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
            if (userKey && incomingUser) localStorage.setItem(userKey, incomingUser);
          } catch (_) {}
          try { if (typeof authToken !== 'undefined') authToken = incomingTok; } catch (_) {}
        } else {
          try {
            localStorage.removeItem('myserver_auth_token');
            if (key) localStorage.removeItem(key);
            if (userKey) localStorage.removeItem(userKey);
          } catch (_) {}
          try { if (typeof authToken !== 'undefined') authToken = ''; } catch (_) {}
        }
        return true;
      }

      // Same server & mode: skip if user signed out manually (same token or same user rotated by Core).
      if (!incomingTok || incomingTok === lastSynced || curTok === incomingTok) {
        return false;
      }
      var curSub = parseJwtSubject(curTok);
      var incSub = parseJwtSubject(incomingTok);
      var curUser = '';
      try {
        curUser = (typeof currentUser === 'string') ? currentUser.trim().toLowerCase() : '';
      } catch (_) {}
      var sameActiveUser = Boolean(
        curTok && (
          (curSub && incSub && curSub === incSub) ||
          (curUser && incomingUser && curUser === incomingUser)
        )
      );
      if (sameActiveUser) {
        // Token rotated silently for the same signed-in user: update in place without resetting UI.
        try {
          localStorage.setItem('myserver_auth_token', incomingTok);
          if (key) localStorage.setItem(key, incomingTok);
          if (userKey && incomingUser) localStorage.setItem(userKey, incomingUser);
        } catch (_) {}
        try { if (typeof authToken !== 'undefined') authToken = incomingTok; } catch (_) {}
        return false;
      }
      if (!curTok && lastSyncedUser && incomingUser && lastSyncedUser === incomingUser) {
        // User signed out manually and Core merely rotated the same user's JWT: stay signed out.
        try { if (key) localStorage.setItem(key, incomingTok); } catch (_) {}
        return false;
      }
      if (typeof resetWorkspaceStateForSwitch === 'function') {
        try { resetWorkspaceStateForSwitch(); } catch (_) {}
      }
      try {
        localStorage.setItem('myserver_auth_token', incomingTok);
        if (key) localStorage.setItem(key, incomingTok);
        if (userKey && incomingUser) localStorage.setItem(userKey, incomingUser);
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
    var prevUrl = String(target.active_base_url || '').replace(/\/+$/, '');
    if (detail.active_route) target.active_route = String(detail.active_route);
    if (detail.active_base_url) target.active_base_url = String(detail.active_base_url).replace(/\/+$/, '');
    if (detail.latency_ms !== undefined && detail.latency_ms !== null) {
      target.last_latency_ms = detail.latency_ms;
    }
    var nextUrl = String(target.active_base_url || '').replace(/\/+$/, '');
    updateIndicators();
    if (target.id === desktopState.activeServerId && prevUrl && nextUrl && prevUrl !== nextUrl) {
      if (typeof fetchDashboardSummary === 'function' && typeof authToken !== 'undefined' && authToken) {
        try { fetchDashboardSummary(false); } catch (_) {}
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
    desktopState.lastAutoCheckAt = Date.now();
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

  function isIpOrLocalBackendHost(host) {
    var h = String(host || '').trim().replace(/^\[|\]$/g, '').toLowerCase();
    if (!h) return false;
    if (h === 'localhost' || h.endsWith('.local') || h.endsWith('.lan')) return true;
    if (/^\d{1,3}(?:\.\d{1,3}){3}$/.test(h)) {
      return h.split('.').every(function (part) {
        var n = Number(part);
        return n >= 0 && n <= 255;
      });
    }
    return h.indexOf(':') !== -1;
  }

  function hasExplicitPortInCandidate(candidate) {
    var rest = String(candidate || '').replace(/^https?:\/\//i, '');
    var authority = rest.split(/[/?#]/, 1)[0] || '';
    if (authority.charAt(0) === '[') return authority.indexOf(']:') !== -1;
    return authority.indexOf(':') !== -1;
  }

  function previewBackendUrl(rawInput, mode) {
    var trimmed = String(rawInput || '').trim();
    if (!trimmed) return { normalized: '', error: '' };
    if (/[\u0000-\u001f\u007f\s"'`<>\\]/.test(trimmed)) {
      return { normalized: '', error: dt('URL contains spaces or disallowed characters.', 'URL mengandung spasi atau karakter tidak diizinkan.') };
    }
    var lower = trimmed.toLowerCase();
    var hasScheme = trimmed.indexOf('://') !== -1;
    var candidate = '';
    if (hasScheme) {
      if (lower.indexOf('http://') !== 0 && lower.indexOf('https://') !== 0) {
        return { normalized: '', error: dt('Only http:// or https:// schemes are allowed.', 'Hanya skema http:// atau https:// yang diizinkan.') };
      }
      candidate = trimmed;
    } else {
      var hostPart = trimmed.split(/[/?#]/, 1)[0] || trimmed;
      var hostOnly = hostPart;
      var formatted = trimmed;
      if (hostPart.charAt(0) === '[') {
        hostOnly = (hostPart.split(']', 1)[0] || '').replace(/^\[/, '');
      } else if ((hostPart.match(/:/g) || []).length > 1) {
        hostOnly = hostPart;
        formatted = '[' + trimmed + ']';
      } else {
        hostOnly = hostPart.split(':', 1)[0] || hostPart;
      }
      var isLocal = isIpOrLocalBackendHost(hostOnly);
      var useHttps = mode === 'lan' ? false : !isLocal;
      candidate = (useHttps ? 'https' : 'http') + '://' + formatted;
    }
    var parsed;
    try {
      parsed = new URL(candidate);
    } catch (_) {
      return { normalized: '', error: dt('Invalid URL or port format.', 'Format URL atau port tidak valid.') };
    }
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return { normalized: '', error: dt('Only http:// or https:// schemes are allowed.', 'Hanya skema http:// atau https:// yang diizinkan.') };
    }
    var authPart = candidate.replace(/^https?:\/\//i, '').split(/[/?#]/, 1)[0] || '';
    if (parsed.username || parsed.password || authPart.indexOf('@') !== -1) {
      return { normalized: '', error: dt('URL must not include credentials.', 'URL tidak boleh memuat kredensial user@host.') };
    }
    var host = parsed.hostname || '';
    var hostUnbracketed = host.replace(/^\[|\]$/g, '');
    if (!hostUnbracketed || hostUnbracketed.charAt(0) === '.' || hostUnbracketed.charAt(hostUnbracketed.length - 1) === '.' || hostUnbracketed.indexOf('..') !== -1) {
      return { normalized: '', error: dt('Invalid host or IP address.', 'Host atau IP tidak valid.') };
    }
    if (parsed.port) {
      var portNum = Number(parsed.port);
      if (!isFinite(portNum) || portNum < 1 || portNum > 65535) {
        return { normalized: '', error: dt('Port must be between 1 and 65535.', 'Port harus di antara 1 sampai 65535.') };
      }
    }
    var scheme = parsed.protocol === 'https:' ? 'https' : 'http';
    var explicitPort = hasExplicitPortInCandidate(candidate);
    var port = parsed.port || '';
    if (!explicitPort && !port && scheme === 'http' && mode === 'lan' && isIpOrLocalBackendHost(host)) {
      port = '8080';
    }
    if ((scheme === 'http' && port === '80') || (scheme === 'https' && port === '443')) {
      port = '';
    }
    return {
      normalized: scheme + '://' + host + (port ? ':' + port : ''),
      error: ''
    };
  }

  function updateModalUrlHints() {
    var active = getActiveServer();
    var autoBox = document.getElementById('msdAutoRoutesInfo');
    var wanIn = document.getElementById('msdWanUrl');
    var wanHint = document.getElementById('msdWanHint');
    var saveBtn = document.getElementById('msdSaveBtn');
    var wanCheck = previewBackendUrl(wanIn ? wanIn.value : '', 'wan');

    if (autoBox) {
      var autoLan = active ? String(active.derived_lan_url || active.primary_base_url || '') : '';
      var autoP2p = active ? String(active.remote_base_url || '') : '';
      var rows = '<div class="msd-auto-route-row"><span class="msd-auto-route-label">' +
        escapeHtml(dt('Auto LAN', 'LAN Otomatis')) +
        '</span><span class="msd-auto-route-val" title="' + escapeHtml(autoLan) + '">' +
        escapeHtml(autoLan ? autoLan.replace(/^https?:\/\//i, '') : dt('Not detected', 'Belum terdeteksi')) +
        '</span></div>';
      if (autoP2p) {
        rows += '<div class="msd-auto-route-row"><span class="msd-auto-route-label">' +
          escapeHtml(dt('Auto P2P', 'P2P Otomatis')) +
          '</span><span class="msd-auto-route-val" title="' + escapeHtml(autoP2p) + '">' +
          escapeHtml(autoP2p.replace(/^https?:\/\//i, '')) +
          '</span></div>';
      }
      autoBox.innerHTML = rows;
    }

    if (wanIn) wanIn.classList.toggle('is-invalid', Boolean(wanCheck.error));
    if (wanHint) {
      if (wanCheck.error) {
        wanHint.className = 'msd-hint is-err';
        wanHint.textContent = wanCheck.error;
      } else if (wanCheck.normalized) {
        wanHint.className = 'msd-hint is-preview';
        wanHint.textContent = '→ ' + wanCheck.normalized;
      } else {
        wanHint.className = 'msd-hint';
        wanHint.textContent = dt('Optional (outside home). Domain only is OK — https:// is added automatically.', 'Opsional (luar rumah). Boleh isi domain saja — https:// otomatis.');
      }
    }

    if (saveBtn) saveBtn.disabled = Boolean(wanCheck.error);
    return { wanCheck: wanCheck };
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
      '  <div id="msdAutoRoutesInfo" class="msd-auto-routes"></div>' +
      '  <div class="msd-field">' +
      '    <label class="msd-label" for="msdWanUrl">' + escapeHtml(dt('Backend WAN URL (optional, outside home)', 'URL Backend WAN (opsional, luar rumah)')) + '</label>' +
      '    <input id="msdWanUrl" class="msd-input" type="text" placeholder="files.example.com">' +
      '    <span id="msdWanHint" class="msd-hint"></span>' +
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
    document.getElementById('msdWanUrl').addEventListener('input', updateModalUrlHints);
    document.getElementById('msdCheckRouteBtn').addEventListener('click', function () {
      var stEl = document.getElementById('msdModalStatus');
      var checkBtn = document.getElementById('msdCheckRouteBtn');
      var checks = updateModalUrlHints();
      if (checks.wanCheck.error) {
        if (stEl) {
          stEl.className = 'msd-modal-status is-visible is-err';
          stEl.textContent = checks.wanCheck.error;
        }
        return;
      }
      var active = getActiveServer();
      var wanVal = String((document.getElementById('msdWanUrl') || {}).value || '').trim();
      var prefVal = String((document.getElementById('msdRoutePref') || {}).value || 'auto');
      var isDirty = Boolean(
        active && (
          Boolean(String(active.backend_lan_url || '').trim()) ||
          wanVal !== String(active.backend_wan_url || '') ||
          prefVal !== String(active.route_preference || 'auto')
        )
      );
      if (stEl) {
        stEl.className = 'msd-modal-status is-visible';
        stEl.textContent = isDirty
          ? dt('Saving & checking LAN / WAN / P2P routes...', 'Menyimpan & memeriksa rute LAN / WAN / P2P...')
          : dt('Checking LAN / WAN / P2P routes...', 'Memeriksa rute LAN / WAN / P2P...');
      }
      if (checkBtn) checkBtn.disabled = true;
      var saveFirst = (isDirty && window.MyServerDesktopBridge && typeof window.MyServerDesktopBridge.updateRouteConfig === 'function')
        ? window.MyServerDesktopBridge.updateRouteConfig({
            server_id: active ? active.id : '',
            backend_lan_url: '',
            backend_wan_url: wanVal,
            backend_route_preference: prefVal,
            backend_auto_failover: prefVal === 'auto'
          }).then(function (snap) {
            applySnapshot(snap);
            return snap;
          })
        : Promise.resolve(null);

      saveFirst
        .then(function () {
          return resolveActiveRouteAndSync(true, false);
        })
        .then(function (res) {
          if (!stEl) return;
          if (res && res.active_base_url) {
            var okAny = Boolean(res.primary_ok || res.secondary_ok || res.remote_ok);
            var activeLat = res.active_route === 'secondary'
              ? res.secondary_latency_ms
              : (res.active_route === 'remote' ? res.remote_latency_ms : res.primary_latency_ms);
            var parts = [dt('Active: ', 'Aktif: ') + routeLabel(res.active_route) + (activeLat != null ? ' (' + activeLat + 'ms)' : '')];
            var cur = getActiveServer();
            if (cur && (cur.derived_lan_url || cur.primary_base_url)) {
              parts.push(res.primary_ok ? ('LAN ✓' + (res.primary_latency_ms != null ? ' ' + res.primary_latency_ms + 'ms' : '')) : 'LAN ✗');
            }
            if ((cur && cur.secondary_base_url) || checks.wanCheck.normalized) {
              parts.push(res.secondary_ok ? ('WAN ✓' + (res.secondary_latency_ms != null ? ' ' + res.secondary_latency_ms + 'ms' : '')) : 'WAN ✗');
            }
            if (cur && cur.remote_base_url) {
              parts.push(res.remote_ok ? ('P2P ✓' + (res.remote_latency_ms != null ? ' ' + res.remote_latency_ms + 'ms' : '')) : 'P2P ✗');
            }
            stEl.className = 'msd-modal-status is-visible ' + (okAny ? 'is-ok' : 'is-err');
            stEl.textContent = parts.join(' · ');
          } else {
            stEl.className = 'msd-modal-status is-visible is-err';
            stEl.textContent = dt('No reachable route found.', 'Tidak ada rute yang dapat dijangkau.');
          }
        })
        .catch(function (err) {
          if (stEl) {
            stEl.className = 'msd-modal-status is-visible is-err';
            stEl.textContent = (err && err.message) ? err.message : String(err || dt('Failed to check route.', 'Gagal memeriksa rute.'));
          }
        })
        .then(function () {
          if (checkBtn) checkBtn.disabled = false;
        });
    });
    document.getElementById('msdSaveBtn').addEventListener('click', saveSettingsFromModal);
    return el;
  }

  function openSettingsModal() {
    desktopState.lastFocused = document.activeElement;
    var modal = ensureSettingsModal();
    var active = getActiveServer();
    var wanIn = document.getElementById('msdWanUrl');
    var prefSel = document.getElementById('msdRoutePref');
    var lmSel = document.getElementById('msdLoginMode');
    var plChk = document.getElementById('msdPreloadToggle');
    var stEl = document.getElementById('msdModalStatus');

    if (wanIn) wanIn.value = active ? (active.backend_wan_url || '') : '';
    if (prefSel) prefSel.value = active ? (active.route_preference || 'auto') : 'auto';
    if (lmSel) lmSel.value = desktopState.loginMode || 'follow_file_manager';
    if (plChk) plChk.checked = Boolean(desktopState.preloadOnStartup);
    if (stEl) {
      stEl.className = 'msd-modal-status';
      stEl.textContent = '';
    }
    updateModalUrlHints();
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
      backend_lan_url: '',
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

  function invokeTauriCmd(cmd, args) {
    try {
      if (window.__TAURI__ && window.__TAURI__.core && typeof window.__TAURI__.core.invoke === 'function') {
        return window.__TAURI__.core.invoke(cmd, args || {});
      }
      if (window.__TAURI_INTERNALS__ && typeof window.__TAURI_INTERNALS__.invoke === 'function') {
        return window.__TAURI_INTERNALS__.invoke(cmd, args || {});
      }
    } catch (_) {}
    return Promise.resolve(null);
  }

  function handleBackendOpenIntent(intent) {
    if (!intent || typeof intent !== 'object') return;
    var action = String(intent.action || '').trim().toLowerCase();
    if (action === 'focus') return;
    var relPath = String(intent.path || intent.relative_path || '').trim();
    if (!relPath) return;
    var startSec = Math.max(0, Math.floor(Number(intent.start_seconds || intent.t || 0)));
    var isDir = Boolean(intent.is_dir || action === 'open_folder');
    try {
      if (isDir) {
        window.location.hash = '#view=explorer&path=' + encodeURIComponent(relPath);
        if (typeof navigatePath === 'function') {
          navigatePath(relPath);
        }
      } else {
        window.location.hash = '#view=explorer&open=' + encodeURIComponent(relPath) + (startSec > 0 ? '&t=' + startSec : '');
        if (typeof window.consumePendingHashVideoOpen === 'function') {
          window.consumePendingHashVideoOpen();
        }
      }
    } catch (_) {}
  }

  function bootstrapDesktopShell() {
    if (desktopState.bootstrapped) return;
    desktopState.bootstrapped = true;
    mountRoutePill();

    if (!window.MyServerDesktopBridge || !window.MyServerDesktopBridge.isNativeTauri()) {
      var webAuthPromise = (typeof checkAuthOnLoad === 'function')
        ? Promise.resolve().then(function () { return checkAuthOnLoad(); }).catch(function () {})
        : Promise.resolve();
      webAuthPromise.then(function () { desktopState.authChecked = true; });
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
        if (typeof checkAuthOnLoad === 'function') {
          return Promise.resolve().then(function () { return checkAuthOnLoad(); }).catch(function () {});
        }
        return undefined;
      })
      .then(function () {
        desktopState.authChecked = true;
        return invokeTauriCmd('take_backend_open_intent', {}).catch(function () { return null; });
      })
      .then(function (rustPending) {
        var pending = rustPending || null;
        try {
          if (window.MyServerDesktopBridge && typeof window.MyServerDesktopBridge.consumePendingOpenIntent === 'function') {
            var memPending = window.MyServerDesktopBridge.consumePendingOpenIntent();
            if (!pending && memPending) pending = memPending;
          }
        } catch (_) {}
        if (pending) {
          setTimeout(function () { handleBackendOpenIntent(pending); }, 120);
        }
      });
  }

  window.addEventListener('myserver:open-intent', function (ev) {
    var detail = ev && ev.detail ? ev.detail : null;
    if (!desktopState.authChecked) {
      if (detail) window.__MYSERVER_PENDING_OPEN_INTENT__ = detail;
      return;
    }
    invokeTauriCmd('take_backend_open_intent', {}).catch(function () {});
    handleBackendOpenIntent(detail);
  });

  window.addEventListener('myserver:backend-route-changed', function (ev) {
    applyRouteUpdateEvent(ev && ev.detail ? ev.detail : null);
  });
  window.addEventListener('myserver:backend-profiles-updated', function () {
    resolveActiveRouteAndSync(true, false);
  });
  window.addEventListener('online', onNetworkChanged);
  window.addEventListener('offline', onNetworkChanged);
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden && (Date.now() - desktopState.lastAutoCheckAt) >= AUTO_RECHECK_COOLDOWN_MS) {
      onNetworkChanged();
    }
  });
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape') {
      var modal = document.getElementById('msdSettingsModal');
      if (modal && modal.classList.contains('is-open')) closeSettingsModal();
    }
  });
  setInterval(function () {
    if (document.hidden || !desktopState.activeServerId) return;
    var active = getActiveServer();
    if (active && active.auto_failover !== false && hasAlternateRoute(active)) {
      resolveActiveRouteAndSync(true, false);
    }
  }, 35000);

  window.MyServerDesktopUI = {
    openSettingsModal: openSettingsModal,
    closeSettingsModal: closeSettingsModal,
    syncRouteFromHeader: syncRouteFromHeader,
    resolveActiveRouteAndSync: resolveActiveRouteAndSync,
    previewBackendUrl: previewBackendUrl,
    handleBackendOpenIntent: handleBackendOpenIntent,
    getActiveServer: getActiveServer,
    getActiveServerId: function () { return desktopState.activeServerId || ''; }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootstrapDesktopShell);
  } else {
    bootstrapDesktopShell();
  }
})();
