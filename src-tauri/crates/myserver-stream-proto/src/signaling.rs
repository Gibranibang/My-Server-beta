use serde::{Deserialize, Serialize};

use crate::security::PermissionMode;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PlatformKind {
    Windows,
    Android,
    Web,
    Linux,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TargetKind {
    PcHost,
    AndroidHost,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct StreamTargetInfo {
    pub device_id: String,
    pub device_name: String,
    pub platform: PlatformKind,
    pub target_kind: TargetKind,
    pub online: bool,
    pub trusted: bool,
    pub require_pin_every_session: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct MonitorInfo {
    pub id: String,
    pub name: String,
    pub width: u32,
    pub height: u32,
    pub x: i32,
    pub y: i32,
    pub dpi_scale: u16,
    pub is_primary: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct IceServerEntry {
    pub urls: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub username: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub credential: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum SignalingMessage {
    Hello {
        device_id: String,
        device_name: String,
        platform: PlatformKind,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        target_kind: Option<TargetKind>,
        protocol_version: u8,
        host_ready: bool,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pubkey_b64: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        turbo_mode: Option<bool>,
    },
    DevicesUpdate {
        targets: Vec<StreamTargetInfo>,
    },
    PairRequest {
        host_device_id: String,
        client_device_id: String,
        client_name: String,
        client_pubkey_b64: String,
        pin_code: String,
    },
    PairComplete {
        peer_id: i64,
        host_device_id: String,
        client_device_id: String,
        host_pubkey_b64: String,
        client_pubkey_b64: String,
        paired_at: u64,
    },
    GuestPinCreate {
        host_device_id: String,
        mode: PermissionMode,
        ttl_sec: u32,
    },
    GuestPinLookup {
        pin_code: String,
        client_device_id: String,
        client_name: String,
    },
    SessionRequest {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        session_id: Option<String>,
        host_device_id: String,
        client_device_id: String,
        client_name: String,
        mode: PermissionMode,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pin_code: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        guest_ticket: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        client_pubkey_b64: Option<String>,
    },
    HostDecision {
        session_id: String,
        accepted: bool,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        reason: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        granted_mode: Option<PermissionMode>,
    },
    SdpOffer {
        session_id: String,
        sdp: String,
    },
    SdpAnswer {
        session_id: String,
        sdp: String,
    },
    IceCandidate {
        session_id: String,
        candidate: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        sdp_mid: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        sdp_mline_index: Option<u16>,
    },
    IceRestart {
        session_id: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        reason: Option<String>,
    },
    MonitorList {
        session_id: String,
        monitors: Vec<MonitorInfo>,
    },
    MonitorSelect {
        session_id: String,
        monitor_id: String,
    },
    QualitySelect {
        session_id: String,
        preset: String,
    },
    PrivacyPause {
        session_id: String,
        paused: bool,
    },
    SessionKick {
        session_id: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        reason: Option<String>,
    },
    SessionRevoked {
        reason: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        session_id: Option<String>,
    },
    Error {
        code: String,
        message: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        session_id: Option<String>,
    },
}

impl SignalingMessage {
    pub fn to_json(&self) -> Result<String, serde_json::Error> {
        serde_json::to_string(self)
    }

    pub fn from_json(raw: &str) -> Result<Self, serde_json::Error> {
        serde_json::from_str(raw)
    }
}
