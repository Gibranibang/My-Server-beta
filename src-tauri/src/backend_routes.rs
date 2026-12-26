//! Backend LAN / WAN / P2P URL normalization, profile models, and auto-route resolver.
//!
//! Single source of truth stays in Python Core Service (`config.json`).
//! Rust mirrors the locked Decision 3 policy:
//! - Probe order in `auto`: LAN (1800ms) -> WAN HTTPS (4000ms) -> P2P (2500ms)
//! - Always probe LAN first so clients returning home re-lock onto LAN automatically
//! - Anti-flap: require 2 consecutive LAN failures before leaving LAN (unless forced)

use reqwest::Client;
use serde::{Deserialize, Serialize};
use std::net::IpAddr;
use std::sync::OnceLock;
use std::time::{Duration, Instant};
use url::Url;

pub const DEFAULT_BACKEND_PORT: u16 = 8080;
pub const PROBE_LAN_TIMEOUT_MS: u64 = 1800;
pub const PROBE_WAN_TIMEOUT_MS: u64 = 4000;
pub const PROBE_REMOTE_TIMEOUT_MS: u64 = 2500;
pub const LAN_FAIL_THRESHOLD: u32 = 2;
pub const ROUTE_REFRESH_INTERVAL_SECS: u64 = 30;

fn default_true() -> bool {
    true
}

fn default_route_pref() -> String {
    "auto".to_string()
}

fn default_login_mode() -> String {
    "follow_file_manager".to_string()
}

fn default_lang() -> String {
    "en".to_string()
}

fn default_theme() -> String {
    "dark".to_string()
}

