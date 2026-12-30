//! Local loopback reverse proxy on `127.0.0.1:<ephemeral_port>` for `backend-window`.
//!
//! Mirrors My-Server Android's Axum streaming proxy:
//! - Streams `/api/*` and `/s/*` (SSE, Range media, chunked uploads) with `DefaultBodyLimit::disable()`.
//! - Mirrors origin + credentials via `CorsLayer`, exposing `x-myserver-active-route`.
//! - Syncs server profiles & route transitions with Python Core Service (`/api/backend/*`).
//! - Emits `myserver:backend-route-changed` to `main` and `backend-window` on route transitions.

use crate::backend_routes::{
    is_private_or_local_url, normalize_route_preference, resolve_backend_route, BackendProfile,
    BackendProfilesSnapshot, BackendRouteResolution, CachedBackendRoute,
    ROUTE_REFRESH_INTERVAL_SECS,
};
use axum::body::Body;
use axum::extract::{DefaultBodyLimit, State};
use axum::http::{HeaderMap, HeaderName, HeaderValue, Method, Request, StatusCode, Uri};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use reqwest::Client;
use serde_json::json;
use std::collections::{HashMap, HashSet};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager};
use tokio::net::TcpListener;
use tokio::sync::RwLock;
use tower_http::cors::{AllowHeaders, AllowMethods, AllowOrigin, CorsLayer};

const ROUTE_HEARTBEAT_INTERVAL_SECS: u64 = 25;

fn token_sig_hash(tok: &str) -> u64 {
    let trimmed = tok.trim();
    if trimmed.is_empty() {
        return 0;
    }
    let mut hash: u64 = 0xcbf29ce484222325;
    for &b in trimmed.as_bytes() {
        hash ^= b as u64;
        hash = hash.wrapping_mul(0x100000001b3);
    }
    hash
}

#[derive(Clone)]
pub struct BackendProxyState {
    pub app_handle: AppHandle,
    pub snapshot: Arc<RwLock<BackendProfilesSnapshot>>,
    pub route_cache: Arc<RwLock<HashMap<String, CachedBackendRoute>>>,
    pub route_refresh_inflight: Arc<RwLock<HashSet<String>>>,
    pub probe_lock: Arc<tokio::sync::Mutex<()>>,
    pub strict_client: Client,
    pub lan_client: Client,
    pub proxy_port: u16,
}

impl BackendProxyState {
    pub fn proxy_base_url(&self) -> String {
        format!("http://127.0.0.1:{}", self.proxy_port)
    }

    pub fn client_for_url(&self, url: &str) -> &Client {
        if is_private_or_local_url(url) {
            &self.lan_client
        } else {
            &self.strict_client
        }
    }

    pub async fn get_active_profile(&self) -> Option<BackendProfile> {
        let snap = self.snapshot.read().await;
        if !snap.active_server_id.is_empty() {
            if let Some(found) = snap.servers.iter().find(|s| s.id == snap.active_server_id) {
                return Some(found.clone());
            }
        }
        snap.servers.first().cloned()
    }

