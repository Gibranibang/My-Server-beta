/**
 * MyServer Desktop Native Bridge (Tauri v2)
 *
 * Bridges the bundled Backend Web UI (`explorer.html` + `music-player.js`)
 * to Rust Tauri IPC commands and the local Axum loopback reverse proxy.
 */
(function () {
  'use strict';

  var cachedDeviceId = '';
  var cachedDeviceName = '';

  function getTauriInvoke() {
    if (window.__TAURI__ && window.__TAURI__.core && typeof window.__TAURI__.core.invoke === 'function') {
      return function (cmd, args) {
        return window.__TAURI__.core.invoke(cmd, args || {});
      };
    }
    if (window.__TAURI_INTERNALS__ && typeof window.__TAURI_INTERNALS__.invoke === 'function') {
      return function (cmd, args) {
        return window.__TAURI_INTERNALS__.invoke(cmd, args || {});
      };
    }
    return null;
  }

  function hasTauriInvoke() {
    return Boolean(getTauriInvoke());
  }

  function invokeCmd(cmd, args) {
    var inv = getTauriInvoke();
    if (!inv) {
      return Promise.reject(new Error('Tauri IPC unavailable for command: ' + cmd));
    }
    return inv(cmd, args || {});
  }

  // Wrap fetch to mirror x-myserver-active-route headers into desktop-modules.js
  if (typeof window.fetch === 'function' && !window.__myserverDesktopFetchWrapped) {
    window.__myserverDesktopFetchWrapped = true;
    var origFetch = window.fetch.bind(window);
    window.fetch = function (input, init) {
      return origFetch(input, init).then(function (resp) {
        try {
          var routeHdr = resp && resp.headers ? resp.headers.get('x-myserver-active-route') : '';
          if (routeHdr && window.MyServerDesktopUI && typeof window.MyServerDesktopUI.syncRouteFromHeader === 'function') {
            window.MyServerDesktopUI.syncRouteFromHeader(routeHdr);
          }
        } catch (_) {}
        return resp;
      });
    };
  }

  // Never register /sw.js inside Tauri WebView2.
  try {
    if (navigator.serviceWorker && typeof navigator.serviceWorker.register === 'function') {
      navigator.serviceWorker.register = function () {
        return Promise.resolve(null);
      };
    }
  } catch (_) {}

  // Open external target="_blank" links via OS default browser through validated Rust command.
  document.addEventListener('click', function (e) {
    var link = e.target && e.target.closest ? e.target.closest('a[target="_blank"]') : null;
    if (!link) return;
    if (link.id === 'btnPdfOpenTab') return;
    var href = String(link.getAttribute('href') || '').trim();
    if (!href || href === '#') return;
    var isHttp = /^https?:\/\//i.test(href);
    var isLocal = /^https?:\/\/(127\.0\.0\.1|localhost|tauri\.localhost)/i.test(href);
    if (isHttp && !isLocal && hasTauriInvoke()) {
      e.preventDefault();
      invokeCmd('open_in_browser', { url: href }).catch(function () {});
    }
  });

  // Route window.open() http(s) URLs (e.g. PDF preview "Open in New Tab") via OS default browser.
  if (typeof window.open === 'function' && !window.__myserverDesktopWindowOpenWrapped) {
    window.__myserverDesktopWindowOpenWrapped = true;
    var origWindowOpen = window.open.bind(window);
    window.open = function (url, target, features) {
      var raw = String(url || '').trim();
      if (raw && hasTauriInvoke()) {
        var rewritten = raw;
        var activeSrvUrl = String(window.__MYSERVER_ACTIVE_SERVER_URL__ || '').replace(/\/+$/, '');
        if (activeSrvUrl && /^https?:\/\/127\.0\.0\.1:\d+(?:\/|$)/i.test(raw)) {
          rewritten = raw.replace(/^https?:\/\/127\.0\.0\.1:\d+/i, activeSrvUrl);
        }
        if (/^https?:\/\//i.test(rewritten)) {
          invokeCmd('open_in_browser', { url: rewritten }).catch(function () {});
          return null;
        }
      }
      return origWindowOpen(url, target, features);
    };
  }

  window.MyServerDesktopBridge = {
    isNativeTauri: hasTauriInvoke,

    getBootstrap: function () {
      return invokeCmd('get_backend_bootstrap', {});
    },

    syncProfiles: function () {
      return invokeCmd('sync_backend_profiles', {});
    },

    resolveActiveRoute: function (forceLeaveLan) {
      return invokeCmd('resolve_active_backend_route', {
        forceLeaveLan: Boolean(forceLeaveLan)
      });
    },

    setRoutePreference: function (serverId, routePreference) {
      return invokeCmd('set_backend_route_preference', {
        serverId: String(serverId || ''),
        routePreference: String(routePreference || 'auto')
      });
    },

    updateRouteConfig: function (payload) {
      return invokeCmd('update_backend_route_config', {
        payload: payload || {}
      });
    },

    openExternalUrl: function (url) {
      return invokeCmd('open_in_browser', { url: String(url || '') });
    },

    hideWindow: function () {
      return invokeCmd('hide_backend_window', {});
    },

    openWithIntent: function (intent) {
      return invokeCmd('open_backend_window_with_intent', { intent: intent || {} });
    },

    consumePendingOpenIntent: function () {
      var pending = window.__MYSERVER_PENDING_OPEN_INTENT__ || null;
      window.__MYSERVER_PENDING_OPEN_INTENT__ = null;
      return pending;
    },

    getDefaultScanDir: function () {
      return invokeCmd('get_desktop_scan_default_dir', {});
    },

    pickLocalFolder: function (title) {
      return invokeCmd('pick_desktop_folder', {
        title: String(title || 'Choose Document Scanner Folder')
      });
    },

    saveLocalBase64File: function (dirPath, fileName, base64Data) {
      return invokeCmd('save_desktop_base64_file', {
        dirPath: String(dirPath || ''),
        fileName: String(fileName || ''),
        base64Data: String(base64Data || '')
      });
    },

    openLocalFolder: function (dirPath) {
      return invokeCmd('open_desktop_folder', {
        dirPath: String(dirPath || '')
      });
    },

    setDeviceIdentity: function (deviceId, deviceName) {
      cachedDeviceId = String(deviceId || '').trim();
      cachedDeviceName = String(deviceName || '').trim();
      window.__MYSERVER_DESKTOP_DEVICE_ID__ = cachedDeviceId;
      window.__MYSERVER_DESKTOP_DEVICE_NAME__ = cachedDeviceName;
    },

    getStableDeviceId: function () {
      return cachedDeviceId || String(window.__MYSERVER_DESKTOP_DEVICE_ID__ || '').trim();
    },

    getDeviceName: function () {
      return cachedDeviceName || String(window.__MYSERVER_DESKTOP_DEVICE_NAME__ || '').trim() || 'MyServer Desktop';
    }
  };
})();
