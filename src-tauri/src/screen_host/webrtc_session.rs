//! WebRTC (`str0m`) host session loop, multi-NIC ICE/STUN discovery, signaling WS client,
//! Ed25519 host identity, and NDJSON control channel between `myserver-screen.exe` and
//! `screen_supervisor.rs`.
//!
//! Network tiers supported (strictly no third-party mesh daemons outside ZeroTier):
//! - `RouteTier::Lan`: direct private LAN UDP
//! - `RouteTier::P2p`: ZeroTier / STUN server-reflexive WAN P2P
//! - `RouteTier::Relay`: optional TURN relay fallback

use super::audio_wasapi::{AudioConfig, WasapiLoopbackCapture};
use super::capture_dxgi::{
    enumerate_monitors, enumerate_stream_sources, pick_monitor, CaptureConfig,
    CaptureEvent, CapturedFrame, DesktopCapturer, SharedD3D11Device, VirtualDesktopBounds,
};
use super::encode_mft::{
    extract_sps_profile_idc, has_slice_nal, BitrateController, EncodedAccessUnit, EncoderConfig,
    HardwareVendor, MftH264Encoder,
};
use super::input_win32::{InputInjectorConfig, Win32InputInjector};
use base64::engine::general_purpose::STANDARD as BASE64_STD;
use base64::Engine;
use ed25519_dalek::SigningKey;
use futures_util::{SinkExt, StreamExt};
use myserver_stream_proto::input::InputPacket;
use myserver_stream_proto::security::{PermissionMode, SelfMirrorGuard};
use myserver_stream_proto::signaling::{
    IceServerEntry, MonitorInfo, PlatformKind, SignalingMessage, TargetKind,
};
use myserver_stream_proto::telemetry::{RouteTier, StreamStatsSnapshot};
use rand::RngCore;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet, VecDeque};
use std::net::{IpAddr, Ipv4Addr, SocketAddr, UdpSocket};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use str0m::change::SdpOffer;
use str0m::channel::ChannelId;
use str0m::media::{Frequency, MediaKind, MediaTime, Mid, Pt};
use str0m::net::{Protocol, Receive};
use str0m::{Candidate, Event, IceConnectionState, Input, Output, Rtc};
use tokio::net::UdpSocket as TokioUdpSocket;
use tokio::sync::mpsc;
use tokio_tungstenite::tungstenite::Message as WsMessage;
use tokio_tungstenite::{connect_async, connect_async_tls_with_config, Connector};
use url::Url;

pub const MAX_RTP_PAYLOAD_MTU: usize = 1200;
pub const STATS_INTERVAL_MS: u64 = 1000;
pub const PROTOCOL_VERSION: u8 = 1;
const STUN_MAGIC_COOKIE: u32 = 0x2112_A442;
const STUN_BINDING_REQUEST: u16 = 0x0001;
const STUN_BINDING_RESPONSE: u16 = 0x0101;
const STUN_ATTR_XOR_MAPPED_ADDRESS: u16 = 0x0020;

#[derive(Debug, Clone)]
pub struct WebRtcSessionConfig {
    pub signaling_url: String,
    pub http_base_url: String,
    pub bearer_token: String,
    pub device_id: String,
    pub device_name: String,
    pub monitor_id: Option<String>,
    pub target_fps: u32,
    pub max_bitrate_kbps: u32,
    pub audio_enabled: bool,
    pub mute_local_audio: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HostIdentity {
    pub private_key_b64: String,
    pub public_key_b64: String,
}

impl HostIdentity {
    fn key_path() -> Option<PathBuf> {
        if let Ok(local_appdata) = std::env::var("LOCALAPPDATA") {
            let trimmed = local_appdata.trim();
            if !trimmed.is_empty() {
                return Some(
                    PathBuf::from(trimmed)
                        .join("MyServer")
                        .join("screen_host_key.json"),
                );
            }
        }
        std::env::var("HOME").ok().map(|home| {
            PathBuf::from(home)
                .join(".local")
                .join("share")
                .join("MyServer")
                .join("screen_host_key.json")
        })
    }

    pub fn load_or_create() -> Self {
        if let Some(path) = Self::key_path() {
            if let Ok(raw) = std::fs::read_to_string(&path) {
                if let Ok(parsed) = serde_json::from_str::<HostIdentity>(&raw) {
                    if !parsed.public_key_b64.trim().is_empty()
                        && !parsed.private_key_b64.trim().is_empty()
                    {
                        return parsed;
                    }
                }
            }
            let created = Self::generate_new();
            if let Some(parent) = path.parent() {
                let _ = std::fs::create_dir_all(parent);
            }
            if let Ok(json) = serde_json::to_string_pretty(&created) {
                let _ = std::fs::write(&path, json);
            }
            return created;
        }
        Self::generate_new()
    }

    pub fn generate_new() -> Self {
        let mut seed = [0u8; 32];
        rand::rngs::OsRng.fill_bytes(&mut seed);
        let signing = SigningKey::from_bytes(&seed);
        let verifying = signing.verifying_key();
        Self {
            private_key_b64: BASE64_STD.encode(seed),
            public_key_b64: BASE64_STD.encode(verifying.as_bytes()),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "cmd", rename_all = "snake_case")]
pub enum SidecarCommand {
    HostDecision {
        session_id: String,
        accepted: bool,
        #[serde(default)]
        granted_mode: Option<PermissionMode>,
        #[serde(default)]
        reason: Option<String>,
    },
    KickSession {
        session_id: String,
        #[serde(default)]
        reason: Option<String>,
    },
    SelectMonitor {
        monitor_id: String,
    },
    PrivacyPause {
        paused: bool,
    },
    UpdateAudioMute {
        muted: bool,
    },
    RequestIdr,
    Shutdown,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum SidecarEvent {
    Ready {
        pid: u32,
        device_id: String,
        host_pubkey_b64: String,
    },
    SignalingState {
        connected: bool,
        detail: String,
    },
    Monitors {
        monitors: Vec<MonitorInfo>,
        active_monitor_id: String,
    },
    HostConfirmRequest {
        session_id: String,
        client_device_id: String,
        client_name: String,
        mode: PermissionMode,
    },
    SessionState {
        session_id: Option<String>,
        state: String,
        peer_name: Option<String>,
        mode: Option<PermissionMode>,
        reason: Option<String>,
    },
    Stats {
        session_id: String,
        snapshot: StreamStatsSnapshot,
    },
    SecureDesktopWarning {
        active: bool,
        reason: String,
    },
    UipiWarning {
        active: bool,
        message: String,
    },
    Error {
        message: String,
    },
}

pub fn emit_sidecar_event(ev: &SidecarEvent) {
    if let Ok(line) = serde_json::to_string(ev) {
        println!("{line}");
        use std::io::Write;
        let _ = std::io::stdout().flush();
    }
}

fn emit_diag_line(message: &str) {
    println!("[ss-diag] {message}");
    use std::io::Write;
    let _ = std::io::stdout().flush();
}

pub fn now_unix_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

/// Caps outgoing RTP video payload slice size so packet + IP/UDP/SRTP headers stay within path MTU.
pub fn enforce_mtu_budget(payload_len: usize) -> usize {
    payload_len.min(MAX_RTP_PAYLOAD_MTU)
}

/// Classifies the active ICE route tier between local and remote peer endpoints.
pub fn classify_route_tier(local: IpAddr, remote: IpAddr, is_relayed: bool) -> RouteTier {
    if is_relayed {
        return RouteTier::Relay;
    }
    match (local, remote) {
        (IpAddr::V4(l), IpAddr::V4(r)) => {
            if is_cgnat_or_zerotier(l) || is_cgnat_or_zerotier(r) {
                return RouteTier::P2p;
            }
            if is_rfc1918(l) && is_rfc1918(r) {
                let lo = l.octets();
                let ro = r.octets();
                if lo[0] == ro[0] && lo[1] == ro[1] && lo[2] == ro[2] {
                    return RouteTier::Lan;
                }
                return RouteTier::P2p;
            }
            RouteTier::P2p
        }
        (IpAddr::V6(l), IpAddr::V6(r)) => {
            if l.is_unique_local() && r.is_unique_local() {
                RouteTier::Lan
            } else {
                RouteTier::P2p
            }
        }
        _ => RouteTier::P2p,
    }
}

fn is_rfc1918(ip: Ipv4Addr) -> bool {
    let o = ip.octets();
    o[0] == 10
        || (o[0] == 172 && (16..=31).contains(&o[1]))
        || (o[0] == 192 && o[1] == 168)
}

fn is_cgnat_or_zerotier(ip: Ipv4Addr) -> bool {
    let o = ip.octets();
    o[0] == 100 && (64..=127).contains(&o[1])
}

/// Builds a minimal RFC 5389 STUN Binding Request packet.
pub fn build_stun_binding_request(tx_id: [u8; 12]) -> [u8; 20] {
    let mut pkt = [0u8; 20];
    pkt[0..2].copy_from_slice(&STUN_BINDING_REQUEST.to_be_bytes());
    pkt[2..4].copy_from_slice(&0u16.to_be_bytes());
    pkt[4..8].copy_from_slice(&STUN_MAGIC_COOKIE.to_be_bytes());
    pkt[8..20].copy_from_slice(&tx_id);
    pkt
}

/// Parses an RFC 5389 STUN Binding Response `XOR-MAPPED-ADDRESS` attribute.
pub fn parse_stun_xor_mapped_addr(packet: &[u8], expected_tx_id: &[u8; 12]) -> Option<SocketAddr> {
    if packet.len() < 20 {
        return None;
    }
    let msg_type = u16::from_be_bytes([packet[0], packet[1]]);
    let msg_len = u16::from_be_bytes([packet[2], packet[3]]) as usize;
    let cookie = u32::from_be_bytes([packet[4], packet[5], packet[6], packet[7]]);
    if msg_type != STUN_BINDING_RESPONSE || cookie != STUN_MAGIC_COOKIE {
        return None;
    }
    if &packet[8..20] != expected_tx_id {
        return None;
    }
    let end = (20 + msg_len).min(packet.len());
    let mut pos = 20usize;
    while pos + 4 <= end {
        let attr_type = u16::from_be_bytes([packet[pos], packet[pos + 1]]);
        let attr_len = u16::from_be_bytes([packet[pos + 2], packet[pos + 3]]) as usize;
        pos += 4;
        if pos + attr_len > end {
            break;
        }
        if attr_type == STUN_ATTR_XOR_MAPPED_ADDRESS && attr_len >= 8 {
            let family = packet[pos + 1];
            let xport = u16::from_be_bytes([packet[pos + 2], packet[pos + 3]]);
            let port = xport ^ ((STUN_MAGIC_COOKIE >> 16) as u16);
            if family == 0x01 {
                let xip = u32::from_be_bytes([
                    packet[pos + 4],
                    packet[pos + 5],
                    packet[pos + 6],
                    packet[pos + 7],
                ]);
                let ip = Ipv4Addr::from(xip ^ STUN_MAGIC_COOKIE);
                return Some(SocketAddr::new(IpAddr::V4(ip), port));
            }
        }
        // Attributes are padded to 4-byte boundaries.
        pos += (attr_len + 3) & !3;
    }
    None
}

/// Discovers usable local IPv4 addresses across LAN and ZeroTier adapters.
#[cfg(target_os = "windows")]
pub fn discover_local_ipv4_addrs() -> Vec<Ipv4Addr> {
    use windows::Win32::Foundation::ERROR_BUFFER_OVERFLOW;
    use windows::Win32::NetworkManagement::IpHelper::{
        GetAdaptersAddresses, GAA_FLAG_SKIP_ANYCAST, GAA_FLAG_SKIP_DNS_SERVER,
        GAA_FLAG_SKIP_MULTICAST, IP_ADAPTER_ADDRESSES_LH,
    };
    use windows::Win32::Networking::WinSock::{AF_INET, SOCKADDR_IN};

    const IF_OPER_STATUS_UP: i32 = 1;

    let mut out = Vec::new();
    let mut size: u32 = 15 * 1024;
    let flags = GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST | GAA_FLAG_SKIP_DNS_SERVER;

    for _ in 0..3 {
        let mut buf = vec![0u8; size as usize];
        let ptr = buf.as_mut_ptr() as *mut IP_ADAPTER_ADDRESSES_LH;
        let rc = unsafe { GetAdaptersAddresses(AF_INET.0 as u32, flags, None, Some(ptr), &mut size) };
        if rc == ERROR_BUFFER_OVERFLOW.0 {
            continue;
        }
        if rc != 0 {
            break;
        }
        let mut cur = ptr;
        while !cur.is_null() {
            let adapter = unsafe { &*cur };
            if adapter.OperStatus.0 == IF_OPER_STATUS_UP {
                let mut ua = adapter.FirstUnicastAddress;
                while !ua.is_null() {
                    let addr_ref = unsafe { &*ua };
                    let sa = addr_ref.Address.lpSockaddr;
                    if !sa.is_null() && unsafe { (*sa).sa_family } == AF_INET {
                        let sin = unsafe { &*(sa as *const SOCKADDR_IN) };
                        let bytes = unsafe { sin.sin_addr.S_un.S_addr }.to_ne_bytes();
                        let ip = Ipv4Addr::from(bytes);
                        if !ip.is_loopback() && !ip.is_link_local() && !ip.is_unspecified() && !out.contains(&ip) {
                            out.push(ip);
                        }
                    }
                    ua = addr_ref.Next;
                }
            }
            cur = adapter.Next;
        }
        break;
    }

    if out.is_empty() {
        if let Some(ip) = probe_primary_udp_ipv4() {
            out.push(ip);
        }
    }
    out
}

#[cfg(not(target_os = "windows"))]
pub fn discover_local_ipv4_addrs() -> Vec<Ipv4Addr> {
    let mut out = Vec::new();
    if let Some(ip) = probe_primary_udp_ipv4() {
        out.push(ip);
    }
    out
}

fn probe_primary_udp_ipv4() -> Option<Ipv4Addr> {
    let sock = UdpSocket::bind("0.0.0.0:0").ok()?;
    let _ = sock.connect("8.8.8.8:53");
    match sock.local_addr().ok()?.ip() {
        IpAddr::V4(v4) if !v4.is_loopback() && !v4.is_unspecified() => Some(v4),
        _ => None,
    }
}

async fn fetch_ice_servers(http_base_url: &str, token: &str) -> Vec<IceServerEntry> {
    let url = format!(
        "{}/api/v1/screen-stream/ice-config",
        http_base_url.trim_end_matches('/')
    );
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(5))
        .danger_accept_invalid_certs(true)
        .build();
    let Ok(client) = client else {
        return Vec::new();
    };
    let Ok(resp) = client.get(&url).bearer_auth(token).send().await else {
        return Vec::new();
    };
    if !resp.status().is_success() {
        return Vec::new();
    }
    #[derive(Deserialize)]
    struct IceResp {
        #[serde(default)]
        ice_servers: Vec<IceServerEntry>,
    }
    resp.json::<IceResp>()
        .await
        .map(|r| r.ice_servers)
        .unwrap_or_default()
}

fn is_private_or_local_ws_url(raw_url: &str) -> bool {
    let Ok(parsed) = Url::parse(raw_url) else {
        return false;
    };
    let Some(host) = parsed.host_str() else {
        return false;
    };
    let lower = host.trim().trim_matches(|c| c == '[' || c == ']').to_ascii_lowercase();
    if lower == "localhost" || lower.ends_with(".local") || lower.ends_with(".lan") {
        return true;
    }
    if let Ok(ip) = lower.parse::<Ipv4Addr>() {
        return ip.is_loopback() || ip.is_link_local() || is_rfc1918(ip) || is_cgnat_or_zerotier(ip);
    }
    if let Ok(ip6) = lower.parse::<std::net::Ipv6Addr>() {
        return ip6.is_loopback() || ip6.is_unique_local();
    }
    false
}

#[derive(Debug)]
struct LanInsecureCertVerifier;

impl rustls::client::danger::ServerCertVerifier for LanInsecureCertVerifier {
    fn verify_server_cert(
        &self,
        _end_entity: &rustls::pki_types::CertificateDer<'_>,
        _intermediates: &[rustls::pki_types::CertificateDer<'_>],
        _server_name: &rustls::pki_types::ServerName<'_>,
        _ocsp_response: &[u8],
        _now: rustls::pki_types::UnixTime,
    ) -> Result<rustls::client::danger::ServerCertVerified, rustls::Error> {
        Ok(rustls::client::danger::ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &rustls::pki_types::CertificateDer<'_>,
        dss: &rustls::DigitallySignedStruct,
    ) -> Result<rustls::client::danger::HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls12_signature(
            message,
            cert,
            dss,
            &rustls::crypto::ring::default_provider().signature_verification_algorithms,
        )
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &rustls::pki_types::CertificateDer<'_>,
        dss: &rustls::DigitallySignedStruct,
    ) -> Result<rustls::client::danger::HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls13_signature(
            message,
            cert,
            dss,
            &rustls::crypto::ring::default_provider().signature_verification_algorithms,
        )
    }