    pub async fn refresh_profiles_from_core(&self) -> Result<BackendProfilesSnapshot, String> {
        let raw = crate::call_core_api_json("backend/profiles", json!({})).await?;
        let parsed: BackendProfilesSnapshot = serde_json::from_value(raw)
            .map_err(|e| format!("Gagal mem-parsing profil Backend dari Core: {}", e))?;
        let valid_ids: HashSet<String> = parsed.servers.iter().map(|s| s.id.clone()).collect();
        let next_auth = parsed
            .servers
            .iter()
            .find(|s| s.id == parsed.active_server_id)
            .and_then(|s| s.auth.as_ref());
        let next_sig = (
            parsed.active_server_id.clone(),
            parsed.login_mode.clone(),
            next_auth.map(|a| a.source.clone()).unwrap_or_default(),
            next_auth.map(|a| a.username.to_ascii_lowercase()).unwrap_or_default(),
            next_auth.map(|a| !a.access_token.trim().is_empty()).unwrap_or(false),
            next_auth.map(|a| token_sig_hash(&a.access_token)).unwrap_or(0),
        );
        let should_emit_profiles = {
            let mut snap = self.snapshot.write().await;
            let prev_auth = snap
                .servers
                .iter()
                .find(|s| s.id == snap.active_server_id)
                .and_then(|s| s.auth.as_ref());
            let prev_sig = (
                snap.active_server_id.clone(),
                snap.login_mode.clone(),
                prev_auth.map(|a| a.source.clone()).unwrap_or_default(),
                prev_auth.map(|a| a.username.to_ascii_lowercase()).unwrap_or_default(),
                prev_auth.map(|a| !a.access_token.trim().is_empty()).unwrap_or(false),
                prev_auth.map(|a| token_sig_hash(&a.access_token)).unwrap_or(0),
            );
            let changed = !prev_sig.0.is_empty() && prev_sig != next_sig;
            *snap = parsed.clone();
            changed
        };
        {
            let mut cache = self.route_cache.write().await;
            cache.retain(|k, _| valid_ids.contains(k));
        }
        if should_emit_profiles {
            crate::screen_supervisor::on_account_context_changed(
                &self.app_handle,
                "account_or_server_changed",
            );
            emit_backend_event(
                &self.app_handle,
                "myserver:backend-profiles-updated",
                &json!({
                    "active_server_id": parsed.active_server_id,
                    "login_mode": parsed.login_mode,
                }),
            );
        }
        Ok(parsed)
    }

    pub async fn apply_and_broadcast_route(&self, res: &BackendRouteResolution) {
        let now = Instant::now();
        let latency_opt = match res.active_route.as_str() {
            "primary" => res.primary_latency_ms,
            "secondary" => res.secondary_latency_ms,
            "remote" => res.remote_latency_ms,
            _ => None,
        };
        let (changed, should_report_core) = {
            let mut cache = self.route_cache.write().await;
            let prev = cache.get(&res.server_id);
            let is_changed = match prev {
                Some(entry) => {
                    entry.route_name != res.active_route || entry.base_url != res.active_base_url
                }
                None => true,
            };
            let needs_heartbeat = match prev.and_then(|e| e.reported_at) {
                Some(ts) => ts.elapsed() >= Duration::from_secs(ROUTE_HEARTBEAT_INTERVAL_SECS),
                None => true,
            };
            let do_report = (is_changed || needs_heartbeat) && !res.active_base_url.is_empty();
            let reported_at = if do_report {
                Some(now)
            } else {
                prev.and_then(|e| e.reported_at)
            };
            cache.insert(
                res.server_id.clone(),
                CachedBackendRoute {
                    route_name: res.active_route.clone(),
                    base_url: res.active_base_url.clone(),
                    latency_ms: latency_opt,
                    lan_fail_streak: res.lan_fail_streak,
                    checked_at: now,
                    reported_at,
                },
            );
            (is_changed, do_report)
        };

        {
            let mut snap = self.snapshot.write().await;
            if let Some(srv) = snap.servers.iter_mut().find(|s| s.id == res.server_id) {
                srv.active_route = Some(res.active_route.clone());
                srv.active_base_url = Some(res.active_base_url.clone());
                srv.last_latency_ms = latency_opt.or(srv.last_latency_ms);
            }
        }

        if (changed || should_report_core) && !res.active_base_url.is_empty() {
            let payload = json!({
                "server_id": res.server_id,
                "active_route": res.active_route,
                "active_base_url": res.active_base_url,
                "latency_ms": latency_opt,
                "lan_fail_streak": res.lan_fail_streak,
                "primary_ok": res.primary_ok,
                "secondary_ok": res.secondary_ok,
                "remote_ok": res.remote_ok,
            });
            if changed {
                emit_backend_route_changed(&self.app_handle, &payload);
            }
            if should_report_core {
                let core_payload = payload.clone();
                tokio::spawn(async move {
                    let _ = crate::call_core_api_json("backend/route_state", core_payload).await;
                });
            }
        }
    }

