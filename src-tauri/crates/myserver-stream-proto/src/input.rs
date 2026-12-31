use thiserror::Error;

pub const INPUT_PACKET_VERSION: u8 = 1;
pub const DEFAULT_DEAD_MAN_TIMEOUT_MS: u64 = 300;
pub const MAX_REL_DELTA: i16 = 2000;
pub const MAX_SCROLL_DELTA: i16 = 1200;
pub const MAX_UNICODE_TEXT_BYTES: usize = 120;

const HEADER_LEN: usize = 6; // version(1) + kind(1) + seq(4)

const KIND_MOVE_REL: u8 = 0x01;
const KIND_MOVE_ABS: u8 = 0x02;
const KIND_MOUSE_BTN: u8 = 0x03;
const KIND_SCROLL: u8 = 0x04;
const KIND_KEY_SCANCODE: u8 = 0x05;
const KIND_UNICODE_TEXT: u8 = 0x06;
const KIND_TOUCH_POINT: u8 = 0x07;
const KIND_ANDROID_NAV: u8 = 0x08;
const KIND_GAMEPAD_STATE: u8 = 0x09;
const KIND_HEARTBEAT: u8 = 0x0A;
const KIND_RELEASE_ALL: u8 = 0x0B;

#[derive(Debug, Error, Clone, PartialEq, Eq)]
pub enum InputCodecError {
    #[error("packet too short: {0} bytes")]
    PacketTooShort(usize),
    #[error("unsupported packet version: {0}")]
    UnsupportedVersion(u8),
    #[error("unknown event kind: {0}")]
    UnknownKind(u8),
    #[error("invalid payload length for kind {kind}: got {got}, expected {expected}")]
    InvalidPayloadLen {
        kind: u8,
        got: usize,
        expected: usize,
    },
    #[error("invalid enum value {value} for {field}")]
    InvalidEnumValue { field: &'static str, value: u8 },
    #[error("unicode text payload is not valid UTF-8")]
    InvalidUtf8,
}

#[repr(u8)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MouseButton {
    Left = 0,
    Right = 1,
    Middle = 2,
    X1 = 3,
    X2 = 4,
}

impl MouseButton {
    fn from_u8(v: u8) -> Result<Self, InputCodecError> {
        match v {
            0 => Ok(Self::Left),
            1 => Ok(Self::Right),
            2 => Ok(Self::Middle),
            3 => Ok(Self::X1),
            4 => Ok(Self::X2),
            _ => Err(InputCodecError::InvalidEnumValue {
                field: "mouse_button",
                value: v,
            }),
        }
    }
}

#[repr(u8)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TouchAction {
    Down = 0,
    Move = 1,
    Up = 2,
    Cancel = 3,
}

impl TouchAction {
    fn from_u8(v: u8) -> Result<Self, InputCodecError> {
        match v {
            0 => Ok(Self::Down),
            1 => Ok(Self::Move),
            2 => Ok(Self::Up),
            3 => Ok(Self::Cancel),
            _ => Err(InputCodecError::InvalidEnumValue {
                field: "touch_action",
                value: v,
            }),
        }
    }
}

#[repr(u8)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AndroidNavAction {
    Back = 0,
    Home = 1,
    Recents = 2,
    VolUp = 3,
    VolDown = 4,
    Power = 5,
    Menu = 6,
    ExpandNotifications = 7,
    ExpandQuickSettings = 8,
    CollapsePanels = 9,
    RotateDevice = 10,
    Mute = 11,
    MediaPlayPause = 12,
}