    fn supported_verify_schemes(&self) -> Vec<rustls::SignatureScheme> {
        rustls::crypto::ring::default_provider()
            .signature_verification_algorithms
            .supported_schemes()
    }
}

async fn connect_ws_tls_flexible(
    ws_url: &str,
) -> Result<
    tokio_tungstenite::WebSocketStream<
        tokio_tungstenite::MaybeTlsStream<tokio::net::TcpStream>,
    >,
    String,
> {
    let _ = rustls::crypto::ring::default_provider().install_default();
    if ws_url.starts_with("wss://") && is_private_or_local_ws_url(ws_url) {
        let cfg = rustls::ClientConfig::builder()
            .dangerous()
            .with_custom_certificate_verifier(Arc::new(LanInsecureCertVerifier))
            .with_no_client_auth();
        let connector = Connector::Rustls(Arc::new(cfg));
        let (ws_stream, _) = connect_async_tls_with_config(ws_url, None, false, Some(connector))
            .await
            .map_err(|e| format!("Signaling LAN WSS connect failed: {e}"))?;
        Ok(ws_stream)
    } else {
        let (ws_stream, _) = connect_async(ws_url)
            .await
            .map_err(|e| format!("Signaling WebSocket connect failed: {e}"))?;
        Ok(ws_stream)
    }
}

/// Picks the registered local candidate address matching `remote_ip` so `str0m`
/// never receives `0.0.0.0:port` as `Receive::destination`.
pub fn pick_matching_local_addr(candidates: &[SocketAddr], remote_ip: IpAddr) -> SocketAddr {
    if let IpAddr::V4(rem_v4) = remote_ip {
        let ro = rem_v4.octets();
        if let Some(found) = candidates.iter().find(|c| match c.ip() {
            IpAddr::V4(lv4) => {
                let lo = lv4.octets();
                lo[0] == ro[0] && lo[1] == ro[1] && lo[2] == ro[2]
            }
            _ => false,
        }) {
            return *found;
        }
        if let Some(found) = candidates.iter().find(|c| match c.ip() {
            IpAddr::V4(lv4) => {
                let lo = lv4.octets();
                lo[0] == ro[0] && lo[1] == ro[1]
            }
            _ => false,
        }) {
            return *found;
        }
    }
    candidates
        .iter()
        .copied()
        .find(|c| !c.ip().is_loopback() && !c.ip().is_unspecified())
        .or_else(|| candidates.first().copied())
        .unwrap_or_else(|| SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), 0))
}

async fn discover_stun_reflexive_addr(
    udp: &TokioUdpSocket,
    ice_servers: &[IceServerEntry],
) -> Option<SocketAddr> {
    for entry in ice_servers {
        for raw_url in &entry.urls {
            let trimmed = raw_url.trim();
            let Some(host_port) = trimmed.strip_prefix("stun:") else {
                continue;
            };
            let target_str = if host_port.contains(':') {
                host_port.to_string()
            } else {
                format!("{host_port}:3478")
            };
            let Ok(Ok(mut addrs)) =
                tokio::time::timeout(Duration::from_millis(1200), tokio::net::lookup_host(&target_str))
                    .await
            else {
                continue;
            };
            let Some(stun_addr) = addrs.find(|a| a.is_ipv4()) else {
                continue;
            };
            let mut tx_id = [0u8; 12];
            rand::rngs::OsRng.fill_bytes(&mut tx_id);
            let req = build_stun_binding_request(tx_id);
            if udp.send_to(&req, stun_addr).await.is_err() {
                continue;
            }
            let mut buf = [0u8; 256];
            if let Ok(Ok((n, _src))) =
                tokio::time::timeout(Duration::from_millis(800), udp.recv_from(&mut buf)).await
            {
                if let Some(mapped) = parse_stun_xor_mapped_addr(&buf[..n], &tx_id) {
                    return Some(mapped);
                }
            }
        }
    }
    None
}

fn build_signaling_ws_url(cfg: &WebRtcSessionConfig) -> Result<String, String> {
    let mut url = Url::parse(&cfg.signaling_url)
        .map_err(|e| format!("Invalid signaling URL '{}': {e}", cfg.signaling_url))?;
    {
        let mut q = url.query_pairs_mut();
        q.append_pair("token", &cfg.bearer_token);
        q.append_pair("device_id", &cfg.device_id);
        q.append_pair("device_name", &cfg.device_name);
        q.append_pair("platform", "windows");
        q.append_pair("role", "host");
        q.append_pair("target_kind", "pc_host");
    }
    Ok(url.to_string())
}

fn pick_h264_pt_for_writer(rtc: &mut Rtc, mid: Mid, preferred_profile_idc: Option<u8>) -> Option<Pt> {
    let writer = rtc.writer(mid)?;
    let mut best_pm1_exact: Option<Pt> = None;
    let mut best_pm1_cb: Option<Pt> = None;
    let mut best_pm1_any: Option<Pt> = None;
    let mut best_any: Option<Pt> = None;
    for p in writer.payload_params() {
        let spec = p.spec();
        if spec.codec != str0m::format::Codec::H264 {
            continue;
        }
        if best_any.is_none() {
            best_any = Some(p.pt());
        }
        if spec.format.packetization_mode == Some(1) {
            if best_pm1_any.is_none() {
                best_pm1_any = Some(p.pt());
            }
            if let Some(plid) = spec.format.profile_level_id {
                let prof = ((plid >> 16) & 0xFF) as u8;
                if let Some(want) = preferred_profile_idc {
                    if prof == want && best_pm1_exact.is_none() {
                        best_pm1_exact = Some(p.pt());
                    }
                }
                if plid == 0x42e01f && best_pm1_cb.is_none() {
                    best_pm1_cb = Some(p.pt());
                }
            }
        }
    }
    best_pm1_exact
        .or(best_pm1_cb)
        .or(best_pm1_any)
        .or(best_any)
}

const MAX_ENCODED_QUEUE_LEN: usize = 12;
const MAX_RECYCLE_BGRA_BUFS: usize = 3;

#[cfg(target_os = "windows")]
fn ensure_mta_com() {
    use windows::Win32::System::Com::{CoInitializeEx, COINIT_MULTITHREADED};
    let _ = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
}

#[cfg(not(target_os = "windows"))]
fn ensure_mta_com() {}

#[cfg(target_os = "windows")]
fn elevate_media_thread_priority() {
    use windows::Win32::System::Threading::{
        GetCurrentThread, SetThreadPriority, THREAD_PRIORITY_HIGHEST,
    };
    let _ = unsafe { SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST) };
}

#[cfg(not(target_os = "windows"))]
fn elevate_media_thread_priority() {}

/// Advances the capture pacing deadline so high-refresh monitors (144/200 Hz) lock
/// accurately to `frame_period` while 59/60 Hz monitors wake `vsync_lead` ahead of
/// VSync and never skip frames due to post-capture sleep overshoot.
pub fn advance_capture_deadline(
    captured_at: Instant,
    prev_due: Instant,
    frame_period: Duration,
    vsync_lead: Duration,
) -> Instant {
    let lead = vsync_lead.min(frame_period / 4);
    let from_prev = prev_due + frame_period;
    if from_prev > captured_at {
        from_prev
    } else {
        captured_at + frame_period.saturating_sub(lead)
    }
}

/// Parses an ICE candidate SDP line and returns its endpoint IP if it is a TURN `relay` candidate.
pub fn extract_relay_candidate_ip(raw_candidate: &str) -> Option<IpAddr> {
    let trimmed = raw_candidate.trim();
    let body = trimmed
        .strip_prefix("a=candidate:")
        .or_else(|| trimmed.strip_prefix("candidate:"))
        .unwrap_or(trimmed);
    let tokens: Vec<&str> = body.split_whitespace().collect();
    // RFC 8445: foundation component transport priority address port typ <type>
    if tokens.len() < 8 {
        return None;
    }
    if !tokens[6].eq_ignore_ascii_case("typ") || !tokens[7].eq_ignore_ascii_case("relay") {
        return None;
    }
    tokens[4].parse::<IpAddr>().ok()
}

pub fn collect_relay_ips_from_sdp(sdp: &str, out: &mut HashSet<IpAddr>) {
    for line in sdp.lines() {
        let trimmed = line.trim();
        if trimmed.starts_with("a=candidate:") {
            if let Some(ip) = extract_relay_candidate_ip(trimmed) {
                out.insert(ip);
            }
        }
    }
}

struct EncodedPipelineItem {
    au: EncodedAccessUnit,
    capture_ms: f32,
}

enum PipelineWorkerEvent {
    Monitors {
        monitors: Vec<MonitorInfo>,
        active_monitor: MonitorInfo,
        virtual_bounds: VirtualDesktopBounds,
    },
    ActiveGeometry {
        active_monitor: MonitorInfo,
        virtual_bounds: VirtualDesktopBounds,
    },
    SecureDesktopWarning {
        active: bool,
        reason: String,
    },
    EncoderInfo {
        vendor: HardwareVendor,
        gpu_name: String,
        zero_copy: bool,
        diag: String,
    },
    Diag(String),
    ResetKeyframeState,
    Error(String),
}

struct MailboxState {
    latest_frame: Option<CapturedFrame>,
    recycle_bufs: Vec<Vec<u8>>,
    active: bool,
    stopped: bool,
    pending_idr: bool,
    request_gdi_snapshot: bool,
    request_reblit_clean: bool,
    pending_bitrate_kbps: Option<u32>,
    pending_monitor_id: Option<String>,
    pending_encoder_reconfigure: Option<(u32, u32)>,
    d3d_ready: bool,
    shared_d3d11: Option<SharedD3D11Device>,
    d3d_generation: u64,
    gpu_zero_copy_active: bool,
}