    pub async fn resolve_active_route(&self, force_leave_lan: bool) -> Result<BackendRouteResolution, String> {
        if let Err(err) = self.refresh_profiles_from_core().await {
            crate::trace_log(&format!("refresh_profiles_from_core warning: {}", err));
        }
        let active = self
            .get_active_profile()
            .await
            .ok_or_else(|| "Belum ada server yang dikonfigurasi.".to_string())?;
        let (prev_route, prev_streak) = {
            let cache = self.route_cache.read().await;
            match cache.get(&active.id) {
                Some(entry) => (Some(entry.route_name.clone()), entry.lan_fail_streak),
                None => (active.active_route.clone(), 0),
            }
        };
        let res = resolve_backend_route(
            &active,
            prev_route.as_deref(),
            prev_streak,
            force_leave_lan,
        )
        .await;
        self.apply_and_broadcast_route(&res).await;
        Ok(res)
    }
}

pub fn emit_backend_event(app: &AppHandle, event_name: &str, payload: &serde_json::Value) {
    let Ok(json_str) = serde_json::to_string(payload) else {
        return;
    };
    let script = format!(
        "window.dispatchEvent(new CustomEvent('{}', {{ detail: {} }}));",
        event_name, json_str
    );
    for (label, wv) in app.webview_windows() {
        if label == "backend-window"
            || label == "main"
            || label == "screen-viewer"
            || label.starts_with("screen-viewer-")
        {
            let _ = wv.eval(&script);
        }
    }
}

pub fn emit_backend_route_changed(app: &AppHandle, payload: &serde_json::Value) {
    emit_backend_event(app, "myserver:backend-route-changed", payload);
}

pub fn emit_backend_open_intent(app: &AppHandle, payload: &serde_json::Value) {
    let Ok(json_str) = serde_json::to_string(payload) else {
        return;
    };
    let script = format!(
        "(function(){{try{{var d={};window.__MYSERVER_PENDING_OPEN_INTENT__=d;window.dispatchEvent(new CustomEvent('myserver:open-intent',{{detail:d}}));}}catch(e){{}}}})();",
        json_str
    );
    if let Some(wv) = app.get_webview_window("backend-window") {
        let _ = wv.eval(&script);
    }
}

fn spawn_route_refresh(state: &BackendProxyState, profile: &BackendProfile) {
    let profile_id = profile.id.clone();
    let prof_clone = profile.clone();
    let state_clone = state.clone();
    tokio::spawn(async move {
        {
            let mut set = state_clone.route_refresh_inflight.write().await;
            if !set.insert(profile_id.clone()) {
                return;
            }
        }
        let (prev_route, prev_streak) = {
            let cache = state_clone.route_cache.read().await;
            match cache.get(&profile_id) {
                Some(entry) => (Some(entry.route_name.clone()), entry.lan_fail_streak),
                None => (prof_clone.active_route.clone(), 0),
            }
        };
        let res = resolve_backend_route(&prof_clone, prev_route.as_deref(), prev_streak, false).await;
        state_clone.apply_and_broadcast_route(&res).await;
        let mut set = state_clone.route_refresh_inflight.write().await;
        set.remove(&profile_id);
    });
}

async fn resolve_proxy_route(
    state: &BackendProxyState,
    profile: &BackendProfile,
) -> (String, String) {
    let pref = normalize_route_preference(Some(&profile.route_preference));
    if pref == "primary" {
        return ("primary".to_string(), profile.primary_base_url.clone());
    }
    if pref == "secondary" {
        return ("secondary".to_string(), profile.secondary_base_url.clone());
    }
    if pref == "remote" {
        return ("remote".to_string(), profile.remote_base_url.clone());
    }
    if !profile.auto_failover || !profile.has_alternate_route() {
        let first = profile
            .ordered_auto_routes()
            .into_iter()
            .next()
            .unwrap_or(("primary", profile.primary_base_url.clone()));
        return (first.0.to_string(), first.1);
    }

    let cached_opt = {
        let cache = state.route_cache.read().await;
        cache.get(&profile.id).cloned()
    };
    if let Some(entry) = cached_opt {
        if entry.checked_at.elapsed() >= Duration::from_secs(ROUTE_REFRESH_INTERVAL_SECS) {
            spawn_route_refresh(state, profile);
        }
        return (entry.route_name, entry.base_url);
    }
    if let (Some(ar), Some(ab)) = (&profile.active_route, &profile.active_base_url) {
        if !ab.is_empty() {
            spawn_route_refresh(state, profile);
            return (ar.clone(), ab.clone());
        }
    }

    let _guard = state.probe_lock.lock().await;
    if let Some(entry) = state.route_cache.read().await.get(&profile.id).cloned() {
        return (entry.route_name, entry.base_url);
    }
    let res = resolve_backend_route(profile, None, 0, false).await;
    state.apply_and_broadcast_route(&res).await;
    (res.active_route, res.active_base_url)
}

