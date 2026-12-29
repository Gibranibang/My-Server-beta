//! WebRTC (`str0m`) host session loop, multi-NIC ICE/STUN discovery, signaling WS client,
//! Ed25519 host identity, and NDJSON control channel between `myserver-screen.exe` and
//! `screen_supervisor.rs`.
//!
//! Network tiers supported (strictly no third-party mesh daemons outside ZeroTier):
//! - `RouteTier::Lan`: direct private LAN UDP
//! - `RouteTier::P2p`: ZeroTier / STUN server-reflexive WAN P2P
//! - `RouteTier::Relay`: optional TURN relay fallback

use super::audio_wasapi::{AudioConfig, WasapiLoopbackCapture};
use super::capture_dxgi::{CaptureConfig, CaptureEvent, CapturedFrame, DesktopCapturer};
use super::encode_mft::{BitrateController, EncoderConfig, MftH264Encoder};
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
use std::collections::HashMap;
use std::net::{IpAddr, Ipv4Addr, SocketAddr, UdpSocket};
use std::path::PathBuf;
use std::sync::Arc;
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

struct ActiveWebRtcSession {
    session_id: String,
    peer_name: String,
    mode: PermissionMode,
    rtc: Rtc,
    udp: TokioUdpSocket,
    local_candidate_addrs: Vec<SocketAddr>,
    video_mid: Option<Mid>,
    audio_mid: Option<Mid>,
    video_pt: Option<Pt>,
    audio_pt: Option<Pt>,
    input_channel: Option<ChannelId>,
    telemetry_channel: Option<ChannelId>,
    capturer: DesktopCapturer,
    encoder: MftH264Encoder,
    audio: Option<WasapiLoopbackCapture>,
    injector: Win32InputInjector,
    bitrate: BitrateController,
    quality_cap_kbps: u32,
    route_tier: RouteTier,
    connected: bool,
    dtls_connected: bool,
    privacy_paused: bool,
    last_frame: Option<CapturedFrame>,
    has_sent_keyframe: bool,
    needs_idr_resend: bool,
    last_rtt_ms: f32,
    last_jitter_ms: f32,
    last_loss_pct: f32,
    last_capture_ms: f32,
    last_encode_ms: f32,
    frame_counter: u64,
    last_stats_emit_ms: u64,
    started_at: Instant,
    next_deadline: Instant,
}

impl ActiveWebRtcSession {
    fn shutdown_cleanly(&mut self) {
        self.injector.release_all_inputs(now_unix_ms());
        if let Some(audio) = &mut self.audio {
            audio.restore_local_mute();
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
                self.connected = true;
                self.dtls_connected = true;
                self.needs_idr_resend = true;
                let _ = self.encoder.request_idr(now_ms);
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
                    self.needs_idr_resend = true;
                    let _ = self.encoder.request_idr(now_ms);
                    emit_sidecar_event(&SidecarEvent::SessionState {
                        session_id: Some(self.session_id.clone()),
                        state: "streaming".to_string(),
                        peer_name: Some(self.peer_name.clone()),
                        mode: Some(self.mode),
                        reason: None,
                    });
                }
                IceConnectionState::Disconnected => {
                    self.connected = false;
                    self.dtls_connected = false;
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
                let _ = self.encoder.request_idr(now_ms);
            }
            Event::ChannelOpen(cid, label) => {
                if label.eq_ignore_ascii_case("input") {
                    self.input_channel = Some(cid);
                } else if label.eq_ignore_ascii_case("telemetry") || label.eq_ignore_ascii_case("stats") {
                    self.telemetry_channel = Some(cid);
                }
            }
            Event::ChannelData(data) => {
                if Some(data.id) == self.input_channel || data.binary {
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
                self.encoder.set_bitrate_kbps(capped);
            }
            Event::MediaEgressStats(egress) => {
                if let Some(loss) = egress.loss {
                    self.last_loss_pct = (loss * 100.0).clamp(0.0, 100.0);
                }
                if let Some(rtt) = egress.rtt {
                    self.last_rtt_ms = rtt.as_secs_f32() * 1000.0;
                }
            }
            _ => {}
        }
    }

