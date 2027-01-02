#!/usr/bin/env python3
"""
Sync MyServer Backend Web UI (`explorer.html` + `app/static/`) into
`MyServer Desktop Companion UI/public/backend/` for native Tauri bundling.

Usage:
    python3 scripts/sync-backend-ui.py            # Sync files & verify parity
    python3 scripts/sync-backend-ui.py --check    # Verify music-player.{js,css} parity only
"""

import argparse
import filecmp
import os
import re
import shutil
import sys

BETA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSPACE_ROOT = os.path.dirname(os.path.dirname(BETA_DIR))
BACKEND_ROOT = os.path.join(WORKSPACE_ROOT, "MyServer Backend by algitha")
ANDROID_ROOT = os.path.join(WORKSPACE_ROOT, "My-Server-Android")
DEST_DIR = os.path.join(BETA_DIR, "MyServer Desktop Companion UI", "public", "backend")
DEST_STATIC_DIR = os.path.join(DEST_DIR, "static")

PARITY_FILES = ("music-player.js", "music-player.css", "screen-stream.js", "screen-stream.css")


def transform_explorer_html(html: str) -> str:
    """Apply minimal, idempotent Desktop Tauri shell adaptations to explorer.html."""
    out = html

    # 1. Remove PWA manifest link (prevents 404 console error on tauri.localhost).
    out = re.sub(
        r'^[ \t]*<link rel="manifest" href="/manifest\.webmanifest">\r?\n?',
        "",
        out,
        count=1,
        flags=re.MULTILINE,
    )

    # 2. Allow desktop-modules.js to reassign backendOrigin to the Rust loopback proxy URL.
    if "const backendOrigin = window.location.origin;" in out:
        out = out.replace(
            "const backendOrigin = window.location.origin;",
            "let backendOrigin = window.location.origin;",
            1,
        )
    elif "let backendOrigin = window.location.origin;" not in out:
        raise RuntimeError("Could not find backendOrigin declaration in explorer.html")

    # 3. Rewrite root-relative /static/ references to ./static/ so backend/ stays self-contained.
    out = out.replace("'/static/", "'./static/")
    out = out.replace('"/static/', '"./static/')

    # 4. Defer initial checkAuthOnLoad() until desktop-modules.js sets proxy backendOrigin & auth mode.
    auth_call_pattern = "      checkAuthOnLoad();\n    });"
    auth_call_pattern_crlf = "      checkAuthOnLoad();\r\n    });"
    if auth_call_pattern in out:
        out = out.replace(
            auth_call_pattern,
            "      if (!window.__MYSERVER_DESKTOP_SHELL__) { checkAuthOnLoad(); }\n    });",
            1,
        )
    elif auth_call_pattern_crlf in out:
        out = out.replace(
            auth_call_pattern_crlf,
            "      if (!window.__MYSERVER_DESKTOP_SHELL__) { checkAuthOnLoad(); }\r\n    });",
            1,
        )
    elif "if (!window.__MYSERVER_DESKTOP_SHELL__) { checkAuthOnLoad(); }" not in out:
        raise RuntimeError("Could not find DOMContentLoaded checkAuthOnLoad() hook in explorer.html")

    # 5. Disable Service Worker registration inside the native Desktop Tauri WebView.
    sw_old = "if ('serviceWorker' in navigator && !window.location.pathname.startsWith('/s/'))"
    sw_new = "if (!window.__MYSERVER_DESKTOP_SHELL__ && 'serviceWorker' in navigator && !window.location.pathname.startsWith('/s/'))"
    if sw_old in out:
        out = out.replace(sw_old, sw_new, 1)

    # 6. Inject desktop shell flag, CSS, and bridge inside <head>.
    head_inject = (
        '  <script>window.__MYSERVER_DESKTOP_SHELL__ = true;</script>\n'
        '  <link rel="stylesheet" href="./desktop-modules.css">\n'
        '  <script src="./desktop-bridge.js"></script>\n'
    )
    if "./desktop-bridge.js" not in out:
        if "</head>" not in out:
            raise RuntimeError("Missing </head> tag in explorer.html")
        out = out.replace("</head>", head_inject + "</head>", 1)

    # 7. Inject desktop-modules.js right before music-player.js so globals & bridge are ready first.
    if "./desktop-modules.js" not in out:
        marker = re.search(r'^[ \t]*<script src="\./static/vendor/music-player\.js[^"]*"></script>', out, flags=re.MULTILINE)
        if not marker:
            raise RuntimeError("Missing music-player.js script tag in explorer.html")
        insert_at = marker.start()
        out = out[:insert_at] + '  <script src="./desktop-modules.js"></script>\n' + out[insert_at:]

    # 8. M5: Include window.MyServerDesktopUI alongside MyServerAndroidUI for scope key, route badge, and server name.
    scope_old = (
        "      const aid = window.MyServerAndroidUI && typeof window.MyServerAndroidUI.getActiveServerId === 'function'\n"
        "        ? window.MyServerAndroidUI.getActiveServerId()\n"
        "        : '';"
    )
    scope_new = (
        "      const aid = (window.MyServerDesktopUI && typeof window.MyServerDesktopUI.getActiveServerId === 'function'\n"
        "        ? window.MyServerDesktopUI.getActiveServerId()\n"
        "        : '')\n"
        "        || (window.MyServerAndroidUI && typeof window.MyServerAndroidUI.getActiveServerId === 'function'\n"
        "          ? window.MyServerAndroidUI.getActiveServerId()\n"
        "          : '');"
    )
    if scope_old in out:
        out = out.replace(scope_old, scope_new, 1)
    elif "window.MyServerDesktopUI.getActiveServerId" not in out:
        raise RuntimeError("Could not find getActiveServerScopeKey hook in explorer.html")

    route_old = (
        "      const srv = (window.MyServerAndroidUI && typeof window.MyServerAndroidUI.getActiveServer === 'function')\n"
        "        ? window.MyServerAndroidUI.getActiveServer()\n"
        "        : null;\n"
        "      if (srv && srv.secondary_base_url) {\n"
        "        return srv.active_route === 'secondary' ? 'WAN' : 'LAN';\n"
        "      }"
    )
    route_new = (
        "      const srv = (window.MyServerDesktopUI && typeof window.MyServerDesktopUI.getActiveServer === 'function'\n"
        "        ? window.MyServerDesktopUI.getActiveServer()\n"
        "        : null)\n"
        "        || ((window.MyServerAndroidUI && typeof window.MyServerAndroidUI.getActiveServer === 'function')\n"
        "          ? window.MyServerAndroidUI.getActiveServer()\n"
        "          : null);\n"
        "      if (srv && srv.active_route === 'remote') return 'P2P';\n"
        "      if (srv && srv.secondary_base_url) {\n"
        "        return srv.active_route === 'secondary' ? 'WAN' : 'LAN';\n"
        "      }"
    )
    if route_old in out:
        out = out.replace(route_old, route_new, 1)
    elif "srv.active_route === 'remote'" not in out:
        raise RuntimeError("Could not find v3DetectConnectionRouteTag hook in explorer.html")

    name_old = (
        "    function v3GetConnectedServerName() {\n"
        "      const srv = (window.MyServerAndroidUI && typeof window.MyServerAndroidUI.getActiveServer === 'function')\n"
        "        ? window.MyServerAndroidUI.getActiveServer()\n"
        "        : null;"
    )
    name_new = (
        "    function v3GetConnectedServerName() {\n"
        "      const srv = (window.MyServerDesktopUI && typeof window.MyServerDesktopUI.getActiveServer === 'function'\n"
        "        ? window.MyServerDesktopUI.getActiveServer()\n"
        "        : null)\n"
        "        || ((window.MyServerAndroidUI && typeof window.MyServerAndroidUI.getActiveServer === 'function')\n"
        "          ? window.MyServerAndroidUI.getActiveServer()\n"
        "          : null);"
    )
    if name_old in out:
        out = out.replace(name_old, name_new, 1)
    elif "window.MyServerDesktopUI.getActiveServer" not in out:
        raise RuntimeError("Could not find v3GetConnectedServerName hook in explorer.html")

    # 9. M8: Avoid emitting tauri.localhost in public share URLs; fall back to active server URL.
    share_old = "const base = (shareObj.public_base_url || cachedPublicBaseUrl || window.location.origin).replace(/\\/+$/, '');"
    share_new = "const base = (shareObj.public_base_url || cachedPublicBaseUrl || window.__MYSERVER_ACTIVE_SERVER_URL__ || '').replace(/\\/+$/, '');"
    if share_old in out:
        out = out.replace(share_old, share_new, 1)
    elif "cachedPublicBaseUrl || window.__MYSERVER_ACTIVE_SERVER_URL__" not in out:
        raise RuntimeError("Could not find buildFullPublicShareUrl hook in explorer.html")

    return out