struct MediaPipeline {
    mailbox: Arc<(Mutex<MailboxState>, Condvar)>,
    encoded_queue: Arc<Mutex<VecDeque<EncodedPipelineItem>>>,
    captured_frames: Arc<AtomicU32>,
    notify: Arc<tokio::sync::Notify>,
    event_rx: mpsc::UnboundedReceiver<PipelineWorkerEvent>,
    capture_thread: Option<std::thread::JoinHandle<()>>,
    encode_thread: Option<std::thread::JoinHandle<()>>,
}

impl MediaPipeline {
    fn start(
        cfg: &WebRtcSessionConfig,
        initial_monitor: MonitorInfo,
        init_bitrate_kbps: u32,
    ) -> Self {
        let mailbox = Arc::new((
            Mutex::new(MailboxState {
                latest_frame: None,
                recycle_bufs: Vec::with_capacity(MAX_RECYCLE_BGRA_BUFS),
                active: false,
                stopped: false,
                pending_idr: true,
                request_gdi_snapshot: false,
                request_reblit_clean: false,
                pending_bitrate_kbps: None,
                pending_monitor_id: None,
                pending_encoder_reconfigure: None,
                d3d_ready: false,
                shared_d3d11: None,
                d3d_generation: 0,
                gpu_zero_copy_active: false,
            }),
            Condvar::new(),
        ));
        let encoded_queue = Arc::new(Mutex::new(VecDeque::with_capacity(MAX_ENCODED_QUEUE_LEN)));
        let captured_frames = Arc::new(AtomicU32::new(0));
        let notify = Arc::new(tokio::sync::Notify::new());
        let (event_tx, event_rx) = mpsc::unbounded_channel();

        let target_fps = cfg.target_fps.clamp(15, 120);
        let cap_monitor_id = cfg.monitor_id.clone();
        let cap_mailbox = Arc::clone(&mailbox);
        let cap_events = event_tx.clone();
        let cap_captured_frames = Arc::clone(&captured_frames);
        let capture_thread = std::thread::Builder::new()
            .name("myserver-ss-cap".to_string())
            .spawn(move || {
                run_capture_worker(
                    cap_monitor_id,
                    target_fps,
                    cap_mailbox,
                    cap_events,
                    cap_captured_frames,
                );
            })
            .ok();

        let enc_mailbox = Arc::clone(&mailbox);
        let enc_queue = Arc::clone(&encoded_queue);
        let enc_notify = Arc::clone(&notify);
        let enc_events = event_tx;
        let encode_thread = std::thread::Builder::new()
            .name("myserver-ss-enc".to_string())
            .spawn(move || {
                run_encode_worker(
                    initial_monitor.width,
                    initial_monitor.height,
                    target_fps,
                    init_bitrate_kbps,
                    enc_mailbox,
                    enc_queue,
                    enc_notify,
                    enc_events,
                );
            })
            .ok();

        Self {
            mailbox,
            encoded_queue,
            captured_frames,
            notify,
            event_rx,
            capture_thread,
            encode_thread,
        }
    }

    fn take_captured_frames(&self) -> u32 {
        self.captured_frames.swap(0, Ordering::Relaxed)
    }

    fn set_active(&self, active: bool) {
        let (lock, cvar) = &*self.mailbox;
        if let Ok(mut st) = lock.lock() {
            st.active = active;
            cvar.notify_all();
        }
    }

    fn request_idr(&self) {
        let (lock, cvar) = &*self.mailbox;
        if let Ok(mut st) = lock.lock() {
            st.pending_idr = true;
            cvar.notify_all();
        }
    }

    fn set_bitrate_kbps(&self, kbps: u32) {
        let (lock, cvar) = &*self.mailbox;
        if let Ok(mut st) = lock.lock() {
            st.pending_bitrate_kbps = Some(kbps);
            cvar.notify_all();
        }
    }

    fn select_monitor(&self, monitor_id: &str) {
        let (lock, cvar) = &*self.mailbox;
        if let Ok(mut st) = lock.lock() {
            st.pending_monitor_id = Some(monitor_id.to_string());
            st.pending_idr = true;
            cvar.notify_all();
        }
    }

    fn drain_encoded(&self) -> Vec<EncodedPipelineItem> {
        let Ok(mut q) = self.encoded_queue.lock() else {
            return Vec::new();
        };
        q.drain(..).collect()
    }

    fn stop(&mut self) {
        let (lock, cvar) = &*self.mailbox;
        if let Ok(mut st) = lock.lock() {
            st.stopped = true;
            st.active = false;
            cvar.notify_all();
        }
        if let Some(h) = self.capture_thread.take() {
            let _ = h.join();
        }
        if let Some(h) = self.encode_thread.take() {
            let _ = h.join();
        }
    }
}

impl Drop for MediaPipeline {
    fn drop(&mut self) {
        self.stop();
    }
}

/// Pushes an encoded AU into the bounded output queue.
/// Returns `true` if a non-IDR overflow forced a queue flush and the caller should request a fresh IDR.
fn push_encoded_item(
    queue: &Arc<Mutex<VecDeque<EncodedPipelineItem>>>,
    notify: &Arc<tokio::sync::Notify>,
    item: EncodedPipelineItem,
) -> bool {
    let mut needs_idr = false;
    let mut pushed = false;
    if let Ok(mut q) = queue.lock() {
        if q.len() >= MAX_ENCODED_QUEUE_LEN {
            if item.au.is_keyframe {
                q.clear();
                q.push_back(item);
                pushed = true;
            } else {
                // Never pluck a single mid-GOP P-frame; flush and request a fresh IDR cleanly.
                q.clear();
                needs_idr = true;
            }
        } else {
            q.push_back(item);
            pushed = true;
        }
    }
    if pushed {
        notify.notify_one();
    }
    needs_idr
}

fn return_bgra_buf(state: &mut MailboxState, mut buf: Vec<u8>) {
    if buf.capacity() == 0 || state.recycle_bufs.len() >= MAX_RECYCLE_BGRA_BUFS {
        return;
    }
    buf.clear();
    state.recycle_bufs.push(buf);
}