    fn pick_video_pt(&mut self, mid: Mid) -> Option<Pt> {
        let writer = self.rtc.writer(mid)?;
        writer
            .payload_params()
            .find(|p| p.spec().codec == str0m::format::Codec::H264)
            .map(|p| p.pt())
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
            active_codec: format!("H.264/{}", self.encoder.active_vendor().as_str()),
            active_gpu: self.encoder.active_gpu_name().to_string(),
            timestamp_ms: now_ms,
        };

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
    let local_port = udp
        .local_addr()
        .map_err(|e| format!("Failed to inspect UDP local_addr: {e}"))?
        .port();

    let mut rtc = Rtc::builder()
        .set_stats_interval(Some(Duration::from_secs(1)))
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

    let capturer = DesktopCapturer::new(CaptureConfig {
        monitor_id: cfg.monitor_id.clone(),
        target_fps: cfg.target_fps.clamp(15, 120),
        idle_keepalive_ms: 500,
    })
    .map_err(|e| format!("DesktopCapturer init failed: {e}"))?;

    let mon = capturer.active_monitor().clone();
    let vbounds = capturer.virtual_bounds();

    emit_sidecar_event(&SidecarEvent::Monitors {
        monitors: capturer.monitors().to_vec(),
        active_monitor_id: mon.id.clone(),
    });

