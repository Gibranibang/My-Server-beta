use std::collections::HashMap;

use serde::{Deserialize, Serialize};
use thiserror::Error;

pub const PIN_ALPHABET: &str = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ";
pub const PIN_MIN_LEN: usize = 6;
pub const PIN_MAX_LEN: usize = 8;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PermissionMode {
    ViewOnly,
    Control,
}

#[derive(Debug, Error, Clone, PartialEq, Eq)]
pub enum SecurityError {
    #[error("PIN length must be between 6 and 8 characters")]
    InvalidPinLength,
    #[error("PIN contains disallowed character: {0}")]
    InvalidPinChar(char),
    #[error("invalid trusted device claim: {0}")]
    InvalidClaim(&'static str),
    #[error("cannot stream a device to itself")]
    SameDeviceLoop,
    #[error("reverse mirror loop is already active between these devices")]
    ReverseMirrorLoopActive,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TrustedDeviceClaim {
    pub owner_user_id: i64,
    pub host_device_id: String,
    pub client_device_id: String,
    pub client_name: String,
    pub client_pubkey_b64: String,
    pub host_pubkey_b64: String,
    pub issued_at: u64,
}

impl TrustedDeviceClaim {
    pub fn validate(&self) -> Result<(), SecurityError> {
        if self.owner_user_id <= 0 {
            return Err(SecurityError::InvalidClaim("owner_user_id must be positive"));
        }
        if self.host_device_id.trim().is_empty() {
            return Err(SecurityError::InvalidClaim("host_device_id must not be empty"));
        }
        if self.client_device_id.trim().is_empty() {
            return Err(SecurityError::InvalidClaim("client_device_id must not be empty"));
        }
        if self.host_device_id == self.client_device_id {
            return Err(SecurityError::SameDeviceLoop);
        }
        if self.client_pubkey_b64.trim().is_empty() {
            return Err(SecurityError::InvalidClaim("client_pubkey_b64 must not be empty"));
        }
        if self.host_pubkey_b64.trim().is_empty() {
            return Err(SecurityError::InvalidClaim("host_pubkey_b64 must not be empty"));
        }
        if self.issued_at == 0 {
            return Err(SecurityError::InvalidClaim("issued_at must be non-zero"));
        }
        Ok(())
    }
}

pub fn normalize_pin(raw: &str) -> String {
    raw.chars()
        .filter(|c| !c.is_whitespace() && *c != '-')
        .flat_map(|c| c.to_uppercase())
        .collect()
}

pub fn validate_pin(raw: &str) -> Result<String, SecurityError> {
    let normalized = normalize_pin(raw);
    let len = normalized.chars().count();
    if !(PIN_MIN_LEN..=PIN_MAX_LEN).contains(&len) {
        return Err(SecurityError::InvalidPinLength);
    }
    for ch in normalized.chars() {
        if !PIN_ALPHABET.contains(ch) {
            return Err(SecurityError::InvalidPinChar(ch));
        }
    }
    Ok(normalized)
}

#[derive(Debug, Default, Clone)]
pub struct SelfMirrorGuard {
    active_sessions: HashMap<String, (String, String)>,
}

impl SelfMirrorGuard {
    pub fn new() -> Self {
        Self {
            active_sessions: HashMap::new(),
        }
    }

    pub fn can_start(&self, host_device_id: &str, client_device_id: &str) -> Result<(), SecurityError> {
        let host = host_device_id.trim();
        let client = client_device_id.trim();
        if host.is_empty() || client.is_empty() || host == client {
            return Err(SecurityError::SameDeviceLoop);
        }
        for (active_host, active_client) in self.active_sessions.values() {
            if active_host == client && active_client == host {
                return Err(SecurityError::ReverseMirrorLoopActive);
            }
        }
        Ok(())
    }

    pub fn register_session(
        &mut self,
        session_id: impl Into<String>,
        host_device_id: impl Into<String>,
        client_device_id: impl Into<String>,
    ) -> Result<(), SecurityError> {
        let host = host_device_id.into();
        let client = client_device_id.into();
        self.can_start(&host, &client)?;
        self.active_sessions.insert(session_id.into(), (host, client));
        Ok(())
    }

    pub fn remove_session(&mut self, session_id: &str) -> bool {
        self.active_sessions.remove(session_id).is_some()
    }

    pub fn remove_device(&mut self, device_id: &str) -> usize {
        let target = device_id.trim();
        let before = self.active_sessions.len();
        self.active_sessions
            .retain(|_, (host, client)| host != target && client != target);
        before.saturating_sub(self.active_sessions.len())
    }

    pub fn active_count(&self) -> usize {
        self.active_sessions.len()
    }
}