def check_parity(require_desktop: bool = True) -> int:
    errors = []
    backend_vendor = os.path.join(BACKEND_ROOT, "app", "static", "vendor")
    android_ui = os.path.join(ANDROID_ROOT, "ui")
    desktop_vendor = os.path.join(DEST_STATIC_DIR, "vendor")

    for fname in PARITY_FILES:
        b_path = os.path.join(backend_vendor, fname)
        a_path = os.path.join(android_ui, fname)
        d_path = os.path.join(desktop_vendor, fname)
        if not os.path.isfile(b_path):
            errors.append(f"Missing Backend file: {b_path}")
            continue
        if os.path.isfile(a_path) and not filecmp.cmp(b_path, a_path, shallow=False):
            errors.append(f"Parity drift between Backend and Android: {fname}")
        if require_desktop:
            if not os.path.isfile(d_path):
                errors.append(f"Missing Desktop synced file: {d_path}")
            elif not filecmp.cmp(b_path, d_path, shallow=False):
                errors.append(f"Parity drift between Backend and Desktop: {fname}")

    if require_desktop:
        dest_html = os.path.join(DEST_DIR, "index.html")
        if not os.path.isfile(dest_html):
            errors.append(f"Missing Desktop synced HTML: {dest_html}")
        else:
            with open(dest_html, "r", encoding="utf-8") as fh:
                desktop_html = fh.read()

            required_markers = (
                "window.__MYSERVER_DESKTOP_SHELL__ = true;",
                "./desktop-modules.css",
                "./desktop-bridge.js",
                "./desktop-modules.js",
                "let backendOrigin = window.location.origin;",
                "if (!window.__MYSERVER_DESKTOP_SHELL__) { checkAuthOnLoad(); }",
                "window.MyServerDesktopUI.getActiveServerId",
                "window.__MYSERVER_ACTIVE_SERVER_URL__",
            )
            for marker in required_markers:
                if marker not in desktop_html:
                    errors.append(f"Desktop index.html missing required shell marker: {marker}")

            forbidden_patterns = (
                "const backendOrigin = window.location.origin;",
                'href="/static/',
                'src="/static/',
                '<link rel="manifest" href="/manifest.webmanifest">',
            )
            for pattern in forbidden_patterns:
                if pattern in desktop_html:
                    errors.append(f"Desktop index.html contains forbidden raw-backend pattern: {pattern}")

    if errors:
        for e in errors:
            print(f"[ERROR] {e}", file=sys.stderr)
        return 1
    files_str = ", ".join(PARITY_FILES)
    if require_desktop:
        print(f"[OK] Parity verified ({files_str}) + Desktop index.html shell markers intact.")
    else:
        print(f"[OK] Parity verified ({files_str}).")
    return 0