pub fn normalize_route_preference(raw: Option<&str>) -> String {
    match raw.unwrap_or("auto").trim().to_ascii_lowercase().as_str() {
        "primary" => "primary".to_string(),
        "secondary" => "secondary".to_string(),
        "remote" => "remote".to_string(),
        _ => "auto".to_string(),
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct BackendAuthSession {
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub username: String,
    #[serde(default)]
    pub role: String,
    #[serde(default)]
    pub access_token: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BackendProfile {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub backend_lan_url: String,
    #[serde(default)]
    pub backend_wan_url: String,
    #[serde(default)]
    pub derived_lan_url: String,
    #[serde(default)]
    pub primary_base_url: String,
    #[serde(default)]
    pub secondary_base_url: String,
    #[serde(default)]
    pub remote_base_url: String,
    #[serde(default = "default_route_pref")]
    pub route_preference: String,
    #[serde(default = "default_true")]
    pub auto_failover: bool,
    #[serde(default)]
    pub active_route: Option<String>,
    #[serde(default)]
    pub active_base_url: Option<String>,
    #[serde(default)]
    pub last_latency_ms: Option<u64>,
    #[serde(default)]
    pub auth: Option<BackendAuthSession>,
}

impl BackendProfile {
    pub fn route_url(&self, route: &str) -> Option<&str> {
        let raw = match route {
            "primary" => self.primary_base_url.as_str(),
            "secondary" => self.secondary_base_url.as_str(),
            "remote" => self.remote_base_url.as_str(),
            _ => "",
        };
        let trimmed = raw.trim();
        if trimmed.is_empty() {
            None
        } else {
            Some(trimmed)
        }
    }

    pub fn has_alternate_route(&self) -> bool {
        !self.secondary_base_url.trim().is_empty() || !self.remote_base_url.trim().is_empty()
    }

    pub fn ordered_auto_routes(&self) -> Vec<(&'static str, String)> {
        let mut out = Vec::new();
        for (name, url_str) in [
            ("primary", self.primary_base_url.trim()),
            ("secondary", self.secondary_base_url.trim()),
            ("remote", self.remote_base_url.trim()),
        ] {
            if !url_str.is_empty() && !out.iter().any(|(_, existing): &(&'static str, String)| existing.as_str() == url_str) {
                out.push((name, url_str.to_string()));
            }
        }
        out
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BackendProfilesSnapshot {
    #[serde(default)]
    pub success: bool,
    #[serde(default)]
    pub active_server_id: String,
    #[serde(default = "default_login_mode")]
    pub login_mode: String,
    #[serde(default)]
    pub preload_on_startup: bool,
    #[serde(default = "default_lang")]
    pub language: String,
    #[serde(default = "default_theme")]
    pub theme: String,
    #[serde(default)]
    pub device_id: String,
    #[serde(default)]
    pub device_name: String,
    #[serde(default)]
    pub servers: Vec<BackendProfile>,
}

impl Default for BackendProfilesSnapshot {
    fn default() -> Self {
        Self {
            success: false,
            active_server_id: String::new(),
            login_mode: default_login_mode(),
            preload_on_startup: false,
            language: default_lang(),
            theme: default_theme(),
            device_id: String::new(),
            device_name: "MyServer Desktop".to_string(),
            servers: Vec::new(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BackendRouteResolution {
    pub server_id: String,
    pub active_route: String,
    pub active_base_url: String,
    pub primary_ok: bool,
    pub primary_latency_ms: Option<u64>,
    pub secondary_ok: bool,
    pub secondary_latency_ms: Option<u64>,
    pub remote_ok: bool,
    pub remote_latency_ms: Option<u64>,
    pub lan_fail_streak: u32,
    pub anti_flap_held: bool,
}

#[derive(Debug, Clone)]
pub struct CachedBackendRoute {
    pub route_name: String,
    pub base_url: String,
    pub latency_ms: Option<u64>,
    pub lan_fail_streak: u32,
    pub checked_at: Instant,
    pub reported_at: Option<Instant>,
}

/// Returns `true` only for loopback, private RFC1918, link-local, CGNAT/P2P (100.64/10),
/// mDNS (`*.local`/`*.lan`), and IPv6 ULA/link-local hosts. Public WAN domains return `false`
/// so strict TLS certificate verification is enforced against MITM attacks.
pub fn is_private_or_local_url(base_url: &str) -> bool {
    let Ok(parsed) = Url::parse(base_url.trim()) else {
        return false;
    };
    let Some(host_raw) = parsed.host_str() else {
        return false;
    };
    let host = host_raw.trim_start_matches('[').trim_end_matches(']').to_ascii_lowercase();
    if host == "localhost" || host.ends_with(".local") || host.ends_with(".lan") {
        return true;
    }
    if let Ok(ip) = host.parse::<IpAddr>() {
        return match ip {
            IpAddr::V4(v4) => {
                let o = v4.octets();
                v4.is_loopback()
                    || v4.is_private()
                    || v4.is_link_local()
                    || (o[0] == 100 && (64..=127).contains(&o[1]))
            }
            IpAddr::V6(v6) => {
                let seg0 = v6.segments()[0];
                v6.is_loopback()
                    || (seg0 & 0xfe00) == 0xfc00
                    || (seg0 & 0xffc0) == 0xfe80
            }
        };
    }
    false
}

fn is_ip_or_local_host(host: &str) -> bool {
    let h = host.trim().trim_start_matches('[').trim_end_matches(']').to_ascii_lowercase();
    if h.is_empty() {
        return false;
    }
    h == "localhost" || h.ends_with(".local") || h.ends_with(".lan") || h.parse::<IpAddr>().is_ok()
}

fn has_explicit_port_in_candidate(candidate: &str) -> bool {
    let lower = candidate.to_ascii_lowercase();
    let rest = if lower.starts_with("https://") {
        &candidate[8..]
    } else if lower.starts_with("http://") {
        &candidate[7..]
    } else {
        candidate
    };
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    if authority.starts_with('[') {
        authority.contains("]:")
    } else {
        authority.contains(':')
    }
}

/// Strictly validates and normalizes a Backend URL.
/// - Empty input returns `Ok("")`.
/// - Explicit `http://` or `https://` preserves scheme and explicit port (omits default 80/443);
///   omitted port on `http://` IP/local hosts still defaults to `default_port` when provided.
/// - Bare IPv4 / IPv6 / `localhost` / `*.local` / `*.lan` defaults to `http://` (+ `default_port`).
/// - Bare domain defaults to `https://` (without `:8080`) unless `prefer_https == Some(false)`.
pub fn normalize_backend_url(
    raw_input: &str,
    default_port: Option<u16>,
    prefer_https: Option<bool>,
) -> Result<String, String> {
    let trimmed = raw_input.trim();
    if trimmed.is_empty() {
        return Ok(String::new());
    }
    if trimmed.chars().any(|c| {
        c.is_control()
            || c.is_whitespace()
            || matches!(c, '"' | '\'' | '`' | '<' | '>' | '\\')
    }) {
        return Err("URL Backend mengandung karakter tidak diizinkan.".to_string());
    }

    let lower = trimmed.to_ascii_lowercase();
    let has_scheme = trimmed.contains("://");
    let candidate = if has_scheme {
        if !lower.starts_with("http://") && !lower.starts_with("https://") {
            return Err("Hanya skema http:// atau https:// yang diizinkan.".to_string());
        }
        trimmed.to_string()
    } else {
        let host_part = trimmed
            .split(['/', '?', '#'])
            .next()
            .unwrap_or(trimmed);
        let (host_only, formatted_host_part) = if host_part.starts_with('[') {
            let inside = host_part
                .split(']')
                .next()
                .unwrap_or(host_part)
                .trim_start_matches('[');
            (inside.to_string(), trimmed.to_string())
        } else if host_part.matches(':').count() > 1 {
            (host_part.to_string(), format!("[{}]", trimmed))
        } else {
            let bare = host_part.split(':').next().unwrap_or(host_part);
            (bare.to_string(), trimmed.to_string())
        };
        let is_local = is_ip_or_local_host(&host_only);
        let use_https = prefer_https.unwrap_or(!is_local);
        let scheme = if use_https { "https" } else { "http" };
        format!("{}://{}", scheme, formatted_host_part)
    };

    let mut parsed = Url::parse(&candidate)
        .map_err(|e| format!("URL Backend tidak valid '{}': {}", trimmed, e))?;

    if parsed.scheme() != "http" && parsed.scheme() != "https" {
        return Err("Hanya skema http:// atau https:// yang diizinkan.".to_string());
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err("URL Backend tidak boleh mengandung kredensial userinfo.".to_string());
    }

    let host = parsed
        .host_str()
        .ok_or_else(|| "URL Backend harus memuat host atau IP yang valid.".to_string())?
        .to_string();
    let host_unbracketed = host.trim_start_matches('[').trim_end_matches(']');
    if host_unbracketed.is_empty()
        || host_unbracketed.starts_with('.')
        || host_unbracketed.ends_with('.')
        || host_unbracketed.contains("..")
    {
        return Err("Host URL Backend tidak valid.".to_string());
    }

    if !has_explicit_port_in_candidate(&candidate)
        && parsed.port().is_none()
        && parsed.scheme() == "http"
        && is_ip_or_local_host(&host)
    {
        if let Some(dp) = default_port {
            let _ = parsed.set_port(Some(dp));
        }
    }

    let use_https = parsed.scheme() == "https";
    let port = parsed.port();
    let mut base = format!("{}://{}", parsed.scheme(), host);
    if let Some(p) = port {
        let is_default = (use_https && p == 443) || (!use_https && p == 80);
        if !is_default {
            base.push_str(&format!(":{}", p));
        }
    }
    Ok(base)
}

static STRICT_PROBE_HTTP_CLIENT: OnceLock<Option<Client>> = OnceLock::new();
static LAN_PROBE_HTTP_CLIENT: OnceLock<Option<Client>> = OnceLock::new();

fn shared_probe_client(allow_invalid_certs: bool) -> Option<&'static Client> {
    if allow_invalid_certs {
        LAN_PROBE_HTTP_CLIENT
            .get_or_init(|| {
                Client::builder()
                    .danger_accept_invalid_certs(true)
                    .pool_max_idle_per_host(2)
                    .tcp_nodelay(true)
                    .build()
                    .ok()
            })
            .as_ref()
    } else {
        STRICT_PROBE_HTTP_CLIENT
            .get_or_init(|| {
                Client::builder()
                    .danger_accept_invalid_certs(false)
                    .pool_max_idle_per_host(2)
                    .tcp_nodelay(true)
                    .build()
                    .ok()
            })
            .as_ref()
    }
}

pub async fn probe_route_health(base_url: &str, timeout_ms: u64) -> (bool, Option<u64>) {
    let allow_self_signed = is_private_or_local_url(base_url);
    let Some(client) = shared_probe_client(allow_self_signed) else {
        return (false, None);
    };
    let clean = base_url.trim_end_matches('/');
    if clean.is_empty() {
        return (false, None);
    }
    let started = Instant::now();
    match client
        .get(format!("{}/api/v1/health", clean))
        .timeout(Duration::from_millis(timeout_ms))
        .send()
        .await
    {
        Ok(resp) if resp.status().is_success() => {
            (true, Some(started.elapsed().as_millis() as u64))
        }
        _ => (false, None),
    }
}

/// Pure decision helper for route selection, kept decoupled from HTTP I/O for unit testing.
pub fn resolve_backend_route_from_probe_results(
    profile: &BackendProfile,
    prev_route: Option<&str>,
    prev_fail_streak: u32,
    force_leave_lan: bool,
    primary_probe: (bool, Option<u64>),
    secondary_probe: (bool, Option<u64>),
    remote_probe: (bool, Option<u64>),
) -> BackendRouteResolution {
    let pref = normalize_route_preference(Some(&profile.route_preference));
    let p_url = profile.primary_base_url.trim();
    let s_url = profile.secondary_base_url.trim();
    let r_url = profile.remote_base_url.trim();

    if pref == "primary" {
        let streak = if primary_probe.0 { 0 } else { prev_fail_streak.saturating_add(1) };
        return BackendRouteResolution {
            server_id: profile.id.clone(),
            active_route: "primary".to_string(),
            active_base_url: p_url.to_string(),
            primary_ok: primary_probe.0,
            primary_latency_ms: primary_probe.1,
            secondary_ok: false,
            secondary_latency_ms: None,
            remote_ok: false,
            remote_latency_ms: None,
            lan_fail_streak: streak,
            anti_flap_held: false,
        };
    }
    if pref == "secondary" {
        return BackendRouteResolution {
            server_id: profile.id.clone(),
            active_route: "secondary".to_string(),
            active_base_url: s_url.to_string(),
            primary_ok: false,
            primary_latency_ms: None,
            secondary_ok: secondary_probe.0,
            secondary_latency_ms: secondary_probe.1,
            remote_ok: false,
            remote_latency_ms: None,
            lan_fail_streak: 0,
            anti_flap_held: false,
        };
    }
    if pref == "remote" {
        return BackendRouteResolution {
            server_id: profile.id.clone(),
            active_route: "remote".to_string(),
            active_base_url: r_url.to_string(),
            primary_ok: false,
            primary_latency_ms: None,
            secondary_ok: false,
            secondary_latency_ms: None,
            remote_ok: remote_probe.0,
            remote_latency_ms: remote_probe.1,
            lan_fail_streak: 0,
            anti_flap_held: false,
        };
    }

    if !profile.auto_failover {
        let (route, url, p_ok, p_lat, s_ok, s_lat, r_ok, r_lat) = if !p_url.is_empty() {
            ("primary", p_url, primary_probe.0, primary_probe.1, false, None, false, None)
        } else if !s_url.is_empty() {
            ("secondary", s_url, false, None, secondary_probe.0, secondary_probe.1, false, None)
        } else {
            ("remote", r_url, false, None, false, None, remote_probe.0, remote_probe.1)
        };
        return BackendRouteResolution {
            server_id: profile.id.clone(),
            active_route: route.to_string(),
            active_base_url: url.to_string(),
            primary_ok: p_ok,
            primary_latency_ms: p_lat,
            secondary_ok: s_ok,
            secondary_latency_ms: s_lat,
            remote_ok: r_ok,
            remote_latency_ms: r_lat,
            lan_fail_streak: 0,
            anti_flap_held: false,
        };
    }

    // Auto mode: LAN -> WAN -> P2P with 2-strike anti-flap before leaving LAN.
    let mut next_streak = prev_fail_streak;
    if !p_url.is_empty() {
        if primary_probe.0 {
            return BackendRouteResolution {
                server_id: profile.id.clone(),
                active_route: "primary".to_string(),
                active_base_url: p_url.to_string(),
                primary_ok: true,
                primary_latency_ms: primary_probe.1,
                secondary_ok: false,
                secondary_latency_ms: None,
                remote_ok: false,
                remote_latency_ms: None,
                lan_fail_streak: 0,
                anti_flap_held: false,
            };
        }
        next_streak = prev_fail_streak.saturating_add(1);
        if profile.has_alternate_route()
            && prev_route == Some("primary")
            && !force_leave_lan
            && next_streak < LAN_FAIL_THRESHOLD
        {
            return BackendRouteResolution {
                server_id: profile.id.clone(),
                active_route: "primary".to_string(),
                active_base_url: p_url.to_string(),
                primary_ok: false,
                primary_latency_ms: primary_probe.1,
                secondary_ok: false,
                secondary_latency_ms: None,
                remote_ok: false,
                remote_latency_ms: None,
                lan_fail_streak: next_streak,
                anti_flap_held: true,
            };
        }
    }

    if !s_url.is_empty() && secondary_probe.0 {
        return BackendRouteResolution {
            server_id: profile.id.clone(),
            active_route: "secondary".to_string(),
            active_base_url: s_url.to_string(),
            primary_ok: false,
            primary_latency_ms: primary_probe.1,
            secondary_ok: true,
            secondary_latency_ms: secondary_probe.1,
            remote_ok: false,
            remote_latency_ms: None,
            lan_fail_streak: next_streak,
            anti_flap_held: false,
        };
    }

    if !r_url.is_empty() && remote_probe.0 {
        return BackendRouteResolution {
            server_id: profile.id.clone(),
            active_route: "remote".to_string(),
            active_base_url: r_url.to_string(),
            primary_ok: false,
            primary_latency_ms: primary_probe.1,
            secondary_ok: false,
            secondary_latency_ms: None,
            remote_ok: true,
            remote_latency_ms: remote_probe.1,
            lan_fail_streak: next_streak,
            anti_flap_held: false,
        };
    }

    // All probes unreachable: retain previous valid route if available, else first non-empty.
    if let Some(prev_r) = prev_route {
        if let Some(prev_u) = profile.route_url(prev_r) {
            return BackendRouteResolution {
                server_id: profile.id.clone(),
                active_route: prev_r.to_string(),
                active_base_url: prev_u.to_string(),
                primary_ok: false,
                primary_latency_ms: None,
                secondary_ok: false,
                secondary_latency_ms: None,
                remote_ok: false,
                remote_latency_ms: None,
                lan_fail_streak: next_streak,
                anti_flap_held: false,
            };
        }
    }

    if let Some((first_r, first_u)) = profile.ordered_auto_routes().into_iter().next() {
        return BackendRouteResolution {
            server_id: profile.id.clone(),
            active_route: first_r.to_string(),
            active_base_url: first_u,
            primary_ok: false,
            primary_latency_ms: None,
            secondary_ok: false,
            secondary_latency_ms: None,
            remote_ok: false,
            remote_latency_ms: None,
            lan_fail_streak: next_streak,
            anti_flap_held: false,
        };
    }

    BackendRouteResolution {
        server_id: profile.id.clone(),
        active_route: "primary".to_string(),
        active_base_url: String::new(),
        primary_ok: false,
        primary_latency_ms: None,
        secondary_ok: false,
        secondary_latency_ms: None,
        remote_ok: false,
        remote_latency_ms: None,
        lan_fail_streak: next_streak,
        anti_flap_held: false,
    }
}

/// Probes Backend routes according to locked priority: LAN (1800ms) -> WAN (4000ms) -> P2P (2500ms).
pub async fn resolve_backend_route(
    profile: &BackendProfile,
    prev_route: Option<&str>,
    prev_fail_streak: u32,
    force_leave_lan: bool,
) -> BackendRouteResolution {
    let pref = normalize_route_preference(Some(&profile.route_preference));
    let p_url = profile.primary_base_url.trim();
    let s_url = profile.secondary_base_url.trim();
    let r_url = profile.remote_base_url.trim();

    if pref == "primary" {
        let p = if p_url.is_empty() { (false, None) } else { probe_route_health(p_url, PROBE_LAN_TIMEOUT_MS).await };
        return resolve_backend_route_from_probe_results(profile, prev_route, prev_fail_streak, force_leave_lan, p, (false, None), (false, None));
    }
    if pref == "secondary" {
        let s = if s_url.is_empty() { (false, None) } else { probe_route_health(s_url, PROBE_WAN_TIMEOUT_MS).await };
        return resolve_backend_route_from_probe_results(profile, prev_route, prev_fail_streak, force_leave_lan, (false, None), s, (false, None));
    }
    if pref == "remote" {
        let r = if r_url.is_empty() { (false, None) } else { probe_route_health(r_url, PROBE_REMOTE_TIMEOUT_MS).await };
        return resolve_backend_route_from_probe_results(profile, prev_route, prev_fail_streak, force_leave_lan, (false, None), (false, None), r);
    }

    if !profile.auto_failover {
        let (p, s, r) = if !p_url.is_empty() {
            (probe_route_health(p_url, PROBE_LAN_TIMEOUT_MS).await, (false, None), (false, None))
        } else if !s_url.is_empty() {
            ((false, None), probe_route_health(s_url, PROBE_WAN_TIMEOUT_MS).await, (false, None))
        } else if !r_url.is_empty() {
            ((false, None), (false, None), probe_route_health(r_url, PROBE_REMOTE_TIMEOUT_MS).await)
        } else {
            ((false, None), (false, None), (false, None))
        };
        return resolve_backend_route_from_probe_results(profile, prev_route, prev_fail_streak, force_leave_lan, p, s, r);
    }

    let p = if p_url.is_empty() { (false, None) } else { probe_route_health(p_url, PROBE_LAN_TIMEOUT_MS).await };
    if p.0 {
        return resolve_backend_route_from_probe_results(profile, prev_route, prev_fail_streak, force_leave_lan, p, (false, None), (false, None));
    }
    let next_streak = if p_url.is_empty() { prev_fail_streak } else { prev_fail_streak.saturating_add(1) };
    if !p_url.is_empty()
        && profile.has_alternate_route()
        && prev_route == Some("primary")
        && !force_leave_lan
        && next_streak < LAN_FAIL_THRESHOLD
    {
        return resolve_backend_route_from_probe_results(profile, prev_route, prev_fail_streak, force_leave_lan, p, (false, None), (false, None));
    }

    let s = if s_url.is_empty() { (false, None) } else { probe_route_health(s_url, PROBE_WAN_TIMEOUT_MS).await };
    if s.0 {
        return resolve_backend_route_from_probe_results(profile, prev_route, prev_fail_streak, force_leave_lan, p, s, (false, None));
    }
    let r = if r_url.is_empty() { (false, None) } else { probe_route_health(r_url, PROBE_REMOTE_TIMEOUT_MS).await };
    resolve_backend_route_from_probe_results(profile, prev_route, prev_fail_streak, force_leave_lan, p, s, r)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_profile() -> BackendProfile {
        BackendProfile {
            id: "srv_home".to_string(),
            name: "Home NAS".to_string(),
            backend_lan_url: String::new(),
            backend_wan_url: "https://nas.example.com".to_string(),
            derived_lan_url: "http://192.0.2.40:8080".to_string(),
            primary_base_url: "http://192.0.2.40:8080".to_string(),
            secondary_base_url: "https://nas.example.com".to_string(),
            remote_base_url: "http://10.126.126.5:8080".to_string(),
            route_preference: "auto".to_string(),
            auto_failover: true,
            active_route: Some("primary".to_string()),
            active_base_url: Some("http://192.0.2.40:8080".to_string()),
            last_latency_ms: None,
            auth: None,
        }
    }

    #[test]
    fn normalizes_lan_wan_and_rejects_bad_urls() {
        assert_eq!(normalize_backend_url("", Some(8080), None).unwrap(), "");
        assert_eq!(
            normalize_backend_url("192.0.2.40", Some(8080), Some(false)).unwrap(),
            "http://192.0.2.40:8080"
        );
        assert_eq!(
            normalize_backend_url("http://192.0.2.40", Some(8080), Some(false)).unwrap(),
            "http://192.0.2.40:8080"
        );
        assert_eq!(
            normalize_backend_url("http://192.0.2.40:80", Some(8080), Some(false)).unwrap(),
            "http://192.0.2.40"
        );
        assert_eq!(
            normalize_backend_url("https://192.0.2.40", Some(8080), Some(false)).unwrap(),
            "https://192.0.2.40"
        );
        assert_eq!(
            normalize_backend_url("nas.example.com", None, Some(true)).unwrap(),
            "https://nas.example.com"
        );
        assert_eq!(
            normalize_backend_url("https://nas.example.com:443/api", None, None).unwrap(),
            "https://nas.example.com"
        );
        assert_eq!(
            normalize_backend_url("https://nas.example.com:8443/", None, None).unwrap(),
            "https://nas.example.com:8443"
        );
        assert_eq!(
            normalize_backend_url("::1", Some(8080), Some(false)).unwrap(),
            "http://[::1]:8080"
        );
        for bad in [
            "javascript:alert(1)",
            "file:///etc/passwd",
            "https://user:pass@nas.example.com",
            "https://nas.example.com/a b",
            "https://.nas.example.com",
            "https://nas..example.com",
        ] {
            assert!(normalize_backend_url(bad, Some(8080), None).is_err(), "expected Err for {}", bad);
        }
    }

    #[test]
    fn auto_route_enforces_two_strike_anti_flap_and_lan_relock() {
        let p = sample_profile();

        // Healthy LAN locks to primary.
        let r1 = resolve_backend_route_from_probe_results(&p, None, 0, false, (true, Some(7)), (true, Some(40)), (true, Some(20)));
        assert_eq!(r1.active_route, "primary");
        assert_eq!(r1.lan_fail_streak, 0);

        // First LAN miss holds primary (anti-flap).
        let r2 = resolve_backend_route_from_probe_results(&p, Some("primary"), r1.lan_fail_streak, false, (false, None), (true, Some(42)), (true, Some(25)));
        assert_eq!(r2.active_route, "primary");
        assert!(r2.anti_flap_held);
        assert_eq!(r2.lan_fail_streak, 1);

        // Second consecutive LAN miss switches to WAN HTTPS.
        let r3 = resolve_backend_route_from_probe_results(&p, Some("primary"), r2.lan_fail_streak, false, (false, None), (true, Some(45)), (true, Some(25)));
        assert_eq!(r3.active_route, "secondary");
        assert_eq!(r3.active_base_url, "https://nas.example.com");

        // WAN down falls back to P2P.
        let r4 = resolve_backend_route_from_probe_results(&p, Some("secondary"), r3.lan_fail_streak, false, (false, None), (false, None), (true, Some(30)));
        assert_eq!(r4.active_route, "remote");
        assert_eq!(r4.active_base_url, "http://10.126.126.5:8080");

        // LAN returns -> immediately re-locks to primary.
        let r5 = resolve_backend_route_from_probe_results(&p, Some("remote"), r4.lan_fail_streak, false, (true, Some(5)), (true, Some(50)), (true, Some(30)));
        assert_eq!(r5.active_route, "primary");
        assert_eq!(r5.lan_fail_streak, 0);
    }

    #[test]
    fn private_vs_public_tls_classification() {
        assert!(!is_private_or_local_url("https://nas.example.com"));
        assert!(!is_private_or_local_url("https://198.51.100.7:8443"));
        assert!(is_private_or_local_url("http://zimaos.local:8080"));
        assert!(is_private_or_local_url("https://192.168.55.40:8443"));
        assert!(is_private_or_local_url("http://10.126.126.5:8080"));
        assert!(is_private_or_local_url("https://100.64.0.9:8080"));
        assert!(is_private_or_local_url("http://[::1]:8080"));
    }
}