fn is_hop_by_hop_header(lower: &str) -> bool {
    matches!(
        lower,
        "connection"
            | "keep-alive"
            | "proxy-authenticate"
            | "proxy-authorization"
            | "te"
            | "trailers"
            | "transfer-encoding"
            | "upgrade"
            | "expect"
    )
}

fn collect_connection_header_tokens(headers: &HeaderMap) -> HashSet<String> {
    let mut out = HashSet::new();
    for val in headers.get_all("connection").iter() {
        if let Ok(s) = val.to_str() {
            for tok in s.split(',') {
                let clean = tok.trim().to_ascii_lowercase();
                if !clean.is_empty() {
                    out.insert(clean);
                }
            }
        }
    }
    out
}

fn build_outgoing_request(
    state: &BackendProxyState,
    reqwest_method: reqwest::Method,
    target_url: &str,
    headers: &HeaderMap,
    drop_body: bool,
) -> reqwest::RequestBuilder {
    let conn_tokens = collect_connection_header_tokens(headers);
    let mut outgoing = state.client_for_url(target_url).request(reqwest_method, target_url);
    for (name, value) in headers.iter() {
        let lower = name.as_str().to_ascii_lowercase();
        if lower == "host"
            || is_hop_by_hop_header(&lower)
            || conn_tokens.contains(&lower)
            || (drop_body && lower == "content-length")
        {
            continue;
        }
        if let (Ok(hn), Ok(hv)) = (
            reqwest::header::HeaderName::from_bytes(name.as_str().as_bytes()),
            reqwest::header::HeaderValue::from_bytes(value.as_bytes()),
        ) {
            outgoing = outgoing.header(hn, hv);
        }
    }
    outgoing
}

async fn proxy_health(State(state): State<BackendProxyState>) -> impl IntoResponse {
    let snap = state.snapshot.read().await.clone();
    let active = if !snap.active_server_id.is_empty() {
        snap.servers.iter().find(|s| s.id == snap.active_server_id).cloned()
    } else {
        snap.servers.first().cloned()
    };
    let cached = if let Some(ref srv) = active {
        let cache = state.route_cache.read().await;
        cache.get(&srv.id).cloned()
    } else {
        None
    };

    let active_route = cached
        .as_ref()
        .map(|c| c.route_name.clone())
        .or_else(|| active.as_ref().and_then(|s| s.active_route.clone()))
        .unwrap_or_else(|| "primary".to_string());
    let active_base_url = cached
        .as_ref()
        .map(|c| c.base_url.clone())
        .or_else(|| active.as_ref().and_then(|s| s.active_base_url.clone()))
        .or_else(|| active.as_ref().map(|s| s.primary_base_url.clone()))
        .unwrap_or_default();

    Json(json!({
        "ok": true,
        "proxy_port": state.proxy_port,
        "active_server_id": active.as_ref().map(|s| s.id.clone()),
        "active_route": active_route,
        "active_base_url": active_base_url,
        "primary_base_url": active.as_ref().map(|s| s.primary_base_url.clone()),
        "secondary_base_url": active.as_ref().map(|s| s.secondary_base_url.clone()),
        "remote_base_url": active.as_ref().map(|s| s.remote_base_url.clone()),
        "auto_failover": active.as_ref().map(|s| s.auto_failover).unwrap_or(true),
        "route_preference": active.as_ref().map(|s| s.route_preference.clone()).unwrap_or_else(|| "auto".to_string()),
        "login_mode": snap.login_mode,
    }))
}