def sync_assets(backend_dir: str) -> int:
    tpl_path = os.path.join(backend_dir, "app", "templates", "explorer.html")
    static_src = os.path.join(backend_dir, "app", "static")
    if not os.path.isfile(tpl_path):
        print(f"[ERROR] Missing template: {tpl_path}", file=sys.stderr)
        return 1
    if not os.path.isdir(static_src):
        print(f"[ERROR] Missing static directory: {static_src}", file=sys.stderr)
        return 1

    os.makedirs(DEST_DIR, exist_ok=True)
    if os.path.isdir(DEST_STATIC_DIR):
        shutil.rmtree(DEST_STATIC_DIR)
    shutil.copytree(static_src, DEST_STATIC_DIR)

    with open(tpl_path, "r", encoding="utf-8") as fh:
        raw_html = fh.read()
    transformed = transform_explorer_html(raw_html)
    dest_html = os.path.join(DEST_DIR, "index.html")
    with open(dest_html, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(transformed)

    print(f"[OK] Synced explorer.html -> {dest_html}")
    print(f"[OK] Synced static assets -> {DEST_STATIC_DIR}")
    return check_parity(require_desktop=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync Backend Web UI into My-Server Desktop.")
    parser.add_argument("--backend-dir", default=BACKEND_ROOT, help="Path to MyServer Backend by algitha repo")
    parser.add_argument("--check", action="store_true", help="Verify music-player parity only")
    args = parser.parse_args()

    if args.check:
        return check_parity(require_desktop=True)
    return sync_assets(args.backend_dir)


if __name__ == "__main__":
    raise SystemExit(main())