fn run_capture_worker(
    monitor_id: Option<String>,
    target_fps: u32,
    mailbox: Arc<(Mutex<MailboxState>, Condvar)>,
    event_tx: mpsc::UnboundedSender<PipelineWorkerEvent>,
    captured_frames: Arc<AtomicU32>,
) {
    ensure_mta_com();
    elevate_media_thread_priority();
    let mut capturer = match DesktopCapturer::new(CaptureConfig {
        monitor_id,
        target_fps,
        idle_keepalive_ms: 500,
    }) {
        Ok(c) => c,
        Err(e) => {
            let (lock, cvar) = &*mailbox;
            if let Ok(mut st) = lock.lock() {
                st.d3d_ready = true;
                cvar.notify_all();
            }
            let _ = event_tx.send(PipelineWorkerEvent::Error(format!(
                "DesktopCapturer init failed: {e}"
            )));
            return;
        }
    };

    let mut last_d3d_gen = capturer.d3d_generation();
    {
        let (lock, cvar) = &*mailbox;
        if let Ok(mut st) = lock.lock() {
            st.shared_d3d11 = capturer.shared_d3d11_device();
            st.d3d_generation = last_d3d_gen;
            st.d3d_ready = true;
            cvar.notify_all();
        }
    }

    let init_mon = capturer.active_monitor().clone();
    let init_luid = capturer.shared_d3d11_device().map(|d| d.adapter_luid).unwrap_or(0);
    let _ = event_tx.send(PipelineWorkerEvent::Diag(format!(
        "capture_init adapter='{}' luid=0x{:x} gpu_prio={} monitor='{}' ({}x{})",
        capturer.adapter_name(),
        init_luid,
        capturer.gpu_priority_diag(),
        init_mon.id,
        init_mon.width,
        init_mon.height
    )));
    let mut last_active_size = (init_mon.width, init_mon.height);
    let mut last_active_origin = (init_mon.x, init_mon.y);
    let _ = event_tx.send(PipelineWorkerEvent::Monitors {
        monitors: capturer.stream_sources(),
        active_monitor: init_mon,
        virtual_bounds: capturer.virtual_bounds(),
    });

    let clamped_fps = target_fps.clamp(15, 240) as u64;
    let exact_frame_pace = Duration::from_micros(1_000_000 / clamped_fps);
    let vsync_lead = Duration::from_micros(1_500);
    let mut next_due = Instant::now();

    loop {
        let (stopped, active, req_mon, req_gdi, req_reblit, recycle_buf, prefer_gpu_zc) = {
            let (lock, cvar) = &*mailbox;
            let Ok(mut st) = lock.lock() else { break };
            loop {
                if st.stopped
                    || st.pending_monitor_id.is_some()
                    || st.request_reblit_clean
                    || st.request_gdi_snapshot
                {
                    break;
                }
                if !st.active {
                    match cvar.wait_timeout(st, Duration::from_millis(50)) {
                        Ok((guard, _)) => {
                            st = guard;
                            continue;
                        }
                        Err(_) => return,
                    }
                }
                let now = Instant::now();
                if now < next_due {
                    let remain = next_due - now;
                    if remain >= Duration::from_micros(500) {
                        match cvar.wait_timeout(st, remain) {
                            Ok((guard, _)) => {
                                st = guard;
                                continue;
                            }
                            Err(_) => return,
                        }
                    }
                }
                break;
            }
            let buf = if st.active { st.recycle_bufs.pop() } else { None };
            let gdi = st.request_gdi_snapshot;
            st.request_gdi_snapshot = false;
            let reblit = st.request_reblit_clean;
            st.request_reblit_clean = false;
            (
                st.stopped,
                st.active,
                st.pending_monitor_id.take(),
                gdi,
                reblit,
                buf,
                st.gpu_zero_copy_active,
            )
        };

        if stopped {
            break;
        }

        if let Some(mon_id) = req_mon {
            match capturer.select_monitor(&mon_id) {
                Ok(picked) => {
                    let cur_luid = capturer.shared_d3d11_device().map(|d| d.adapter_luid).unwrap_or(0);
                    let _ = event_tx.send(PipelineWorkerEvent::Diag(format!(
                        "capture_select adapter='{}' luid=0x{:x} gpu_prio={} monitor='{}' ({}x{})",
                        capturer.adapter_name(),
                        cur_luid,
                        capturer.gpu_priority_diag(),
                        picked.id,
                        picked.width,
                        picked.height
                    )));
                    let _ = event_tx.send(PipelineWorkerEvent::Monitors {
                        monitors: capturer.stream_sources(),
                        active_monitor: picked.clone(),
                        virtual_bounds: capturer.virtual_bounds(),
                    });
                    last_active_size = (picked.width, picked.height);
                    last_active_origin = (picked.x, picked.y);
                    let cur_gen = capturer.d3d_generation();
                    last_d3d_gen = cur_gen;
                    next_due = Instant::now();
                    let (lock, cvar) = &*mailbox;
                    if let Ok(mut st) = lock.lock() {
                        st.shared_d3d11 = capturer.shared_d3d11_device();
                        st.d3d_generation = cur_gen;
                        st.pending_encoder_reconfigure = Some((picked.width, picked.height));
                        st.latest_frame = None;
                        st.pending_idr = true;
                        cvar.notify_all();
                    }
                }
                Err(e) => {
                    let _ = event_tx.send(PipelineWorkerEvent::Error(format!(
                        "select_monitor failed: {e}"
                    )));
                }
            }
            continue;
        }

        if !active {
            continue;
        }

        let now_ms = now_unix_ms();
        if req_reblit {
            let reblitted = capturer
                .reblit_clean_gpu_frame(now_ms)
                .or_else(|| capturer.capture_one_gdi_fallback(now_ms).ok());
            if let Some(diag) = capturer.take_diag_message() {
                let _ = event_tx.send(PipelineWorkerEvent::Diag(diag));
            }
            if let Some(frame) = reblitted {
                let (lock, cvar) = &*mailbox;
                if let Ok(mut st) = lock.lock() {
                    if let Some(old) = st.latest_frame.take() {
                        return_bgra_buf(&mut st, old.bgra);
                    }
                    st.latest_frame = Some(frame);
                    cvar.notify_one();
                }
            }
            continue;
        }

        if req_gdi {
            if let Ok(frame) = capturer.capture_one_gdi_fallback(now_ms) {
                let (lock, cvar) = &*mailbox;
                if let Ok(mut st) = lock.lock() {
                    if let Some(old) = st.latest_frame.take() {
                        return_bgra_buf(&mut st, old.bgra);
                    }
                    st.latest_frame = Some(frame);
                    cvar.notify_one();
                }
            }
            continue;
        }

        let wait_ms = exact_frame_pace.as_millis().clamp(4, 16) as u32;
        let cap_res = capturer.capture_next_into_ex(wait_ms, now_ms, recycle_buf, prefer_gpu_zc);
        if let Some(diag) = capturer.take_diag_message() {
            let _ = event_tx.send(PipelineWorkerEvent::Diag(diag));
        }

        let cur_gen = capturer.d3d_generation();
        if cur_gen != last_d3d_gen {
            last_d3d_gen = cur_gen;
            let cur_mon = capturer.active_monitor();
            let (lock, cvar) = &*mailbox;
            if let Ok(mut st) = lock.lock() {
                st.shared_d3d11 = capturer.shared_d3d11_device();
                st.d3d_generation = cur_gen;
                st.latest_frame = None;
                st.pending_encoder_reconfigure = Some((cur_mon.width, cur_mon.height));
                st.pending_idr = true;
                cvar.notify_all();
            }
        }

        match cap_res {
            Ok(CaptureEvent::Frame(frame)) => {
                let is_mouse_only = frame.is_mouse_only;
                let captured_at = frame.captured_at;
                let cur_mon = capturer.active_monitor();
                if (cur_mon.x, cur_mon.y) != last_active_origin {
                    last_active_origin = (cur_mon.x, cur_mon.y);
                    let _ = event_tx.send(PipelineWorkerEvent::ActiveGeometry {
                        active_monitor: cur_mon.clone(),
                        virtual_bounds: capturer.virtual_bounds(),
                    });
                }
                let (lock, cvar) = &*mailbox;
                if let Ok(mut st) = lock.lock() {
                    if let Some(old) = st.latest_frame.take() {
                        return_bgra_buf(&mut st, old.bgra);
                    }
                    st.latest_frame = Some(frame);
                    captured_frames.fetch_add(1, Ordering::Relaxed);
                    cvar.notify_one();
                }
                if !is_mouse_only {
                    next_due = advance_capture_deadline(captured_at, next_due, exact_frame_pace, vsync_lead);
                }
            }
            Ok(CaptureEvent::SecureDesktopWarning { active, reason }) => {
                let _ = event_tx.send(PipelineWorkerEvent::SecureDesktopWarning { active, reason });
                std::thread::sleep(Duration::from_millis(20));
            }
            Ok(CaptureEvent::MonitorsChanged(monitors)) => {
                let active_mon = capturer.active_monitor().clone();
                let new_size = (active_mon.width, active_mon.height);
                last_active_origin = (active_mon.x, active_mon.y);
                let _ = event_tx.send(PipelineWorkerEvent::Monitors {
                    monitors,
                    active_monitor: active_mon,
                    virtual_bounds: capturer.virtual_bounds(),
                });
                if new_size != last_active_size {
                    last_active_size = new_size;
                    next_due = Instant::now();
                    let (lock, cvar) = &*mailbox;
                    if let Ok(mut st) = lock.lock() {
                        st.pending_encoder_reconfigure = Some(new_size);
                        st.latest_frame = None;
                        st.pending_idr = true;
                        cvar.notify_all();
                    }
                }
            }
            Ok(CaptureEvent::NoChange | CaptureEvent::IdleKeepalive) => {}
            Ok(CaptureEvent::DeviceLostRecovering { .. }) => {
                std::thread::sleep(Duration::from_millis(4));
            }
            Err(_) => {
                std::thread::sleep(Duration::from_millis(10));
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn run_encode_worker(
    init_w: u32,
    init_h: u32,
    target_fps: u32,
    init_bitrate_kbps: u32,
    mailbox: Arc<(Mutex<MailboxState>, Condvar)>,
    encoded_queue: Arc<Mutex<VecDeque<EncodedPipelineItem>>>,
    notify: Arc<tokio::sync::Notify>,
    event_tx: mpsc::UnboundedSender<PipelineWorkerEvent>,
) {
    ensure_mta_com();
    elevate_media_thread_priority();
    let mut current_bitrate = init_bitrate_kbps;
    let mut current_w = init_w;
    let mut current_h = init_h;

    let (init_d3d, mut encoder_d3d_gen) = {
        let (lock, cvar) = &*mailbox;
        let Ok(mut st) = lock.lock() else { return };
        let deadline = Instant::now() + Duration::from_millis(500);
        while !st.d3d_ready && !st.stopped {
            let remain = deadline.saturating_duration_since(Instant::now());
            if remain.is_zero() {
                break;
            }
            if let Ok((guard, _)) = cvar.wait_timeout(st, remain) {
                st = guard;
            } else {
                return;
            }
        }
        if st.stopped {
            return;
        }
        (st.shared_d3d11.clone(), st.d3d_generation)
    };

    let mut encoder = match MftH264Encoder::new_with_d3d(
        EncoderConfig {
            width: current_w,
            height: current_h,
            fps: target_fps,
            bitrate_kbps: init_bitrate_kbps,
            keyframe_cooldown_ms: 250,
        },
        init_d3d,
    ) {
        Ok(e) => e,
        Err(e) => {
            let _ = event_tx.send(PipelineWorkerEvent::Error(format!(
                "MftH264Encoder init failed: {e}"
            )));
            return;
        }
    };

    {
        let (lock, cvar) = &*mailbox;
        if let Ok(mut st) = lock.lock() {
            st.gpu_zero_copy_active = encoder.is_gpu_zero_copy();
            cvar.notify_all();
        }
    }

    let _ = event_tx.send(PipelineWorkerEvent::EncoderInfo {
        vendor: encoder.active_vendor(),
        gpu_name: encoder.active_gpu_name().to_string(),
        zero_copy: encoder.is_gpu_zero_copy(),
        diag: encoder.init_diag().to_string(),
    });

    let mut last_frame: Option<CapturedFrame> = None;
    let mut last_idr_retry_ms: u64 = 0;

    loop {
        let pre_now_ms = now_unix_ms();
        let ready_for_input = encoder.can_accept_input(pre_now_ms);
        if encoder.has_in_flight() || encoder.has_pending_outputs() {
            let drained = encoder.drain_outputs(pre_now_ms);
            let mut overflow_idr = false;
            for au in drained {
                let cap_ms = au.capture_ms;
                if push_encoded_item(
                    &encoded_queue,
                    &notify,
                    EncodedPipelineItem {
                        au,
                        capture_ms: cap_ms,
                    },
                ) {
                    overflow_idr = true;
                }
            }
            if overflow_idr {
                let _ = encoder.request_idr(pre_now_ms);
            }
        }

        let (stopped, active, reconfig, d3d_update, new_bitrate, want_idr, frame_opt) = {
            let (lock, cvar) = &*mailbox;
            let Ok(mut st) = lock.lock() else { break };
            let can_handle_idr = st.active && st.pending_idr;
            let d3d_gen_changed = st.d3d_generation != encoder_d3d_gen;
            let has_ready_frame = ready_for_input && st.latest_frame.is_some();
            if !st.stopped
                && !has_ready_frame
                && st.pending_encoder_reconfigure.is_none()
                && st.pending_bitrate_kbps.is_none()
                && !d3d_gen_changed
                && !can_handle_idr
            {
                let wait_dur = if !ready_for_input || encoder.has_in_flight() || encoder.has_pending_outputs() {
                    Duration::from_millis(1)
                } else {
                    Duration::from_millis(16)
                };
                if let Ok((guard, _)) = cvar.wait_timeout(st, wait_dur) {
                    st = guard;
                } else {
                    break;
                }
            }
            let want_idr = st.pending_idr;
            if want_idr && st.active {
                st.pending_idr = false;
            }
            let reconfig = st.pending_encoder_reconfigure.take();
            let d3d_gen_changed = st.d3d_generation != encoder_d3d_gen;
            let d3d_update = if reconfig.is_some() || d3d_gen_changed {
                Some((st.shared_d3d11.clone(), st.d3d_generation))
            } else {
                None
            };
            // Never take/drop latest_frame while an async HW encoder has zero input credits.
            let take_frame = if ready_for_input || !st.active {
                st.latest_frame.take()
            } else {
                None
            };
            (
                st.stopped,
                st.active,
                reconfig,
                d3d_update,
                st.pending_bitrate_kbps.take(),
                want_idr,
                take_frame,
            )
        };

        if stopped {
            break;
        }

        if let Some((latest_d3d, new_d3d_gen)) = d3d_update {
            let (w, h) = reconfig.unwrap_or((current_w, current_h));
            current_w = w;
            current_h = h;
            if let Some(prev) = last_frame.take() {
                if let Ok(mut st) = mailbox.0.lock() {
                    return_bgra_buf(&mut st, prev.bgra);
                }
            }
            match MftH264Encoder::new_with_d3d(
                EncoderConfig {
                    width: w,
                    height: h,
                    fps: target_fps,
                    bitrate_kbps: current_bitrate,
                    keyframe_cooldown_ms: 250,
                },
                latest_d3d,
            ) {
                Ok(rebuilt) => {
                    let _ = event_tx.send(PipelineWorkerEvent::EncoderInfo {
                        vendor: rebuilt.active_vendor(),
                        gpu_name: rebuilt.active_gpu_name().to_string(),
                        zero_copy: rebuilt.is_gpu_zero_copy(),
                        diag: rebuilt.init_diag().to_string(),
                    });
                    encoder = rebuilt;
                }
                Err(e) => {
                    let _ = event_tx.send(PipelineWorkerEvent::Error(format!(
                        "Monitor switch encoder rebuild failed: {e}"
                    )));
                }
            }
            encoder_d3d_gen = new_d3d_gen;
            {
                let (lock, cvar) = &*mailbox;
                if let Ok(mut st) = lock.lock() {
                    st.gpu_zero_copy_active = encoder.is_gpu_zero_copy();
                    cvar.notify_all();
                }
            }
            last_idr_retry_ms = 0;
            let _ = event_tx.send(PipelineWorkerEvent::ResetKeyframeState);
        }

        if let Some(kbps) = new_bitrate {
            current_bitrate = kbps;
            encoder.set_bitrate_kbps(kbps);
        }

        if !active {
            if let Some(unused) = frame_opt {
                if let Ok(mut st) = mailbox.0.lock() {
                    return_bgra_buf(&mut st, unused.bgra);
                }
            }
            continue;
        }

        let now_ms = now_unix_ms();
        if want_idr {
            let _ = encoder.request_idr(now_ms);
        }

        if let Some(frame) = frame_opt {
            let prev_zc = encoder.is_gpu_zero_copy();
            match encoder.encode_bgra_multi(&frame, now_ms) {
                Ok(aus) => {
                    let mut overflow_idr = false;
                    for au in aus {
                        let cap_ms = au.capture_ms;
                        if push_encoded_item(
                            &encoded_queue,
                            &notify,
                            EncodedPipelineItem {
                                au,
                                capture_ms: cap_ms,
                            },
                        ) {
                            overflow_idr = true;
                        }
                    }
                    if overflow_idr {
                        let _ = encoder.request_idr(now_ms);
                    }
                }
                Err(e) => {
                    let _ = event_tx.send(PipelineWorkerEvent::Error(e));
                }
            }
            let cur_zc = encoder.is_gpu_zero_copy();
            if cur_zc != prev_zc {
                let (lock, cvar) = &*mailbox;
                if let Ok(mut st) = lock.lock() {
                    st.gpu_zero_copy_active = cur_zc;
                    cvar.notify_all();
                }
                let _ = event_tx.send(PipelineWorkerEvent::EncoderInfo {
                    vendor: encoder.active_vendor(),
                    gpu_name: encoder.active_gpu_name().to_string(),
                    zero_copy: cur_zc,
                    diag: encoder.init_diag().to_string(),
                });
            }
            // Only cache CPU BGRA frames for idle IDR retry; never hold a GPU NV12 ring slot in last_frame.
            if !frame.bgra.is_empty() {
                if let Some(prev) = last_frame.replace(frame) {
                    if let Ok(mut st) = mailbox.0.lock() {
                        return_bgra_buf(&mut st, prev.bgra);
                    }
                }
            }
        } else {
            let drained = encoder.drain_outputs(now_ms);
            let mut overflow_idr = false;
            for au in drained {
                let cap_ms = au.capture_ms;
                if push_encoded_item(
                    &encoded_queue,
                    &notify,
                    EncodedPipelineItem {
                        au,
                        capture_ms: cap_ms,
                    },
                ) {
                    overflow_idr = true;
                }
            }
            if overflow_idr {
                let _ = encoder.request_idr(now_ms);
            }

            if (want_idr || encoder.has_pending_idr())
                && now_ms.saturating_sub(last_idr_retry_ms) >= 260
            {
                last_idr_retry_ms = now_ms;
                if let Some(cached) = last_frame.as_ref() {
                    let _ = encoder.request_idr(now_ms);
                    let prev_zc = encoder.is_gpu_zero_copy();
                    match encoder.encode_bgra_multi(cached, now_ms) {
                        Ok(aus) => {
                            let mut retry_overflow_idr = false;
                            for au in aus {
                                let cap_ms = au.capture_ms;
                                if push_encoded_item(
                                    &encoded_queue,
                                    &notify,
                                    EncodedPipelineItem {
                                        au,
                                        capture_ms: cap_ms,
                                    },
                                ) {
                                    retry_overflow_idr = true;
                                }
                            }
                            if retry_overflow_idr {
                                let _ = encoder.request_idr(now_ms);
                            }
                        }
                        Err(e) => {
                            let _ = event_tx.send(PipelineWorkerEvent::Error(e));
                        }
                    }
                    let cur_zc = encoder.is_gpu_zero_copy();
                    if cur_zc != prev_zc {
                        let (lock, cvar) = &*mailbox;
                        if let Ok(mut st) = lock.lock() {
                            st.gpu_zero_copy_active = cur_zc;
                            cvar.notify_all();
                        }
                        let _ = event_tx.send(PipelineWorkerEvent::EncoderInfo {
                            vendor: encoder.active_vendor(),
                            gpu_name: encoder.active_gpu_name().to_string(),
                            zero_copy: cur_zc,
                            diag: encoder.init_diag().to_string(),
                        });
                    }
                } else if encoder.is_gpu_zero_copy() {
                    if let Ok(mut st) = mailbox.0.lock() {
                        st.request_reblit_clean = true;
                        mailbox.1.notify_all();
                    }
                } else if let Ok(mut st) = mailbox.0.lock() {
                    st.request_gdi_snapshot = true;
                    mailbox.1.notify_all();
                }
            }
        }
    }
}

/// Updates the cached video packet loss percentage (0.0..=100.0) from `str0m` egress stats.
/// Holds the previous loss value across brief `None` ticks between RTCP Receiver Reports,
/// then clears stale loss to `0.0` after 3 consecutive `None` ticks.
pub fn update_video_loss_pct(
    last_loss_pct: f32,
    stale_ticks: u8,
    sample: Option<f32>,
) -> (f32, u8) {
    match sample {
        Some(loss) => ((loss * 100.0).clamp(0.0, 100.0), 0),
        None => {
            let next_ticks = stale_ticks.saturating_add(1);
            if next_ticks >= 3 {
                (0.0, 0)
            } else {
                (last_loss_pct, next_ticks)
            }
        }
    }
}

struct ActiveWebRtcSession {
    session_id: String,
    peer_name: String,
    mode: PermissionMode,
    rtc: Rtc,
    udp: TokioUdpSocket,
    local_candidate_addrs: Vec<SocketAddr>,
    remote_relay_ips: HashSet<IpAddr>,
    video_mid: Option<Mid>,
    audio_mid: Option<Mid>,
    video_pt: Option<Pt>,
    audio_pt: Option<Pt>,
    input_channel: Option<ChannelId>,
    input_reliable_channel: Option<ChannelId>,
    telemetry_channel: Option<ChannelId>,
    pipeline: MediaPipeline,
    monitors: Vec<MonitorInfo>,
    active_monitor: MonitorInfo,
    encoder_vendor: HardwareVendor,
    encoder_gpu_name: String,
    last_used_zero_copy: bool,
    diag_last_emit_ms: u64,
    diag_p_frames: u32,
    diag_p_bytes_sum: u64,
    diag_max_p_bytes: usize,
    diag_last_idr_bytes: usize,
    audio: Option<WasapiLoopbackCapture>,
    injector: Win32InputInjector,
    bitrate: BitrateController,
    quality_cap_kbps: u32,
    route_tier: RouteTier,
    connected: bool,
    dtls_connected: bool,
    ever_connected: bool,
    privacy_paused: bool,
    has_sent_keyframe: bool,
    needs_idr_resend: bool,
    last_rtt_ms: f32,
    last_jitter_ms: f32,
    last_loss_pct: f32,
    loss_none_ticks: u8,
    last_capture_ms: f32,
    last_encode_ms: f32,
    frame_counter: u64,
    last_stats_emit_ms: u64,
    started_at: Instant,
    next_deadline: Instant,
}

impl ActiveWebRtcSession {
    fn shutdown_cleanly(&mut self) {
        self.pipeline.stop();
        self.injector.release_all_inputs(now_unix_ms());
        if let Some(audio) = &mut self.audio {
            audio.restore_local_mute();
        }
    }

    fn feed_udp_packet(&mut self, pkt: &[u8], src: SocketAddr, now: Instant) {
        let dst = pick_matching_local_addr(&self.local_candidate_addrs, src.ip());
        let is_relayed = self.remote_relay_ips.contains(&src.ip());
        let next_tier = classify_route_tier(dst.ip(), src.ip(), is_relayed);
        if next_tier != self.route_tier && next_tier != RouteTier::Unknown {
            self.route_tier = next_tier;
            let tier_kbps = self.bitrate.set_tier(next_tier);
            let capped = tier_kbps.min(self.quality_cap_kbps);
            self.pipeline.set_bitrate_kbps(capped);
        }
        if let Ok(receive) = Receive::new(Protocol::Udp, src, dst, pkt) {
            let _ = self.rtc.handle_input(Input::Receive(now, receive));
        }
    }

    /// Drains every pending output from `str0m` until `Output::Timeout`, upholding the
    /// single-mutation invariant.
    async fn drain_rtc_outputs(&mut self, cfg: &WebRtcSessionConfig) -> Result<(), String> {
        let _ = self.rtc.handle_input(Input::Timeout(Instant::now()));
        loop {
            match self.rtc.poll_output() {
                Ok(Output::Timeout(deadline)) => {
                    self.next_deadline = deadline;
                    break;
                }
                Ok(Output::Transmit(tx)) => {
                    let _ = self.udp.send_to(&tx.contents, tx.destination).await;
                }
                Ok(Output::Event(ev)) => {
                    self.handle_rtc_event(ev, cfg);
                }
                Err(e) => {
                    return Err(format!("str0m poll_output error: {e}"));
                }
            }
        }
        Ok(())
    }

    fn handle_rtc_event(&mut self, event: Event, cfg: &WebRtcSessionConfig) {
        let now_ms = now_unix_ms();
        match event {
            Event::Connected => {
                self.ever_connected = true;
                self.connected = true;
                self.dtls_connected = true;
                self.needs_idr_resend = true;
                self.diag_last_emit_ms = now_ms;
                let _ = self.pipeline.take_captured_frames();
                self.pipeline.set_active(!self.privacy_paused);
                self.pipeline.request_idr();
                emit_sidecar_event(&SidecarEvent::SessionState {
                    session_id: Some(self.session_id.clone()),
                    state: "streaming".to_string(),
                    peer_name: Some(self.peer_name.clone()),
                    mode: Some(self.mode),
                    reason: None,
                });
            }
            Event::IceConnectionStateChange(state) => match state {
                IceConnectionState::Connected | IceConnectionState::Completed => {
                    self.connected = true;
                    if self.ever_connected {
                        self.dtls_connected = true;
                        self.needs_idr_resend = true;
                        self.pipeline.set_active(!self.privacy_paused);
                        self.pipeline.request_idr();
                        emit_sidecar_event(&SidecarEvent::SessionState {
                            session_id: Some(self.session_id.clone()),
                            state: "streaming".to_string(),
                            peer_name: Some(self.peer_name.clone()),
                            mode: Some(self.mode),
                            reason: None,
                        });
                    } else {
                        emit_sidecar_event(&SidecarEvent::SessionState {
                            session_id: Some(self.session_id.clone()),
                            state: "connecting".to_string(),
                            peer_name: Some(self.peer_name.clone()),
                            mode: Some(self.mode),
                            reason: None,
                        });
                    }
                }
                IceConnectionState::Disconnected => {
                    self.connected = false;
                    self.dtls_connected = false;
                    self.pipeline.set_active(false);
                    self.injector.release_all_inputs(now_ms);
                    emit_sidecar_event(&SidecarEvent::SessionState {
                        session_id: Some(self.session_id.clone()),
                        state: "recovering".to_string(),
                        peer_name: Some(self.peer_name.clone()),
                        mode: Some(self.mode),
                        reason: Some("ice_disconnected".to_string()),
                    });
                }
                IceConnectionState::New | IceConnectionState::Checking => {}
            },
            Event::MediaAdded(media) => {
                if media.kind == MediaKind::Video && self.video_mid.is_none() {
                    self.video_mid = Some(media.mid);
                    self.video_pt = self.pick_video_pt(media.mid);
                } else if media.kind == MediaKind::Audio && self.audio_mid.is_none() {
                    self.audio_mid = Some(media.mid);
                    self.audio_pt = self.pick_audio_pt(media.mid);
                }
            }
            Event::KeyframeRequest(_) => {
                self.needs_idr_resend = true;
                self.pipeline.request_idr();
            }
            Event::ChannelOpen(cid, label) => {
                if label.eq_ignore_ascii_case("input") {
                    self.input_channel = Some(cid);
                } else if label.eq_ignore_ascii_case("input_reliable") {
                    self.input_reliable_channel = Some(cid);
                } else if label.eq_ignore_ascii_case("telemetry") || label.eq_ignore_ascii_case("stats") {
                    self.telemetry_channel = Some(cid);
                }
            }
            Event::ChannelData(data) => {
                if Some(data.id) == self.input_channel
                    || Some(data.id) == self.input_reliable_channel
                    || data.binary
                {
                    if let Ok(pkt) = InputPacket::decode(&data.data) {
                        let outcome = self.injector.dispatch(pkt.event, now_ms);
                        if outcome.uipi_blocked {
                            emit_sidecar_event(&SidecarEvent::UipiWarning {
                                active: true,
                                message: "Foreground window runs elevated (UIPI blocked SendInput)".to_string(),
                            });
                        }
                    }
                }
            }
            Event::ChannelClose(cid) => {
                if self.input_channel == Some(cid) {
                    self.input_channel = None;
                    if self.input_reliable_channel.is_none() {
                        self.injector.release_all_inputs(now_ms);
                    }
                }
                if self.input_reliable_channel == Some(cid) {
                    self.input_reliable_channel = None;
                    self.injector.release_all_inputs(now_ms);
                }
                if self.telemetry_channel == Some(cid) {
                    self.telemetry_channel = None;
                }
            }
            Event::PeerStats(stats) => {
                if let Some(rtt) = stats.rtt {
                    self.last_rtt_ms = rtt.as_secs_f32() * 1000.0;
                }
                let next_kbps = self.bitrate.on_network_sample(self.last_loss_pct, self.last_rtt_ms);
                let cap = self.quality_cap_kbps.min(cfg.max_bitrate_kbps.max(800));
                let capped = next_kbps.min(cap);
                self.pipeline.set_bitrate_kbps(capped);
            }
            Event::MediaEgressStats(egress) => {
                if self.video_mid == Some(egress.mid) {
                    let (loss_pct, stale_ticks) = update_video_loss_pct(
                        self.last_loss_pct,
                        self.loss_none_ticks,
                        egress.loss,
                    );
                    self.last_loss_pct = loss_pct;
                    self.loss_none_ticks = stale_ticks;
                    if let Some(rtt) = egress.rtt {
                        self.last_rtt_ms = rtt.as_secs_f32() * 1000.0;
                    }
                }
            }
            _ => {}
        }
    }

    fn pick_video_pt(&mut self, mid: Mid) -> Option<Pt> {
        pick_h264_pt_for_writer(&mut self.rtc, mid, None)
    }

    async fn send_encoded_video_au(&mut self, au: EncodedAccessUnit, cfg: &WebRtcSessionConfig) {
        if !has_slice_nal(&au.data) {
            return;
        }
        self.last_encode_ms = au.encode_ms;
        self.last_used_zero_copy = au.used_zero_copy;
        let au_len = au.data.len();
        if au.is_keyframe {
            self.diag_last_idr_bytes = au_len;
        } else {
            self.diag_p_frames = self.diag_p_frames.saturating_add(1);
            self.diag_p_bytes_sum = self.diag_p_bytes_sum.saturating_add(au_len as u64);
            self.diag_max_p_bytes = self.diag_max_p_bytes.max(au_len);
        }
        if au.is_keyframe {
            if let (Some(mid), Some(prof_idc)) = (self.video_mid, extract_sps_profile_idc(&au.data)) {
                if let Some(matched_pt) = pick_h264_pt_for_writer(&mut self.rtc, mid, Some(prof_idc)) {
                    self.video_pt = Some(matched_pt);
                }
            }
        }
        if let (Some(mid), Some(pt)) = (self.video_mid, self.video_pt) {
            let is_keyframe = au.is_keyframe;
            let wrote = if let Some(writer) = self.rtc.writer(mid) {
                let media_time = MediaTime::new(au.pts_90khz, Frequency::NINETY_KHZ);
                writer.write(pt, Instant::now(), media_time, au.data).is_ok()
            } else {
                false
            };
            if wrote {
                self.frame_counter += 1;
                if is_keyframe {
                    self.has_sent_keyframe = true;
                    self.needs_idr_resend = false;
                }
            }
            let _ = self.drain_rtc_outputs(cfg).await;
        }
    }

    async fn drain_pipeline_outputs(&mut self, cfg: &WebRtcSessionConfig) {
        if !self.dtls_connected || self.privacy_paused {
            return;
        }
        let items = self.pipeline.drain_encoded();
        for item in items {
            if item.capture_ms > 0.0 {
                self.last_capture_ms = item.capture_ms;
            }
            self.send_encoded_video_au(item.au, cfg).await;
        }
    }

    fn drain_pipeline_events(&mut self) -> Option<SignalingMessage> {
        let mut outbound = None;
        while let Ok(ev) = self.pipeline.event_rx.try_recv() {
            match ev {
                PipelineWorkerEvent::Monitors {
                    monitors,
                    active_monitor,
                    virtual_bounds,
                } => {
                    self.injector
                        .update_display_geometry(active_monitor.clone(), virtual_bounds);
                    self.active_monitor = active_monitor.clone();
                    self.monitors = monitors.clone();
                    emit_sidecar_event(&SidecarEvent::Monitors {
                        monitors: monitors.clone(),
                        active_monitor_id: active_monitor.id,
                    });
                    outbound = Some(SignalingMessage::MonitorList {
                        session_id: self.session_id.clone(),
                        monitors,
                    });
                }
                PipelineWorkerEvent::ActiveGeometry {
                    active_monitor,
                    virtual_bounds,
                } => {
                    self.injector
                        .update_display_geometry(active_monitor.clone(), virtual_bounds);
                    self.active_monitor = active_monitor;
                }
                PipelineWorkerEvent::SecureDesktopWarning { active, reason } => {
                    emit_sidecar_event(&SidecarEvent::SecureDesktopWarning { active, reason });
                }
                PipelineWorkerEvent::EncoderInfo {
                    vendor,
                    gpu_name,
                    zero_copy,
                    diag,
                } => {
                    self.encoder_vendor = vendor;
                    self.encoder_gpu_name = gpu_name;
                    self.last_used_zero_copy = zero_copy;
                    emit_diag_line(&diag);
                }
                PipelineWorkerEvent::Diag(message) => {
                    emit_diag_line(&message);
                }
                PipelineWorkerEvent::ResetKeyframeState => {
                    self.has_sent_keyframe = false;
                    self.needs_idr_resend = true;
                }
                PipelineWorkerEvent::Error(message) => {
                    emit_sidecar_event(&SidecarEvent::Error { message });
                }
            }
        }
        outbound
    }

    fn pick_audio_pt(&mut self, mid: Mid) -> Option<Pt> {
        let writer = self.rtc.writer(mid)?;
        writer
            .payload_params()
            .find(|p| p.spec().codec == str0m::format::Codec::Opus)
            .map(|p| p.pt())
    }

    fn emit_telemetry_snapshot(&mut self, now_ms: u64) {
        let elapsed_s = now_ms.saturating_sub(self.last_stats_emit_ms).max(1) as f32 / 1000.0;
        let fps = (self.frame_counter as f32) / elapsed_s;
        self.frame_counter = 0;
        self.last_stats_emit_ms = now_ms;

        let path_tag = if self.last_used_zero_copy { "ZC" } else { "CPU" };
        let snapshot = StreamStatsSnapshot {
            route_tier: self.route_tier,
            capture_ms: self.last_capture_ms,
            encode_ms: self.last_encode_ms,
            net_rtt_ms: self.last_rtt_ms,
            jitter_ms: self.last_jitter_ms,
            packet_loss_pct: self.last_loss_pct,
            decode_ms: 0.0,
            render_ms: 0.0,
            fps,
            bitrate_kbps: self.bitrate.current_kbps(),
            dropped_frames: 0,
            active_codec: format!("H.264/{} [{}]", self.encoder_vendor.as_str(), path_tag),
            active_gpu: self.encoder_gpu_name.clone(),
            timestamp_ms: now_ms,
        };

        if self.dtls_connected
            && !self.privacy_paused
            && now_ms.saturating_sub(self.diag_last_emit_ms) >= 5000
        {
            let diag_elapsed_s =
                now_ms.saturating_sub(self.diag_last_emit_ms).max(1) as f32 / 1000.0;
            let cap_fps = (self.pipeline.take_captured_frames() as f32) / diag_elapsed_s;
            let avg_p_kb = if self.diag_p_frames > 0 {
                (self.diag_p_bytes_sum as f32) / (self.diag_p_frames as f32) / 1024.0
            } else {
                0.0
            };
            let max_p_kb = (self.diag_max_p_bytes as f32) / 1024.0;
            let idr_kb = (self.diag_last_idr_bytes as f32) / 1024.0;
            emit_diag_line(&format!(
                "stats fps={:.1} cap_fps={:.1} codec=H.264/{} path={} cap={:.1}ms enc={:.1}ms bitrate={}kbps avg_p={:.1}KB max_p={:.1}KB last_idr={:.1}KB",
                fps,
                cap_fps,
                self.encoder_vendor.as_str(),
                path_tag,
                self.last_capture_ms,
                self.last_encode_ms,
                self.bitrate.current_kbps(),
                avg_p_kb,
                max_p_kb,
                idr_kb
            ));
            self.diag_p_frames = 0;
            self.diag_p_bytes_sum = 0;
            self.diag_max_p_bytes = 0;
            self.diag_last_emit_ms = now_ms;
        }

        emit_sidecar_event(&SidecarEvent::Stats {
            session_id: self.session_id.clone(),
            snapshot: snapshot.clone(),
        });

        if let (Some(cid), Ok(json)) = (self.telemetry_channel, serde_json::to_string(&snapshot)) {
            if let Some(mut ch) = self.rtc.channel(cid) {
                let _ = ch.write(false, json.as_bytes());
            }
        }
    }
}

impl Drop for ActiveWebRtcSession {
    fn drop(&mut self) {
        self.shutdown_cleanly();
    }
}

#[cfg(target_os = "windows")]
fn configure_udp_socket_buffers(udp: &TokioUdpSocket) {
    use std::os::windows::io::AsRawSocket;
    use windows::Win32::Networking::WinSock::{
        setsockopt, SOCKET, SOL_SOCKET, SO_RCVBUF, SO_SNDBUF,
    };
    let sock = SOCKET(udp.as_raw_socket() as usize);
    for opt in [SO_SNDBUF, SO_RCVBUF] {
        for size in [4 * 1024 * 1024_i32, 2 * 1024 * 1024_i32, 1 * 1024 * 1024_i32] {
            let ret = unsafe { setsockopt(sock, SOL_SOCKET, opt, Some(&size.to_ne_bytes())) };
            if ret == 0 {
                break;
            }
        }
    }
}

#[cfg(not(target_os = "windows"))]
fn configure_udp_socket_buffers(_udp: &TokioUdpSocket) {}

async fn create_webrtc_session_from_offer(
    cfg: &WebRtcSessionConfig,
    session_id: String,
    peer_name: String,
    mode: PermissionMode,
    offer_sdp: &str,
    ice_servers: &[IceServerEntry],
) -> Result<(ActiveWebRtcSession, String), String> {
    let offer = SdpOffer::from_sdp_string(offer_sdp)
        .map_err(|e| format!("Invalid SDP offer: {e}"))?;

    let udp = TokioUdpSocket::bind("0.0.0.0:0")
        .await
        .map_err(|e| format!("Failed to bind WebRTC UDP socket: {e}"))?;
    configure_udp_socket_buffers(&udp);
    let local_port = udp
        .local_addr()
        .map_err(|e| format!("Failed to inspect UDP local_addr: {e}"))?
        .port();

    let mut rtc = Rtc::builder()
        .set_stats_interval(Some(Duration::from_secs(1)))
        .set_send_buffer_video(2048)
        .build();

    let mut local_candidate_addrs: Vec<SocketAddr> = Vec::new();
    let local_ips = discover_local_ipv4_addrs();
    for ip in &local_ips {
        let addr = SocketAddr::new(IpAddr::V4(*ip), local_port);
        if let Ok(cand) = Candidate::host(addr, "udp") {
            rtc.add_local_candidate(cand);
            local_candidate_addrs.push(addr);
        }
    }
    if local_ips.is_empty() {
        let addr = SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), local_port);
        if let Ok(cand) = Candidate::host(addr, "udp") {
            rtc.add_local_candidate(cand);
            local_candidate_addrs.push(addr);
        }
    }

    if let Some(mapped) = discover_stun_reflexive_addr(&udp, ice_servers).await {
        let base_ip = local_ips.first().copied().unwrap_or(Ipv4Addr::UNSPECIFIED);
        let base = SocketAddr::new(IpAddr::V4(base_ip), local_port);
        if let Ok(srflx) = Candidate::server_reflexive(mapped, base, "udp") {
            rtc.add_local_candidate(srflx);
        }
    }

    let answer = rtc
        .sdp_api()
        .accept_offer(offer)
        .map_err(|e| format!("accept_offer failed: {e}"))?;

    let mut remote_relay_ips: HashSet<IpAddr> = HashSet::new();
    collect_relay_ips_from_sdp(offer_sdp, &mut remote_relay_ips);

    let monitors = enumerate_monitors();
    let stream_sources = enumerate_stream_sources();
    let mon = pick_monitor(&monitors, cfg.monitor_id.as_deref());
    let vbounds = super::capture_dxgi::compute_virtual_bounds(&monitors);

    emit_sidecar_event(&SidecarEvent::Monitors {
        monitors: stream_sources.clone(),
        active_monitor_id: mon.id.clone(),
    });

    let mut bitrate = BitrateController::for_tier(RouteTier::Lan);
    let quality_cap_kbps = cfg.max_bitrate_kbps.max(800);
    let init_kbps = bitrate.set_max_cap_kbps(quality_cap_kbps);

    let pipeline = MediaPipeline::start(cfg, mon.clone(), init_kbps);

    let audio = if cfg.audio_enabled {
        WasapiLoopbackCapture::new(AudioConfig {
            mute_local_speaker: cfg.mute_local_audio,
            ..AudioConfig::default()
        })
        .ok()
    } else {
        None
    };

    let injector = Win32InputInjector::new(
        InputInjectorConfig {
            permission_mode: mode,
            dead_man_timeout_ms: 300,
        },
        mon.clone(),
        vbounds,
    );

    let session = ActiveWebRtcSession {
        session_id,
        peer_name,
        mode,
        rtc,
        udp,
        local_candidate_addrs,
        remote_relay_ips,
        video_mid: None,
        audio_mid: None,
        video_pt: None,
        audio_pt: None,
        input_channel: None,
        input_reliable_channel: None,
        telemetry_channel: None,
        pipeline,
        monitors: stream_sources,
        active_monitor: mon,
        encoder_vendor: HardwareVendor::FallbackStub,
        encoder_gpu_name: String::new(),
        audio,
        injector,
        bitrate,
        quality_cap_kbps,
        route_tier: RouteTier::Unknown,
        connected: false,
        dtls_connected: false,
        ever_connected: false,
        privacy_paused: false,
        has_sent_keyframe: false,
        needs_idr_resend: true,
        last_rtt_ms: 0.0,
        last_jitter_ms: 0.0,
        last_loss_pct: 0.0,
        loss_none_ticks: 0,
        last_capture_ms: 0.0,
        last_encode_ms: 0.0,
        frame_counter: 0,
        last_stats_emit_ms: now_unix_ms(),
        started_at: Instant::now(),
        next_deadline: Instant::now() + Duration::from_millis(20),
        last_used_zero_copy: false,
        diag_last_emit_ms: now_unix_ms(),
        diag_p_frames: 0,
        diag_p_bytes_sum: 0,
        diag_max_p_bytes: 0,
        diag_last_idr_bytes: 0,
    };

    Ok((session, answer.to_sdp_string()))
}

pub async fn run_webrtc_host_loop(
    cfg: WebRtcSessionConfig,
    mut cmd_rx: mpsc::Receiver<SidecarCommand>,
) -> Result<(), String> {
    let identity = HostIdentity::load_or_create();
    emit_sidecar_event(&SidecarEvent::Ready {
        pid: std::process::id(),
        device_id: cfg.device_id.clone(),
        host_pubkey_b64: identity.public_key_b64.clone(),
    });

    let initial_displays = super::capture_dxgi::enumerate_monitors();
    let initial_sources = super::capture_dxgi::enumerate_stream_sources();
    let initial_active = super::capture_dxgi::pick_monitor(&initial_displays, cfg.monitor_id.as_deref());
    emit_sidecar_event(&SidecarEvent::Monitors {
        monitors: initial_sources,
        active_monitor_id: initial_active.id,
    });

    let ws_url = build_signaling_ws_url(&cfg)?;
    let mut ice_servers = fetch_ice_servers(&cfg.http_base_url, &cfg.bearer_token).await;

    let mut guard = SelfMirrorGuard::new();
    let mut active_session: Option<ActiveWebRtcSession> = None;
    let mut pending_peer: Option<(String, String, PermissionMode)> = None;
    let mut pending_ice_candidates: HashMap<String, Vec<String>> = HashMap::new();
    let frame_interval = Duration::from_millis((1000 / cfg.target_fps.clamp(15, 120)) as u64);
    let mut media_tick = tokio::time::interval(frame_interval);
    media_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut udp_buf = vec![0u8; 2048];
    let mut reconnect_delay_secs: u64 = 1;
    let mut should_exit_permanently = false;

    'reconnect: while !should_exit_permanently {
        let ws_stream = match connect_ws_tls_flexible(&ws_url).await {
            Ok(s) => {
                reconnect_delay_secs = 1;
                s
            }
            Err(err) => {
                emit_sidecar_event(&SidecarEvent::SignalingState {
                    connected: false,
                    detail: format!("reconnecting:{reconnect_delay_secs}s"),
                });
                emit_sidecar_event(&SidecarEvent::Error { message: err });
                tokio::select! {
                    cmd_opt = cmd_rx.recv() => {
                        match cmd_opt {
                            None | Some(SidecarCommand::Shutdown) => break 'reconnect,
                            Some(_) => continue 'reconnect,
                        }
                    }
                    _ = tokio::time::sleep(Duration::from_secs(reconnect_delay_secs)) => {
                        reconnect_delay_secs = (reconnect_delay_secs * 2).min(15);
                        continue 'reconnect;
                    }
                }
            }
        };
        let (mut ws_write, mut ws_read) = ws_stream.split();

        emit_sidecar_event(&SidecarEvent::SignalingState {
            connected: true,
            detail: "connected".to_string(),
        });

        let hello = SignalingMessage::Hello {
            device_id: cfg.device_id.clone(),
            device_name: cfg.device_name.clone(),
            platform: PlatformKind::Windows,
            target_kind: Some(TargetKind::PcHost),
            protocol_version: PROTOCOL_VERSION,
            host_ready: true,
            pubkey_b64: Some(identity.public_key_b64.clone()),
            turbo_mode: None,
        };
        if let Ok(text) = hello.to_json() {
            let _ = ws_write.send(WsMessage::Text(text.into())).await;
        }

        loop {
        let now = Instant::now();
        let now_ms = now_unix_ms();

        tokio::select! {
            cmd_opt = cmd_rx.recv() => {
                let Some(cmd) = cmd_opt else {
                    should_exit_permanently = true;
                    break;
                };
                match cmd {
                    SidecarCommand::Shutdown => {
                        should_exit_permanently = true;
                        break;
                    }
                    SidecarCommand::HostDecision { session_id, accepted, granted_mode, reason } => {
                        let msg = SignalingMessage::HostDecision {
                            session_id: session_id.clone(),
                            accepted,
                            reason: reason.clone(),
                            granted_mode,
                        };
                        if let Ok(text) = msg.to_json() {
                            let _ = ws_write.send(WsMessage::Text(text.into())).await;
                        }
                        if !accepted {
                            guard.remove_session(&session_id);
                            if pending_peer.as_ref().map(|p| p.0.as_str()) == Some(session_id.as_str()) {
                                pending_peer = None;
                            }
                        } else if let Some((pid, pname, pmode)) = pending_peer.as_mut() {
                            if pid == &session_id {
                                *pmode = granted_mode.unwrap_or(*pmode);
                                emit_sidecar_event(&SidecarEvent::SessionState {
                                    session_id: Some(session_id),
                                    state: "negotiating".to_string(),
                                    peer_name: Some(pname.clone()),
                                    mode: Some(*pmode),
                                    reason: None,
                                });
                            }
                        }
                    }
                    SidecarCommand::KickSession { session_id, reason } => {
                        let msg = SignalingMessage::SessionKick {
                            session_id: session_id.clone(),
                            reason: reason.clone(),
                        };
                        if let Ok(text) = msg.to_json() {
                            let _ = ws_write.send(WsMessage::Text(text.into())).await;
                        }
                        guard.remove_session(&session_id);
                        if active_session.as_ref().map(|s| s.session_id.as_str()) == Some(session_id.as_str()) {
                            active_session = None;
                            emit_sidecar_event(&SidecarEvent::SessionState {
                                session_id: None,
                                state: "idle".to_string(),
                                peer_name: None,
                                mode: None,
                                reason,
                            });
                        }
                    }
                    SidecarCommand::SelectMonitor { monitor_id } => {
                        if let Some(sess) = &mut active_session {
                            sess.pipeline.select_monitor(&monitor_id);
                        }
                    }
                    SidecarCommand::PrivacyPause { paused } => {
                        if let Some(sess) = &mut active_session {
                            sess.privacy_paused = paused;
                            sess.pipeline.set_active(!paused && sess.dtls_connected);
                            if paused {
                                sess.injector.release_all_inputs(now_ms);
                            } else {
                                sess.pipeline.request_idr();
                            }
                        }
                    }
                    SidecarCommand::UpdateAudioMute { muted } => {
                        if let Some(sess) = &mut active_session {
                            if let Some(audio) = &mut sess.audio {
                                audio.set_mute_local_speaker(muted);
                            }
                        }
                    }
                    SidecarCommand::RequestIdr => {
                        if let Some(sess) = &mut active_session {
                            sess.pipeline.request_idr();
                        }
                    }
                }
            }

            ws_opt = ws_read.next() => {
                let Some(ws_res) = ws_opt else {
                    break;
                };
                let msg = match ws_res {
                    Ok(m) => m,
                    Err(e) => {
                        emit_sidecar_event(&SidecarEvent::Error {
                            message: format!("Signaling read error: {e}"),
                        });
                        break;
                    }
                };
                if let WsMessage::Text(text) = msg {
                    if let Ok(val) = serde_json::from_str::<serde_json::Value>(&text) {
                        let raw_type = val
                            .get("type")
                            .and_then(|v| v.as_str())
                            .unwrap_or("")
                            .to_ascii_lowercase();
                        match raw_type.as_str() {
                            "ping" => {
                                let pong = serde_json::json!({ "type": "pong", "ts": now_ms / 1000 });
                                let _ = ws_write.send(WsMessage::Text(pong.to_string().into())).await;
                                continue;
                            }
                            "pong" | "welcome" | "devices_update" => continue,
                            "host_confirm_request" => {
                                let sid = val
                                    .get("session_id")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("")
                                    .to_string();
                                let client_device_id = val
                                    .get("client_device_id")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("")
                                    .to_string();
                                let client_name = val
                                    .get("client_name")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("Guest")
                                    .to_string();
                                let mode = if val
                                    .get("mode")
                                    .and_then(|v| v.as_str())
                                    .map(|m| m.eq_ignore_ascii_case("control"))
                                    .unwrap_or(false)
                                {
                                    PermissionMode::Control
                                } else {
                                    PermissionMode::ViewOnly
                                };
                                if !sid.is_empty() {
                                    if let Err(err) = guard.register_session(&sid, &cfg.device_id, &client_device_id) {
                                        let reply = SignalingMessage::Error {
                                            code: "self_mirror_blocked".to_string(),
                                            message: err.to_string(),
                                            session_id: Some(sid),
                                        };
                                        if let Ok(j) = reply.to_json() {
                                            let _ = ws_write.send(WsMessage::Text(j.into())).await;
                                        }
                                    } else {
                                        pending_peer = Some((sid.clone(), client_name.clone(), mode));
                                        emit_sidecar_event(&SidecarEvent::HostConfirmRequest {
                                            session_id: sid,
                                            client_device_id,
                                            client_name,
                                            mode,
                                        });
                                    }
                                }
                                continue;
                            }
                            "session_request" => {
                                let state_val = val
                                    .get("state")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("")
                                    .to_ascii_lowercase();
                                if state_val == "negotiating" {
                                    let sid = val
                                        .get("session_id")
                                        .and_then(|v| v.as_str())
                                        .unwrap_or("")
                                        .to_string();
                                    let host_device_id = val
                                        .get("host_device_id")
                                        .and_then(|v| v.as_str())
                                        .unwrap_or(&cfg.device_id)
                                        .to_string();
                                    let client_device_id = val
                                        .get("client_device_id")
                                        .and_then(|v| v.as_str())
                                        .unwrap_or("")
                                        .to_string();
                                    let client_name = val
                                        .get("client_name")
                                        .and_then(|v| v.as_str())
                                        .unwrap_or("Client")
                                        .to_string();
                                    let mode = if val
                                        .get("mode")
                                        .and_then(|v| v.as_str())
                                        .map(|m| m.eq_ignore_ascii_case("control"))
                                        .unwrap_or(false)
                                    {
                                        PermissionMode::Control
                                    } else {
                                        PermissionMode::ViewOnly
                                    };
                                    if !sid.is_empty() {
                                        if let Err(err) = guard.register_session(&sid, &host_device_id, &client_device_id) {
                                            let reply = SignalingMessage::Error {
                                                code: "self_mirror_blocked".to_string(),
                                                message: err.to_string(),
                                                session_id: Some(sid),
                                            };
                                            if let Ok(j) = reply.to_json() {
                                                let _ = ws_write.send(WsMessage::Text(j.into())).await;
                                            }
                                        } else {
                                            pending_peer = Some((sid.clone(), client_name.clone(), mode));
                                            emit_sidecar_event(&SidecarEvent::SessionState {
                                                session_id: Some(sid),
                                                state: "negotiating".to_string(),
                                                peer_name: Some(client_name),
                                                mode: Some(mode),
                                                reason: None,
                                            });
                                        }
                                    }
                                    continue;
                                }
                            }
                            "error" => {
                                let msg_txt = val
                                    .get("message")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("Signaling error")
                                    .to_string();
                                emit_sidecar_event(&SidecarEvent::Error { message: msg_txt });
                                continue;
                            }
                            _ => {}
                        }
                    }
                    if let Ok(sig) = SignalingMessage::from_json(&text) {
                        match sig {
                            SignalingMessage::SessionRequest {
                                session_id,
                                host_device_id,
                                client_device_id,
                                client_name,
                                mode,
                                ..
                            } => {
                                let sid = session_id.unwrap_or_else(|| format!("sess-{now_ms}"));
                                if let Err(err) = guard.register_session(&sid, &host_device_id, &client_device_id) {
                                    let reply = SignalingMessage::Error {
                                        code: "self_mirror_blocked".to_string(),
                                        message: err.to_string(),
                                        session_id: Some(sid),
                                    };
                                    if let Ok(j) = reply.to_json() {
                                        let _ = ws_write.send(WsMessage::Text(j.into())).await;
                                    }
                                } else {
                                    pending_peer = Some((sid.clone(), client_name.clone(), mode));
                                    emit_sidecar_event(&SidecarEvent::HostConfirmRequest {
                                        session_id: sid,
                                        client_device_id,
                                        client_name,
                                        mode,
                                    });
                                }
                            }
                            SignalingMessage::SdpOffer { session_id, sdp } => {
                                if let Some(mut old) = active_session.take() {
                                    let old_sid = old.session_id.clone();
                                    old.shutdown_cleanly();
                                    guard.remove_session(&old_sid);
                                    pending_ice_candidates.remove(&old_sid);
                                }
                                let fresh_ice = fetch_ice_servers(&cfg.http_base_url, &cfg.bearer_token).await;
                                if !fresh_ice.is_empty() {
                                    ice_servers = fresh_ice;
                                }
                                let (peer_name, mode) = pending_peer
                                    .as_ref()
                                    .filter(|p| p.0 == session_id)
                                    .map(|p| (p.1.clone(), p.2))
                                    .unwrap_or_else(|| ("Client".to_string(), PermissionMode::Control));
                                match create_webrtc_session_from_offer(
                                    &cfg,
                                    session_id.clone(),
                                    peer_name.clone(),
                                    mode,
                                    &sdp,
                                    &ice_servers,
                                ).await {
                                    Ok((mut sess, answer_sdp)) => {
                                        let reply = SignalingMessage::SdpAnswer {
                                            session_id: session_id.clone(),
                                            sdp: answer_sdp,
                                        };
                                        if let Ok(j) = reply.to_json() {
                                            let _ = ws_write.send(WsMessage::Text(j.into())).await;
                                        }
                                        let ml = SignalingMessage::MonitorList {
                                            session_id: session_id.clone(),
                                            monitors: sess.monitors.clone(),
                                        };
                                        if let Ok(j) = ml.to_json() {
                                            let _ = ws_write.send(WsMessage::Text(j.into())).await;
                                        }
                                        if let Some(queued) = pending_ice_candidates.remove(&session_id) {
                                            for cand_str in queued {
                                                if let Some(ip) = extract_relay_candidate_ip(&cand_str) {
                                                    sess.remote_relay_ips.insert(ip);
                                                }
                                                if let Ok(cand) = Candidate::from_sdp_string(&cand_str) {
                                                    sess.rtc.add_remote_candidate(cand);
                                                }
                                            }
                                        }
                                        let _ = sess.rtc.handle_input(Input::Timeout(Instant::now()));
                                        let _ = sess.drain_rtc_outputs(&cfg).await;
                                        active_session = Some(sess);
                                        emit_sidecar_event(&SidecarEvent::SessionState {
                                            session_id: Some(session_id),
                                            state: "connecting".to_string(),
                                            peer_name: Some(peer_name),
                                            mode: Some(mode),
                                            reason: None,
                                        });
                                    }
                                    Err(err) => {
                                        let err_reply = SignalingMessage::Error {
                                            code: "host_init_failed".to_string(),
                                            message: err.clone(),
                                            session_id: Some(session_id.clone()),
                                        };
                                        if let Ok(j) = err_reply.to_json() {
                                            let _ = ws_write.send(WsMessage::Text(j.into())).await;
                                        }
                                        emit_sidecar_event(&SidecarEvent::Error { message: err });
                                    }
                                }
                            }
                            SignalingMessage::IceCandidate { session_id, candidate, .. } => {
                                if let Some(sess) = &mut active_session {
                                    if sess.session_id == session_id {
                                        if let Some(ip) = extract_relay_candidate_ip(&candidate) {
                                            sess.remote_relay_ips.insert(ip);
                                        }
                                        if let Ok(cand) = Candidate::from_sdp_string(&candidate) {
                                            sess.rtc.add_remote_candidate(cand);
                                            let _ = sess.drain_rtc_outputs(&cfg).await;
                                        }
                                    }
                                } else {
                                    pending_ice_candidates
                                        .entry(session_id)
                                        .or_default()
                                        .push(candidate);
                                }
                            }
                            SignalingMessage::IceRestart { session_id, reason } => {
                                let matches_active = active_session
                                    .as_ref()
                                    .map(|s| s.session_id.as_str())
                                    == Some(session_id.as_str());
                                if matches_active {
                                    if let Some(sess) = &mut active_session {
                                        sess.injector.release_all_inputs(now_ms);
                                        sess.needs_idr_resend = true;
                                        sess.pipeline.request_idr();
                                    }
                                    let fresh_ice = fetch_ice_servers(&cfg.http_base_url, &cfg.bearer_token).await;
                                    if !fresh_ice.is_empty() {
                                        ice_servers = fresh_ice;
                                    }
                                    if let Some(sess) = &active_session {
                                        emit_sidecar_event(&SidecarEvent::SessionState {
                                            session_id: Some(session_id),
                                            state: "recovering".to_string(),
                                            peer_name: Some(sess.peer_name.clone()),
                                            mode: Some(sess.mode),
                                            reason: reason.or_else(|| Some("ice_restart".to_string())),
                                        });
                                    }
                                }
                            }
                            SignalingMessage::MonitorSelect { session_id, monitor_id } => {
                                if let Some(sess) = &mut active_session {
                                    if sess.session_id == session_id {
                                        sess.pipeline.select_monitor(&monitor_id);
                                    }
                                }
                            }
                            SignalingMessage::QualitySelect { session_id, preset } => {
                                if let Some(sess) = &mut active_session {
                                    if sess.session_id == session_id {
                                        let cap = match preset.to_ascii_lowercase().as_str() {
                                            "720p60" => 6_000,
                                            "1080p60" => 14_000,
                                            "1440p60" => 25_000,
                                            _ => cfg.max_bitrate_kbps.max(800),
                                        };
                                        sess.quality_cap_kbps = cap;
                                        let clamped = sess.bitrate.set_max_cap_kbps(cap);
                                        sess.pipeline.set_bitrate_kbps(clamped);
                                        sess.needs_idr_resend = true;
                                        sess.pipeline.request_idr();
                                    }
                                }
                            }
                            SignalingMessage::PrivacyPause { session_id, paused } => {
                                if let Some(sess) = &mut active_session {
                                    if sess.session_id == session_id {
                                        sess.privacy_paused = paused;
                                        sess.pipeline.set_active(!paused && sess.dtls_connected);
                                        if paused {
                                            sess.injector.release_all_inputs(now_ms);
                                        } else {
                                            sess.pipeline.request_idr();
                                        }
                                    }
                                }
                            }
                            SignalingMessage::SessionKick { session_id, reason } => {
                                guard.remove_session(&session_id);
                                pending_ice_candidates.remove(&session_id);
                                if pending_peer.as_ref().map(|p| p.0.as_str()) == Some(session_id.as_str()) {
                                    pending_peer = None;
                                }
                                if active_session.as_ref().map(|s| s.session_id.as_str()) == Some(session_id.as_str()) {
                                    active_session = None;
                                    emit_sidecar_event(&SidecarEvent::SessionState {
                                        session_id: None,
                                        state: "idle".to_string(),
                                        peer_name: None,
                                        mode: None,
                                        reason,
                                    });
                                }
                            }
                            SignalingMessage::SessionRevoked { session_id, reason } => {
                                if let Some(sid) = session_id.filter(|s| !s.is_empty()) {
                                    guard.remove_session(&sid);
                                    pending_ice_candidates.remove(&sid);
                                    if pending_peer.as_ref().map(|p| p.0.as_str()) == Some(sid.as_str()) {
                                        pending_peer = None;
                                    }
                                    if active_session.as_ref().map(|s| s.session_id.as_str()) == Some(sid.as_str()) {
                                        active_session = None;
                                        emit_sidecar_event(&SidecarEvent::SessionState {
                                            session_id: None,
                                            state: "idle".to_string(),
                                            peer_name: None,
                                            mode: None,
                                            reason: Some(reason),
                                        });
                                    }
                                } else {
                                    active_session = None;
                                    pending_peer = None;
                                    pending_ice_candidates.clear();
                                    emit_sidecar_event(&SidecarEvent::SessionState {
                                        session_id: None,
                                        state: "revoked".to_string(),
                                        peer_name: None,
                                        mode: None,
                                        reason: Some(reason),
                                    });
                                    should_exit_permanently = true;
                                    break;
                                }
                            }
                            _ => {}
                        }
                    }
                } else if matches!(msg, WsMessage::Close(_)) {
                    break;
                }
            }

            _ = async {
                match &active_session {
                    Some(sess) => {
                        let now_std = Instant::now();
                        let target = sess.next_deadline.clamp(
                            now_std + Duration::from_millis(1),
                            now_std + Duration::from_millis(500),
                        );
                        tokio::time::sleep_until(tokio::time::Instant::from_std(target)).await;
                    }
                    None => std::future::pending().await,
                }
            }, if active_session.is_some() => {
                if let Some(sess) = &mut active_session {
                    let _ = sess.drain_rtc_outputs(&cfg).await;
                }
            }

            _ = async {
                match &active_session {
                    Some(sess) => sess.pipeline.notify.notified().await,
                    None => std::future::pending().await,
                }
            }, if active_session.is_some() => {
                if let Some(sess) = &mut active_session {
                    if let Some(ml) = sess.drain_pipeline_events() {
                        if let Ok(j) = ml.to_json() {
                            let _ = ws_write.send(WsMessage::Text(j.into())).await;
                        }
                    }
                    sess.drain_pipeline_outputs(&cfg).await;
                }
            }

            _ = media_tick.tick(), if active_session.is_some() => {
                if let Some(sess) = &mut active_session {
                    let tick_now_ms = now_unix_ms();
                    // Enforce 300ms dead-man switch even when no input packets arrive.
                    let _ = sess.injector.poll_dead_man(tick_now_ms);

                    if let Some(ml) = sess.drain_pipeline_events() {
                        if let Ok(j) = ml.to_json() {
                            let _ = ws_write.send(WsMessage::Text(j.into())).await;
                        }
                    }

                    let _ = sess.drain_rtc_outputs(&cfg).await;

                    if sess.dtls_connected && !sess.privacy_paused {
                        sess.drain_pipeline_outputs(&cfg).await;

                        if let Some(audio) = &mut sess.audio {
                            if let Ok(pkts) = audio.poll_packets() {
                                if let (Some(mid), Some(pt)) = (sess.audio_mid, sess.audio_pt) {
                                    for pkt in pkts {
                                        if let Some(writer) = sess.rtc.writer(mid) {
                                            let media_time = MediaTime::new(pkt.pts_48khz, Frequency::FORTY_EIGHT_KHZ);
                                            let _ = writer.write(pt, Instant::now(), media_time, pkt.data);
                                        }
                                    }
                                    let _ = sess.drain_rtc_outputs(&cfg).await;
                                }
                            }
                        }
                    }

                    if tick_now_ms.saturating_sub(sess.last_stats_emit_ms) >= STATS_INTERVAL_MS {
                        sess.emit_telemetry_snapshot(tick_now_ms);
                    }
                    let _ = sess.started_at.elapsed();
                }
            }

            udp_res = async {
                match &active_session {
                    Some(sess) => sess.udp.recv_from(&mut udp_buf).await,
                    None => std::future::pending().await,
                }
            } => {
                if let (Ok((n, src)), Some(sess)) = (udp_res, &mut active_session) {
                    let rx_now = Instant::now();
                    sess.feed_udp_packet(&udp_buf[..n], src, rx_now);
                    for _ in 0..64 {
                        match sess.udp.try_recv_from(&mut udp_buf) {
                            Ok((more_n, more_src)) => {
                                sess.feed_udp_packet(&udp_buf[..more_n], more_src, rx_now);
                            }
                            Err(_) => break,
                        }
                    }
                    let _ = sess.drain_rtc_outputs(&cfg).await;
                }
            }
        }
        } // end inner select loop

        if !should_exit_permanently {
            if let Some(mut old) = active_session.take() {
                let old_sid = old.session_id.clone();
                old.shutdown_cleanly();
                guard.remove_session(&old_sid);
                emit_sidecar_event(&SidecarEvent::SessionState {
                    session_id: None,
                    state: "idle".to_string(),
                    peer_name: None,
                    mode: None,
                    reason: Some("signaling_disconnected".to_string()),
                });
            }
            if let Some((pid, _, _)) = pending_peer.take() {
                guard.remove_session(&pid);
            }
            pending_ice_candidates.clear();
            emit_sidecar_event(&SidecarEvent::SignalingState {
                connected: false,
                detail: format!("reconnecting:{reconnect_delay_secs}s"),
            });
            tokio::select! {
                cmd_opt = cmd_rx.recv() => {
                    match cmd_opt {
                        None | Some(SidecarCommand::Shutdown) => break 'reconnect,
                        Some(_) => {}
                    }
                }
                _ = tokio::time::sleep(Duration::from_secs(reconnect_delay_secs)) => {
                    reconnect_delay_secs = (reconnect_delay_secs * 2).min(15);
                }
            }
        }
    } // end 'reconnect loop

    if let Some(mut sess) = active_session.take() {
        sess.shutdown_cleanly();
    }
    emit_sidecar_event(&SidecarEvent::SignalingState {
        connected: false,
        detail: "stopped".to_string(),
    });
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn route_tier_classifies_lan_zerotier_p2p_and_relay() {
        let lan_a: IpAddr = "192.168.50.10".parse().unwrap();
        let lan_b: IpAddr = "192.168.50.42".parse().unwrap();
        let zt_a: IpAddr = "100.64.10.5".parse().unwrap();
        let wan_b: IpAddr = "198.51.100.20".parse().unwrap();
        let other_priv: IpAddr = "10.200.0.5".parse().unwrap();

        assert_eq!(classify_route_tier(lan_a, lan_b, false), RouteTier::Lan);
        assert_eq!(classify_route_tier(lan_a, lan_b, true), RouteTier::Relay);
        assert_eq!(classify_route_tier(zt_a, wan_b, false), RouteTier::P2p);
        assert_eq!(classify_route_tier(lan_a, other_priv, false), RouteTier::P2p);
    }

    #[test]
    fn stun_xor_mapped_addr_round_trip() {
        let tx_id = [1u8, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
        let req = build_stun_binding_request(tx_id);
        assert_eq!(req.len(), 20);
        assert_eq!(&req[8..20], &tx_id);

        let target_ip: Ipv4Addr = "192.0.2.10".parse().unwrap();
        let target_port: u16 = 51820;
        let mut resp = Vec::with_capacity(32);
        resp.extend_from_slice(&STUN_BINDING_RESPONSE.to_be_bytes());
        resp.extend_from_slice(&12u16.to_be_bytes());
        resp.extend_from_slice(&STUN_MAGIC_COOKIE.to_be_bytes());
        resp.extend_from_slice(&tx_id);
        resp.extend_from_slice(&STUN_ATTR_XOR_MAPPED_ADDRESS.to_be_bytes());
        resp.extend_from_slice(&8u16.to_be_bytes());
        resp.push(0);
        resp.push(0x01); // IPv4
        let xport = target_port ^ ((STUN_MAGIC_COOKIE >> 16) as u16);
        resp.extend_from_slice(&xport.to_be_bytes());
        let xip = u32::from(target_ip) ^ STUN_MAGIC_COOKIE;
        resp.extend_from_slice(&xip.to_be_bytes());

        let parsed = parse_stun_xor_mapped_addr(&resp, &tx_id).expect("parsed stun addr");
        assert_eq!(parsed, SocketAddr::new(IpAddr::V4(target_ip), target_port));
    }

    #[test]
    fn mtu_budget_caps_at_1200_bytes() {
        assert_eq!(enforce_mtu_budget(600), 600);
        assert_eq!(enforce_mtu_budget(1200), 1200);
        assert_eq!(enforce_mtu_budget(1500), 1200);
    }

    #[test]
    fn host_identity_generates_valid_base64_ed25519_keypair() {
        let id = HostIdentity::generate_new();
        assert_eq!(BASE64_STD.decode(&id.private_key_b64).unwrap().len(), 32);
        assert_eq!(BASE64_STD.decode(&id.public_key_b64).unwrap().len(), 32);
    }

    #[test]
    fn extract_relay_candidate_ip_detects_turn_relay_only() {
        let relay = "a=candidate:1 1 udp 16777215 203.0.113.50 55123 typ relay raddr 192.168.1.5 rport 5000";
        let host = "a=candidate:2 1 udp 2122260223 192.168.1.5 5000 typ host";
        assert_eq!(
            extract_relay_candidate_ip(relay),
            Some("203.0.113.50".parse().unwrap())
        );
        assert_eq!(extract_relay_candidate_ip(host), None);
    }

    #[test]
    fn capture_deadline_paces_200hz_144hz_60hz_and_59hz_cleanly() {
        let base = Instant::now();
        let period_60 = Duration::from_micros(1_000_000 / 60);
        let lead = Duration::from_micros(1_500);

        // 200 Hz (5 ms frame arrival) -> prev_due + 16.666 ms keeps locked 60 fps cadence.
        let due_200 = advance_capture_deadline(base + Duration::from_millis(5), base, period_60, lead);
        assert_eq!(due_200, base + period_60);

        // 144 Hz (6.94 ms arrival) -> still paces to ~60 fps.
        let due_144 = advance_capture_deadline(base + Duration::from_micros(6_944), base, period_60, lead);
        assert_eq!(due_144, base + period_60);

        // 60 Hz arriving right on boundary -> resync ahead of next VSync by vsync_lead.
        let on_boundary = base + period_60;
        let due_60 = advance_capture_deadline(on_boundary, base, period_60, lead);
        assert_eq!(due_60, on_boundary + period_60 - lead);

        // 59/60 Hz waking slightly late after idle (5 s) -> wakes vsync_lead before next VSync.
        let late = base + Duration::from_secs(5);
        let due_idle = advance_capture_deadline(late, base, period_60, lead);
        assert_eq!(due_idle, late + period_60 - lead);
    }

    #[test]
    fn video_egress_loss_filter_ignores_audio_and_clears_stale_loss_after_grace_ticks() {
        assert_eq!(update_video_loss_pct(0.0, 0, Some(0.05)), (5.0, 0));
        assert_eq!(update_video_loss_pct(5.0, 0, Some(1.5)), (100.0, 0));
        assert_eq!(update_video_loss_pct(5.0, 0, None), (5.0, 1));
        assert_eq!(update_video_loss_pct(5.0, 1, None), (5.0, 2));
        assert_eq!(update_video_loss_pct(5.0, 2, None), (0.0, 0));
        assert_eq!(update_video_loss_pct(5.0, 2, Some(0.0)), (0.0, 0));
    }
}