async fn forward_to_active_server(
    State(state): State<BackendProxyState>,
    method: Method,
    uri: Uri,
    headers: HeaderMap,
    req: Request<Body>,
) -> Response {
    let mut active_opt = state.get_active_profile().await;
    if active_opt.is_none() {
        let _ = state.refresh_profiles_from_core().await;
        active_opt = state.get_active_profile().await;
    }
    let Some(active_profile) = active_opt else {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(json!({
                "detail": "Belum ada server MyServer Backend yang dikonfigurasi."
            })),
        )
            .into_response();
    };

    let (chosen_route, base_url) = resolve_proxy_route(&state, &active_profile).await;
    if base_url.trim().is_empty() {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(json!({
                "detail": "Rute URL MyServer Backend kosong. Periksa pengaturan LAN/WAN server."
            })),
        )
            .into_response();
    }

    let path_and_query = uri.path_and_query().map(|pq| pq.as_str()).unwrap_or("/");
    let target_url = format!("{}{}", base_url.trim_end_matches('/'), path_and_query);
    let reqwest_method = match reqwest::Method::from_bytes(method.as_str().as_bytes()) {
        Ok(m) => m,
        Err(_) => return (StatusCode::BAD_REQUEST, "Unsupported HTTP method").into_response(),
    };

    let is_idempotent = method == Method::GET || method == Method::HEAD;
    let mut outgoing = build_outgoing_request(
        &state,
        reqwest_method.clone(),
        &target_url,
        &headers,
        is_idempotent,
    );
    if !is_idempotent {
        let req_stream = req.into_body().into_data_stream();
        outgoing = outgoing.body(reqwest::Body::wrap_stream(req_stream));
    }

    let mut effective_route = chosen_route.clone();
    let upstream = match outgoing.send().await {
        Ok(r) => r,
        Err(primary_err) => {
            let can_failover = active_profile.auto_failover
                && normalize_route_preference(Some(&active_profile.route_preference)) == "auto";
            let alt_candidates: Vec<(&'static str, String)> = if can_failover {
                active_profile
                    .ordered_auto_routes()
                    .into_iter()
                    .filter(|(r, u)| *r != chosen_route.as_str() && u.as_str() != base_url.as_str())
                    .collect()
            } else {
                Vec::new()
            };

            if is_idempotent && !alt_candidates.is_empty() {
                let mut found_resp = None;
                let mut last_err = primary_err.to_string();
                for (alt_name, alt_base) in alt_candidates {
                    let alt_url = format!("{}{}", alt_base.trim_end_matches('/'), path_and_query);
                    let retry_req = build_outgoing_request(
                        &state,
                        reqwest_method.clone(),
                        &alt_url,
                        &headers,
                        true,
                    );
                    match retry_req.send().await {
                        Ok(r) => {
                            effective_route = alt_name.to_string();
                            // Let the 2-strike anti-flap probe confirm before switching route_cache & reconnecting WS.
                            spawn_route_refresh(&state, &active_profile);
                            found_resp = Some(r);
                            break;
                        }
                        Err(e2) => {
                            last_err = e2.to_string();
                        }
                    }
                }
                match found_resp {
                    Some(r) => r,
                    None => {
                        return (
                            StatusCode::BAD_GATEWAY,
                            Json(json!({
                                "detail": format!("Tidak dapat menjangkau MyServer Backend ({}): {}", base_url, last_err)
                            })),
                        )
                            .into_response();
                    }
                }
            } else {
                if can_failover {
                    spawn_route_refresh(&state, &active_profile);
                }
                return (
                    StatusCode::BAD_GATEWAY,
                    Json(json!({
                        "detail": format!("Tidak dapat menjangkau MyServer Backend ({}): {}", base_url, primary_err)
                    })),
                )
                    .into_response();
            }
        }
    };

    let status = StatusCode::from_u16(upstream.status().as_u16()).unwrap_or(StatusCode::BAD_GATEWAY);
    let mut resp_conn_tokens = HashSet::new();
    for val in upstream.headers().get_all("connection").iter() {
        if let Ok(s) = val.to_str() {
            for tok in s.split(',') {
                let clean = tok.trim().to_ascii_lowercase();
                if !clean.is_empty() {
                    resp_conn_tokens.insert(clean);
                }
            }
        }
    }
    let mut resp_builder = Response::builder().status(status);
    for (name, value) in upstream.headers().iter() {
        let lower = name.as_str().to_ascii_lowercase();
        // Strip hop-by-hop and upstream CORS/Vary headers so CorsLayer emits a single authoritative set.
        if is_hop_by_hop_header(&lower)
            || resp_conn_tokens.contains(&lower)
            || lower.starts_with("access-control-")
            || lower == "vary"
        {
            continue;
        }
        if let (Ok(hn), Ok(hv)) = (
            HeaderName::from_bytes(name.as_str().as_bytes()),
            HeaderValue::from_bytes(value.as_bytes()),
        ) {
            resp_builder = resp_builder.header(hn, hv);
        }
    }
    if let Ok(hv) = HeaderValue::from_str(&effective_route) {
        resp_builder = resp_builder.header(HeaderName::from_static("x-myserver-active-route"), hv);
    }
    let body = Body::from_stream(upstream.bytes_stream());
    resp_builder
        .body(body)
        .unwrap_or_else(|_| (StatusCode::INTERNAL_SERVER_ERROR, "Proxy build error").into_response())
}