impl AndroidNavAction {
    fn from_u8(v: u8) -> Result<Self, InputCodecError> {
        match v {
            0 => Ok(Self::Back),
            1 => Ok(Self::Home),
            2 => Ok(Self::Recents),
            3 => Ok(Self::VolUp),
            4 => Ok(Self::VolDown),
            5 => Ok(Self::Power),
            6 => Ok(Self::Menu),
            7 => Ok(Self::ExpandNotifications),
            8 => Ok(Self::ExpandQuickSettings),
            9 => Ok(Self::CollapsePanels),
            10 => Ok(Self::RotateDevice),
            11 => Ok(Self::Mute),
            12 => Ok(Self::MediaPlayPause),
            _ => Err(InputCodecError::InvalidEnumValue {
                field: "android_nav_action",
                value: v,
            }),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum InputEvent {
    MoveRel {
        dx: i16,
        dy: i16,
    },
    MoveAbs {
        x_norm: u16,
        y_norm: u16,
    },
    MouseBtn {
        button: MouseButton,
        pressed: bool,
    },
    Scroll {
        dx: i16,
        dy: i16,
    },
    KeyScancode {
        scancode: u16,
        pressed: bool,
        extended: bool,
    },
    UnicodeText {
        text: String,
    },
    TouchPoint {
        pointer_id: u8,
        action: TouchAction,
        x_norm: u16,
        y_norm: u16,
        pressure: u8,
    },
    AndroidNav {
        action: AndroidNavAction,
    },
    GamepadState {
        controller_id: u8,
        buttons: u16,
        lt: u8,
        rt: u8,
        lx: i16,
        ly: i16,
        rx: i16,
        ry: i16,
    },
    InputHeartbeat,
    ReleaseAll,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct InputPacket {
    pub version: u8,
    pub seq: u32,
    pub event: InputEvent,
}

pub fn clamp_norm_f32(v: f32) -> u16 {
    if v.is_nan() {
        return 0;
    }
    let clamped = v.clamp(0.0, 1.0);
    (clamped * (u16::MAX as f32)).round() as u16
}

pub fn clamp_rel_delta(v: i32) -> i16 {
    v.clamp(-(MAX_REL_DELTA as i32), MAX_REL_DELTA as i32) as i16
}

pub fn clamp_scroll_delta(v: i32) -> i16 {
    v.clamp(-(MAX_SCROLL_DELTA as i32), MAX_SCROLL_DELTA as i32) as i16
}

pub fn sanitize_unicode_text(s: &str) -> String {
    let mut out = String::new();
    for ch in s.chars() {
        let code = ch as u32;
        if code < 0x20 || code == 0x7F {
            continue;
        }
        if out.len() + ch.len_utf8() > MAX_UNICODE_TEXT_BYTES {
            break;
        }
        out.push(ch);
    }
    out
}

impl InputPacket {
    pub fn new(seq: u32, event: InputEvent) -> Self {
        Self {
            version: INPUT_PACKET_VERSION,
            seq,
            event,
        }
    }

    pub fn encode(&self) -> Result<Vec<u8>, InputCodecError> {
        if self.version != INPUT_PACKET_VERSION {
            return Err(InputCodecError::UnsupportedVersion(self.version));
        }

        let mut buf = Vec::with_capacity(24);
        buf.push(self.version);
        buf.push(0); // kind placeholder
        buf.extend_from_slice(&self.seq.to_be_bytes());

        let kind = match &self.event {
            InputEvent::MoveRel { dx, dy } => {
                buf.extend_from_slice(&clamp_rel_delta(*dx as i32).to_be_bytes());
                buf.extend_from_slice(&clamp_rel_delta(*dy as i32).to_be_bytes());
                KIND_MOVE_REL
            }
            InputEvent::MoveAbs { x_norm, y_norm } => {
                buf.extend_from_slice(&x_norm.to_be_bytes());
                buf.extend_from_slice(&y_norm.to_be_bytes());
                KIND_MOVE_ABS
            }
            InputEvent::MouseBtn { button, pressed } => {
                buf.push(*button as u8);
                buf.push(u8::from(*pressed));
                KIND_MOUSE_BTN
            }
            InputEvent::Scroll { dx, dy } => {
                buf.extend_from_slice(&clamp_scroll_delta(*dx as i32).to_be_bytes());
                buf.extend_from_slice(&clamp_scroll_delta(*dy as i32).to_be_bytes());
                KIND_SCROLL
            }
            InputEvent::KeyScancode {
                scancode,
                pressed,
                extended,
            } => {
                buf.extend_from_slice(&scancode.to_be_bytes());
                let mut flags: u8 = 0;
                if *pressed {
                    flags |= 0x01;
                }
                if *extended {
                    flags |= 0x02;
                }
                buf.push(flags);
                KIND_KEY_SCANCODE
            }
            InputEvent::UnicodeText { text } => {
                let sanitized = sanitize_unicode_text(text);
                let bytes = sanitized.as_bytes();
                buf.push(bytes.len() as u8);
                buf.extend_from_slice(bytes);
                KIND_UNICODE_TEXT
            }
            InputEvent::TouchPoint {
                pointer_id,
                action,
                x_norm,
                y_norm,
                pressure,
            } => {
                buf.push(*pointer_id);
                buf.push(*action as u8);
                buf.extend_from_slice(&x_norm.to_be_bytes());
                buf.extend_from_slice(&y_norm.to_be_bytes());
                buf.push(*pressure);
                KIND_TOUCH_POINT
            }
            InputEvent::AndroidNav { action } => {
                buf.push(*action as u8);
                KIND_ANDROID_NAV
            }
            InputEvent::GamepadState {
                controller_id,
                buttons,
                lt,
                rt,
                lx,
                ly,
                rx,
                ry,
            } => {
                buf.push(*controller_id);
                buf.extend_from_slice(&buttons.to_be_bytes());
                buf.push(*lt);
                buf.push(*rt);
                buf.extend_from_slice(&lx.to_be_bytes());
                buf.extend_from_slice(&ly.to_be_bytes());
                buf.extend_from_slice(&rx.to_be_bytes());
                buf.extend_from_slice(&ry.to_be_bytes());
                KIND_GAMEPAD_STATE
            }
            InputEvent::InputHeartbeat => KIND_HEARTBEAT,
            InputEvent::ReleaseAll => KIND_RELEASE_ALL,
        };

        buf[1] = kind;
        Ok(buf)
    }

    pub fn decode(bytes: &[u8]) -> Result<Self, InputCodecError> {
        if bytes.len() < HEADER_LEN {
            return Err(InputCodecError::PacketTooShort(bytes.len()));
        }
        let version = bytes[0];
        if version != INPUT_PACKET_VERSION {
            return Err(InputCodecError::UnsupportedVersion(version));
        }
        let kind = bytes[1];
        let seq = u32::from_be_bytes([bytes[2], bytes[3], bytes[4], bytes[5]]);
        let payload = &bytes[HEADER_LEN..];

        let expect_len = |expected: usize| -> Result<(), InputCodecError> {
            if payload.len() != expected {
                return Err(InputCodecError::InvalidPayloadLen {
                    kind,
                    got: payload.len(),
                    expected,
                });
            }
            Ok(())
        };

        let event = match kind {
            KIND_MOVE_REL => {
                expect_len(4)?;
                let dx = clamp_rel_delta(i16::from_be_bytes([payload[0], payload[1]]) as i32);
                let dy = clamp_rel_delta(i16::from_be_bytes([payload[2], payload[3]]) as i32);
                InputEvent::MoveRel { dx, dy }
            }
            KIND_MOVE_ABS => {
                expect_len(4)?;
                let x_norm = u16::from_be_bytes([payload[0], payload[1]]);
                let y_norm = u16::from_be_bytes([payload[2], payload[3]]);
                InputEvent::MoveAbs { x_norm, y_norm }
            }
            KIND_MOUSE_BTN => {
                expect_len(2)?;
                let button = MouseButton::from_u8(payload[0])?;
                let pressed = payload[1] != 0;
                InputEvent::MouseBtn { button, pressed }
            }
            KIND_SCROLL => {
                expect_len(4)?;
                let dx = clamp_scroll_delta(i16::from_be_bytes([payload[0], payload[1]]) as i32);
                let dy = clamp_scroll_delta(i16::from_be_bytes([payload[2], payload[3]]) as i32);
                InputEvent::Scroll { dx, dy }
            }
            KIND_KEY_SCANCODE => {
                expect_len(3)?;
                let scancode = u16::from_be_bytes([payload[0], payload[1]]);
                let flags = payload[2];
                InputEvent::KeyScancode {
                    scancode,
                    pressed: (flags & 0x01) != 0,
                    extended: (flags & 0x02) != 0,
                }
            }
            KIND_UNICODE_TEXT => {
                if payload.is_empty() {
                    return Err(InputCodecError::InvalidPayloadLen {
                        kind,
                        got: 0,
                        expected: 1,
                    });
                }
                let text_len = payload[0] as usize;
                if text_len > MAX_UNICODE_TEXT_BYTES || payload.len() != 1 + text_len {
                    return Err(InputCodecError::InvalidPayloadLen {
                        kind,
                        got: payload.len(),
                        expected: 1 + text_len.min(MAX_UNICODE_TEXT_BYTES),
                    });
                }
                let raw_text = std::str::from_utf8(&payload[1..])
                    .map_err(|_| InputCodecError::InvalidUtf8)?;
                InputEvent::UnicodeText {
                    text: sanitize_unicode_text(raw_text),
                }
            }
            KIND_TOUCH_POINT => {
                expect_len(7)?;
                let pointer_id = payload[0];
                let action = TouchAction::from_u8(payload[1])?;
                let x_norm = u16::from_be_bytes([payload[2], payload[3]]);
                let y_norm = u16::from_be_bytes([payload[4], payload[5]]);
                let pressure = payload[6];
                InputEvent::TouchPoint {
                    pointer_id,
                    action,
                    x_norm,
                    y_norm,
                    pressure,
                }
            }
            KIND_ANDROID_NAV => {
                expect_len(1)?;
                let action = AndroidNavAction::from_u8(payload[0])?;
                InputEvent::AndroidNav { action }
            }
            KIND_GAMEPAD_STATE => {
                expect_len(13)?;
                let controller_id = payload[0];
                let buttons = u16::from_be_bytes([payload[1], payload[2]]);
                let lt = payload[3];
                let rt = payload[4];
                let lx = i16::from_be_bytes([payload[5], payload[6]]);
                let ly = i16::from_be_bytes([payload[7], payload[8]]);
                let rx = i16::from_be_bytes([payload[9], payload[10]]);
                let ry = i16::from_be_bytes([payload[11], payload[12]]);
                InputEvent::GamepadState {
                    controller_id,
                    buttons,
                    lt,
                    rt,
                    lx,
                    ly,
                    rx,
                    ry,
                }
            }
            KIND_HEARTBEAT => {
                expect_len(0)?;
                InputEvent::InputHeartbeat
            }
            KIND_RELEASE_ALL => {
                expect_len(0)?;
                InputEvent::ReleaseAll
            }
            _ => return Err(InputCodecError::UnknownKind(kind)),
        };

        Ok(Self {
            version,
            seq,
            event,
        })
    }
}

#[derive(Debug, Clone)]
pub struct DeadManWatchdog {
    timeout_ms: u64,
    last_seen_ms: u64,
    active_inputs: bool,
}

impl DeadManWatchdog {
    pub fn default_300ms() -> Self {
        Self::new(DEFAULT_DEAD_MAN_TIMEOUT_MS)
    }

    pub fn new(timeout_ms: u64) -> Self {
        Self {
            timeout_ms,
            last_seen_ms: 0,
            active_inputs: false,
        }
    }

    pub fn timeout_ms(&self) -> u64 {
        self.timeout_ms
    }

    pub fn on_input(&mut self, now_ms: u64, active_input: bool) {
        self.last_seen_ms = now_ms;
        self.active_inputs = active_input;
    }

    pub fn on_heartbeat(&mut self, now_ms: u64) {
        self.last_seen_ms = now_ms;
    }

    pub fn has_active_inputs(&self) -> bool {
        self.active_inputs
    }

    pub fn check_expired(&self, now_ms: u64) -> bool {
        if !self.active_inputs {
            return false;
        }
        now_ms.saturating_sub(self.last_seen_ms) >= self.timeout_ms
    }

    pub fn reset(&mut self, now_ms: u64) {
        self.last_seen_ms = now_ms;
        self.active_inputs = false;
    }
}