    let bitrate = BitrateController::for_tier(RouteTier::Lan);
    let init_kbps = bitrate.current_kbps().min(cfg.max_bitrate_kbps.max(800));
    let encoder = MftH264Encoder::new(EncoderConfig {
        width: mon.width,
        height: mon.height,
        fps: cfg.target_fps.clamp(15, 120),
        bitrate_kbps: init_kbps,
        keyframe_cooldown_ms: 250,
    })?;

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
        mon,
        vbounds,
    );

    let session = ActiveWebRtcSession {
        session_id,
        peer_name,
        mode,
        rtc,
        udp,
        local_candidate_addrs,
        video_mid: None,
        audio_mid: None,
        video_pt: None,
        audio_pt: None,
        input_channel: None,
        telemetry_channel: None,
        capturer,
        encoder,
        audio,
        injector,
        bitrate,
        quality_cap_kbps: cfg.max_bitrate_kbps.max(800),
        route_tier: RouteTier::Unknown,
        connected: false,
        dtls_connected: false,
        privacy_paused: false,
        last_frame: None,
        has_sent_keyframe: false,
        needs_idr_resend: true,
        last_rtt_ms: 0.0,
        last_jitter_ms: 0.0,
        last_loss_pct: 0.0,
        last_capture_ms: 0.0,
        last_encode_ms: 0.0,
        frame_counter: 0,
        last_stats_emit_ms: now_unix_ms(),
        started_at: Instant::now(),
        next_deadline: Instant::now() + Duration::from_millis(20),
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

    let initial_monitors = super::capture_dxgi::enumerate_monitors();
    let initial_active = super::capture_dxgi::pick_monitor(&initial_monitors, cfg.monitor_id.as_deref());
    emit_sidecar_event(&SidecarEvent::Monitors {
        monitors: initial_monitors,
        active_monitor_id: initial_active.id,
    });

    let ws_url = build_signaling_ws_url(&cfg)?;
    let ice_servers = fetch_ice_servers(&cfg.http_base_url, &cfg.bearer_token).await;

    let mut guard = SelfMirrorGuard::new();
    let mut active_session: Option<ActiveWebRtcSession> = None;
    let mut pending_peer: Option<(String, String, PermissionMode)> = None;
    let mut pending_ice_candidates: HashMap<String, Vec<String>> = HashMap::new();
    let frame_interval = Duration::from_millis((1000 / cfg.target_fps.clamp(15, 120)) as u64);
    let mut media_tick = tokio::time::interval(frame_interval);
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
                            if let Ok(picked) = sess.capturer.select_monitor(&monitor_id) {
                                let bounds = sess.capturer.virtual_bounds();
                                sess.injector.update_display_geometry(picked.clone(), bounds);
                                if let Ok(rebuilt) = MftH264Encoder::new(EncoderConfig {
                                    width: picked.width,
                                    height: picked.height,
                                    fps: cfg.target_fps.clamp(15, 120),
                                    bitrate_kbps: sess.bitrate.current_kbps().min(sess.quality_cap_kbps),
                                    keyframe_cooldown_ms: 250,
                                }) {
                                    sess.encoder = rebuilt;
                                }
                                sess.last_frame = None;
                                sess.needs_idr_resend = true;
                                let mons = sess.capturer.monitors().to_vec();
                                emit_sidecar_event(&SidecarEvent::Monitors {
                                    monitors: mons.clone(),
                                    active_monitor_id: picked.id,
                                });
                                let ml = SignalingMessage::MonitorList {
                                    session_id: sess.session_id.clone(),
                                    monitors: mons,
                                };
                                if let Ok(j) = ml.to_json() {
                                    let _ = ws_write.send(WsMessage::Text(j.into())).await;
                                }
                            }
                        }
                    }
                    SidecarCommand::PrivacyPause { paused } => {
                        if let Some(sess) = &mut active_session {
                            sess.privacy_paused = paused;
                            if paused {
                                sess.injector.release_all_inputs(now_ms);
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
                            let _ = sess.encoder.request_idr(now_ms);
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
                                            monitors: sess.capturer.monitors().to_vec(),
                                        };
                                        if let Ok(j) = ml.to_json() {
                                            let _ = ws_write.send(WsMessage::Text(j.into())).await;
                                        }
                                        if let Some(queued) = pending_ice_candidates.remove(&session_id) {
                                            for cand_str in queued {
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
                            SignalingMessage::MonitorSelect { session_id, monitor_id } => {
                                if let Some(sess) = &mut active_session {
                                    if sess.session_id == session_id {
                                        if let Ok(picked) = sess.capturer.select_monitor(&monitor_id) {
                                            let bounds = sess.capturer.virtual_bounds();
                                            sess.injector.update_display_geometry(picked.clone(), bounds);
                                            if let Ok(rebuilt) = MftH264Encoder::new(EncoderConfig {
                                                width: picked.width,
                                                height: picked.height,
                                                fps: cfg.target_fps.clamp(15, 120),
                                                bitrate_kbps: sess.bitrate.current_kbps().min(sess.quality_cap_kbps),
                                                keyframe_cooldown_ms: 250,
                                            }) {
                                                sess.encoder = rebuilt;
                                            }
                                            sess.last_frame = None;
                                            sess.needs_idr_resend = true;
                                            let mons = sess.capturer.monitors().to_vec();
                                            emit_sidecar_event(&SidecarEvent::Monitors {
                                                monitors: mons.clone(),
                                                active_monitor_id: picked.id,
                                            });
                                            let ml = SignalingMessage::MonitorList {
                                                session_id: sess.session_id.clone(),
                                                monitors: mons,
                                            };
                                            if let Ok(j) = ml.to_json() {
                                                let _ = ws_write.send(WsMessage::Text(j.into())).await;
                                            }
                                        }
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
                                        sess.encoder.set_bitrate_kbps(sess.bitrate.current_kbps().min(cap));
                                        sess.needs_idr_resend = true;
                                    }
                                }
                            }
                            SignalingMessage::PrivacyPause { session_id, paused } => {
                                if let Some(sess) = &mut active_session {
                                    if sess.session_id == session_id {
                                        sess.privacy_paused = paused;
                                        if paused {
                                            sess.injector.release_all_inputs(now_ms);
                                        }
                                    }
                                }
                            }
                            SignalingMessage::SessionKick { session_id, reason } => {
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
                            SignalingMessage::SessionRevoked { reason, .. } => {
                                active_session = None;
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
                            _ => {}
                        }
                    }
                } else if matches!(msg, WsMessage::Close(_)) {
                    break;
                }
            }

            _ = media_tick.tick(), if active_session.is_some() => {
                if let Some(sess) = &mut active_session {
                    // Enforce 300ms dead-man switch even when no input packets arrive.
                    let _ = sess.injector.poll_dead_man(now_ms);

                    let _ = sess.drain_rtc_outputs(&cfg).await;

                    if sess.dtls_connected && !sess.privacy_paused {
                        if let Ok(ev) = sess.capturer.capture_next(4, now_ms) {
                            match ev {
                                CaptureEvent::Frame(frame) => {
                                    sess.last_capture_ms = frame.capture_ms;
                                    sess.last_frame = Some(frame.clone());
                                    if let Ok(Some(au)) = sess.encoder.encode_bgra(&frame, now_ms) {
                                        sess.last_encode_ms = au.encode_ms;
                                        sess.frame_counter += 1;
                                        if au.is_keyframe {
                                            sess.has_sent_keyframe = true;
                                            sess.needs_idr_resend = false;
                                        }
                                        if let (Some(mid), Some(pt)) = (sess.video_mid, sess.video_pt) {
                                            if let Some(writer) = sess.rtc.writer(mid) {
                                                let media_time = MediaTime::new(au.pts_90khz, Frequency::NINETY_KHZ);
                                                let _ = writer.write(pt, Instant::now(), media_time, au.data);
                                            }
                                            let _ = sess.drain_rtc_outputs(&cfg).await;
                                        }
                                    }
                                }
                                CaptureEvent::IdleKeepalive => {
                                    if !sess.has_sent_keyframe || sess.needs_idr_resend {
                                        if sess.last_frame.is_none() {
                                            if let Ok(gdi_frame) = sess.capturer.capture_one_gdi_fallback(now_ms) {
                                                sess.last_frame = Some(gdi_frame);
                                            }
                                        }
                                        if let Some(cached) = sess.last_frame.clone() {
                                            let _ = sess.encoder.request_idr(now_ms);
                                            if let Ok(Some(au)) = sess.encoder.encode_bgra(&cached, now_ms) {
                                                sess.last_encode_ms = au.encode_ms;
                                                sess.frame_counter += 1;
                                                if au.is_keyframe {
                                                    sess.has_sent_keyframe = true;
                                                    sess.needs_idr_resend = false;
                                                }
                                                if let (Some(mid), Some(pt)) = (sess.video_mid, sess.video_pt) {
                                                    if let Some(writer) = sess.rtc.writer(mid) {
                                                        let media_time = MediaTime::new(au.pts_90khz, Frequency::NINETY_KHZ);
                                                        let _ = writer.write(pt, Instant::now(), media_time, au.data);
                                                    }
                                                    let _ = sess.drain_rtc_outputs(&cfg).await;
                                                }
                                            }
                                        }
                                    }
                                }
                                CaptureEvent::SecureDesktopWarning { active, reason } => {
                                    emit_sidecar_event(&SidecarEvent::SecureDesktopWarning { active, reason });
                                }
                                CaptureEvent::MonitorsChanged(monitors) => {
                                    let active_id = sess.capturer.active_monitor().id.clone();
                                    emit_sidecar_event(&SidecarEvent::Monitors {
                                        monitors: monitors.clone(),
                                        active_monitor_id: active_id,
                                    });
                                    let ml = SignalingMessage::MonitorList {
                                        session_id: sess.session_id.clone(),
                                        monitors,
                                    };
                                    if let Ok(j) = ml.to_json() {
                                        let _ = ws_write.send(WsMessage::Text(j.into())).await;
                                    }
                                }
                                CaptureEvent::NoChange | CaptureEvent::DeviceLostRecovering { .. } => {}
                            }
                        }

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

                    if now_ms.saturating_sub(sess.last_stats_emit_ms) >= STATS_INTERVAL_MS {
                        sess.emit_telemetry_snapshot(now_ms);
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
                    let dst = pick_matching_local_addr(&sess.local_candidate_addrs, src.ip());
                    sess.route_tier = classify_route_tier(dst.ip(), src.ip(), false);
                    if let Ok(receive) = Receive::new(Protocol::Udp, src, dst, &udp_buf[..n]) {
                        let _ = sess.rtc.handle_input(Input::Receive(Instant::now(), receive));
                        let _ = sess.drain_rtc_outputs(&cfg).await;
                    }
                }
            }
        }
        } // end inner select loop

        if !should_exit_permanently {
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
}
