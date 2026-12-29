pub const PROTOCOL_VERSION: u8 = 1;

pub mod input;
pub mod security;
pub mod signaling;
pub mod telemetry;

pub use input::{
    clamp_norm_f32, clamp_rel_delta, clamp_scroll_delta, sanitize_unicode_text, AndroidNavAction,
    DeadManWatchdog, InputCodecError, InputEvent, InputPacket, MouseButton, TouchAction,
    DEFAULT_DEAD_MAN_TIMEOUT_MS, INPUT_PACKET_VERSION, MAX_REL_DELTA, MAX_SCROLL_DELTA,
    MAX_UNICODE_TEXT_BYTES,
};
pub use security::{
    normalize_pin, validate_pin, PermissionMode, SecurityError, SelfMirrorGuard,
    TrustedDeviceClaim, PIN_ALPHABET, PIN_MAX_LEN, PIN_MIN_LEN,
};
pub use signaling::{
    IceServerEntry, MonitorInfo, PlatformKind, SignalingMessage, StreamTargetInfo, TargetKind,
};
pub use telemetry::{RouteTier, StreamStatsSnapshot};