fn spawn_background_route_monitor(state: BackendProxyState) {
    tokio::spawn(async move {
        // Give Core Service a brief moment to boot on cold start.
        tokio::time::sleep(Duration::from_secs(2)).await;
        let mut ticker = tokio::time::interval(Duration::from_secs(ROUTE_REFRESH_INTERVAL_SECS));
        loop {
            ticker.tick().await;
            if let Err(err) = state.resolve_active_route(false).await {
                crate::trace_log(&format!("backend route monitor tick: {}", err));
            }
        }
    });
}

/// Starts the local loopback proxy on `127.0.0.1:0` and returns the managed state.
pub async fn start_local_proxy(app_handle: AppHandle) -> Result<BackendProxyState, String> {
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .map_err(|e| format!("Failed to bind local Backend proxy: {}", e))?;
    let port = listener
        .local_addr()
        .map_err(|e| format!("Failed to inspect local Backend proxy address: {}", e))?
        .port();

    let strict_client = Client::builder()
        .connect_timeout(Duration::from_millis(4500))
        .pool_max_idle_per_host(8)
        .tcp_nodelay(true)
        .redirect(reqwest::redirect::Policy::none())
        .danger_accept_invalid_certs(false)
        .build()
        .map_err(|e| format!("Failed to create strict Backend proxy HTTP client: {}", e))?;

    let lan_client = Client::builder()
        .connect_timeout(Duration::from_millis(4500))
        .pool_max_idle_per_host(8)
        .tcp_nodelay(true)
        .redirect(reqwest::redirect::Policy::none())
        .danger_accept_invalid_certs(true)
        .build()
        .map_err(|e| format!("Failed to create LAN Backend proxy HTTP client: {}", e))?;

    let state = BackendProxyState {
        app_handle,
        snapshot: Arc::new(RwLock::new(BackendProfilesSnapshot::default())),
        route_cache: Arc::new(RwLock::new(HashMap::new())),
        route_refresh_inflight: Arc::new(RwLock::new(HashSet::new())),
        probe_lock: Arc::new(tokio::sync::Mutex::new(())),
        strict_client,
        lan_client,
        proxy_port: port,
    };

    let cors = CorsLayer::new()
        .allow_origin(AllowOrigin::list([
            HeaderValue::from_static("http://tauri.localhost"),
            HeaderValue::from_static("https://tauri.localhost"),
            HeaderValue::from_static("tauri://localhost"),
        ]))
        .allow_credentials(true)
        .allow_methods(AllowMethods::mirror_request())
        .allow_headers(AllowHeaders::mirror_request())
        .expose_headers([
            HeaderName::from_static("x-myserver-active-route"),
            HeaderName::from_static("content-length"),
            HeaderName::from_static("content-disposition"),
            HeaderName::from_static("content-range"),
            HeaderName::from_static("accept-ranges"),
            HeaderName::from_static("etag"),
            HeaderName::from_static("last-modified"),
        ]);

    let app = Router::new()
        .route("/_desktop/health", get(proxy_health))
        .fallback(forward_to_active_server)
        .layer(DefaultBodyLimit::disable())
        .layer(cors)
        .with_state(state.clone());

    let serve_handle = tokio::spawn(async move {
        if let Err(e) = axum::serve(listener, app).await {
            log::error!("Local Backend proxy stopped: {}", e);
        }
    });
    let _ = serve_handle;

    spawn_background_route_monitor(state.clone());
    Ok(state)
}
