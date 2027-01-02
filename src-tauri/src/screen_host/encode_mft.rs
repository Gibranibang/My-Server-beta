//! Hardware H.264 encoder for Windows host sidecar (`myserver-screen.exe`).
//!
//! Uses Windows Media Foundation (`IMFTransform`) preferring GPU encoders in order:
//! **NVENC -> AMF -> QSV -> Software MFT fallback**, configured for ultra-low-latency:
//! - `CODECAPI_AVLowLatencyMode = true`
//! - `CODECAPI_AVEncMPVDefaultBPictureCount = 0` (0 B-frames)
//! - Dynamic CBR bitrate driven by active `RouteTier` (`Lan` / `P2p` / `Relay`)
//! - On-demand IDR keyframes gated by a `250 ms` cooldown
//! - BT.709 limited-range `BGRA -> NV12` conversion helper.

use super::capture_dxgi::{CapturedFrame, GpuNv12Lease, SharedD3D11Device};
use myserver_stream_proto::telemetry::RouteTier;
use std::collections::VecDeque;
use std::sync::Arc;
use std::time::Instant;

pub const DEFAULT_KEYFRAME_COOLDOWN_MS: u64 = 250;
const MAX_IN_FLIGHT_INPUTS: usize = 4;
const MAX_PENDING_ENCODER_OUTPUTS: usize = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HardwareVendor {
    Nvenc,
    Amf,
    Qsv,
    SoftwareMft,
    FallbackStub,
}

impl HardwareVendor {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Nvenc => "NVENC",
            Self::Amf => "AMF",
            Self::Qsv => "QSV",
            Self::SoftwareMft => "SoftwareMFT",
            Self::FallbackStub => "Stub",
        }
    }
}

#[derive(Debug, Clone)]
pub struct EncoderConfig {
    pub width: u32,
    pub height: u32,
    pub fps: u32,
    pub bitrate_kbps: u32,
    pub keyframe_cooldown_ms: u64,
}

impl Default for EncoderConfig {
    fn default() -> Self {
        Self {
            width: 1920,
            height: 1080,
            fps: 60,
            bitrate_kbps: 18_000,
            keyframe_cooldown_ms: DEFAULT_KEYFRAME_COOLDOWN_MS,
        }
    }
}

#[derive(Debug, Clone)]
pub struct EncodedAccessUnit {
    pub data: Vec<u8>,
    pub is_keyframe: bool,
    pub pts_90khz: u64,
    pub encode_ms: f32,
    pub capture_ms: f32,
    pub used_zero_copy: bool,
}

/// Enforces minimum cooldown between PLI/FIR forced IDR keyframes to avoid congestion storms.
#[derive(Debug, Clone)]
pub struct KeyframeGate {
    cooldown_ms: u64,
    last_idr_ms: Option<u64>,
}

impl KeyframeGate {
    pub fn new(cooldown_ms: u64) -> Self {
        Self {
            cooldown_ms: cooldown_ms.max(50),
            last_idr_ms: None,
        }
    }

    pub fn allow_idr(&mut self, now_ms: u64) -> bool {
        match self.last_idr_ms {
            Some(last) if now_ms.saturating_sub(last) < self.cooldown_ms => false,
            _ => {
                self.last_idr_ms = Some(now_ms);
                true
            }
        }
    }
}

/// Adaptive bitrate controller tailored to LAN / ZeroTier-STUN P2P / TURN Relay tiers.
#[derive(Debug, Clone)]
pub struct BitrateController {
    tier: RouteTier,
    current_kbps: u32,
    min_kbps: u32,
    max_kbps: u32,
    user_cap_kbps: Option<u32>,
}

impl BitrateController {
    pub fn for_tier(tier: RouteTier) -> Self {
        let (min_kbps, max_kbps, start_kbps) = tier_bounds(tier);
        Self {
            tier,
            current_kbps: start_kbps,
            min_kbps,
            max_kbps,
            user_cap_kbps: None,
        }
    }

    pub fn set_tier(&mut self, tier: RouteTier) -> u32 {
        self.tier = tier;
        let (min_kbps, max_kbps, start_kbps) = tier_bounds(tier);
        self.min_kbps = min_kbps;
        self.max_kbps = max_kbps;
        let eff_max = self.effective_max_kbps();
        let eff_min = self.effective_min_kbps();
        self.current_kbps = start_kbps.clamp(eff_min, eff_max);
        self.current_kbps
    }

    pub fn set_max_cap_kbps(&mut self, cap_kbps: u32) -> u32 {
        let clamped = cap_kbps.clamp(400, 50_000);
        self.user_cap_kbps = Some(clamped);
        let eff_max = self.effective_max_kbps();
        let eff_min = self.effective_min_kbps();
        self.current_kbps = self.current_kbps.clamp(eff_min, eff_max);
        self.current_kbps
    }

    fn effective_max_kbps(&self) -> u32 {
        match self.user_cap_kbps {
            Some(cap) => self.max_kbps.min(cap).max(400),
            None => self.max_kbps,
        }
    }

    fn effective_min_kbps(&self) -> u32 {
        let eff_max = self.effective_max_kbps();
        match self.user_cap_kbps {
            // Allow ABR to drop below a user preset cap during packet loss/high RTT.
            Some(_) => self.min_kbps.min(eff_max / 2).max(400).min(eff_max),
            None => self.min_kbps.min(eff_max),
        }
    }

    pub fn current_kbps(&self) -> u32 {
        self.current_kbps
    }

    pub fn tier(&self) -> RouteTier {
        self.tier
    }

    pub fn on_network_sample(&mut self, packet_loss_pct: f32, net_rtt_ms: f32) -> u32 {
        let eff_max = self.effective_max_kbps();
        let eff_min = self.effective_min_kbps();
        if packet_loss_pct >= 5.0 || net_rtt_ms >= 250.0 {
            let reduced = ((self.current_kbps as f32) * 0.75).round() as u32;
            self.current_kbps = reduced.clamp(eff_min, eff_max);
        } else if packet_loss_pct >= 1.5 || net_rtt_ms >= 140.0 {
            let reduced = ((self.current_kbps as f32) * 0.90).round() as u32;
            self.current_kbps = reduced.clamp(eff_min, eff_max);
        } else if packet_loss_pct < 0.5 && net_rtt_ms < 80.0 {
            let step = (eff_max / 20).max(150);
            self.current_kbps = self.current_kbps.saturating_add(step).min(eff_max);
        }
        self.current_kbps
    }
}

fn tier_bounds(tier: RouteTier) -> (u32, u32, u32) {
    match tier {
        RouteTier::Lan => (8_000, 35_000, 18_000),
        RouteTier::P2p | RouteTier::Unknown => (3_000, 15_000, 8_000),
        RouteTier::Relay => (800, 4_000, 2_000),
    }
}

/// Converts a BGRA frame into NV12 (BT.709 limited-range `Y=[16..235]`, `UV=[16..240]`).
/// Dimensions are truncated down to even values as required by 4:2:0 subsampling.
pub fn bgra_to_nv12_bt709(
    bgra: &[u8],
    width: u32,
    height: u32,
    stride: u32,
    out_nv12: &mut Vec<u8>,
) -> (u32, u32) {
    let w = (width & !1) as usize;
    let h = (height & !1) as usize;
    let s = stride as usize;
    let y_plane_len = w * h;
    let uv_plane_len = y_plane_len / 2;
    out_nv12.resize(y_plane_len + uv_plane_len, 0);
    if w == 0 || h == 0 || bgra.len() < h.saturating_sub(1) * s + w * 4 {
        return (w as u32, h as u32);
    }

    let (y_plane, uv_plane) = out_nv12.split_at_mut(y_plane_len);

    // Single-pass 2x2 quad loop halves memory reads and eliminates repeated stride multiplies.
    for pair in 0..(h / 2) {
        let row0 = pair * 2;
        let row1 = row0 + 1;
        let s0 = &bgra[row0 * s..row0 * s + w * 4];
        let s1 = &bgra[row1 * s..row1 * s + w * 4];
        let (y0, y1) = y_plane[row0 * w..row0 * w + w * 2].split_at_mut(w);
        let uv_row = &mut uv_plane[pair * w..pair * w + w];

        for q in 0..(w / 2) {
            let cx = q * 2;
            let px = q * 8;

            let b00 = s0[px] as i32;
            let g00 = s0[px + 1] as i32;
            let r00 = s0[px + 2] as i32;
            let b01 = s0[px + 4] as i32;
            let g01 = s0[px + 5] as i32;
            let r01 = s0[px + 6] as i32;

            let b10 = s1[px] as i32;
            let g10 = s1[px + 1] as i32;
            let r10 = s1[px + 2] as i32;
            let b11 = s1[px + 4] as i32;
            let g11 = s1[px + 5] as i32;
            let r11 = s1[px + 6] as i32;

            // BT.709 limited-range luma: Y = 16 + (47*R + 157*G + 16*B + 128) >> 8
            y0[cx] = (16 + ((47 * r00 + 157 * g00 + 16 * b00 + 128) >> 8)).clamp(16, 235) as u8;
            y0[cx + 1] = (16 + ((47 * r01 + 157 * g01 + 16 * b01 + 128) >> 8)).clamp(16, 235) as u8;
            y1[cx] = (16 + ((47 * r10 + 157 * g10 + 16 * b10 + 128) >> 8)).clamp(16, 235) as u8;
            y1[cx + 1] = (16 + ((47 * r11 + 157 * g11 + 16 * b11 + 128) >> 8)).clamp(16, 235) as u8;

            let b = (b00 + b01 + b10 + b11 + 2) >> 2;
            let g = (g00 + g01 + g10 + g11 + 2) >> 2;
            let r = (r00 + r01 + r10 + r11 + 2) >> 2;

            // BT.709 limited-range chroma
            uv_row[cx] = (128 + ((-26 * r - 87 * g + 112 * b + 128) >> 8)).clamp(16, 240) as u8;
            uv_row[cx + 1] = (128 + ((112 * r - 102 * g - 10 * b + 128) >> 8)).clamp(16, 240) as u8;
        }
    }

    (w as u32, h as u32)
}

/// Splits an Annex-B H.264 bitstream into individual NAL unit payloads (without start codes).
pub fn split_annex_b_nals(bitstream: &[u8]) -> Vec<&[u8]> {
    let mut starts: Vec<(usize, usize)> = Vec::new();
    let mut i = 0usize;
    let n = bitstream.len();
    while i + 3 <= n {
        if bitstream[i] == 0 && bitstream[i + 1] == 0 {
            if i + 4 <= n && bitstream[i + 2] == 0 && bitstream[i + 3] == 1 {
                starts.push((i, i + 4));
                i += 4;
                continue;
            }
            if bitstream[i + 2] == 1 {
                starts.push((i, i + 3));
                i += 3;
                continue;
            }
        }
        i += 1;
    }

    let mut out = Vec::with_capacity(starts.len());
    for idx in 0..starts.len() {
        let start = starts[idx].1;
        let end = if idx + 1 < starts.len() {
            starts[idx + 1].0
        } else {
            n
        };
        if start < end {
            out.push(&bitstream[start..end]);
        }
    }
    out
}

/// Returns true if an Annex-B H.264 access unit contains an actual IDR slice (NAL type 5).
pub fn is_idr_access_unit(bitstream: &[u8]) -> bool {
    split_annex_b_nals(bitstream)
        .iter()
        .any(|nal| !nal.is_empty() && (nal[0] & 0x1F) == 5)
}

/// Returns true if an Annex-B H.264 access unit contains at least one coded slice NAL (1..=5).
pub fn has_slice_nal(bitstream: &[u8]) -> bool {
    split_annex_b_nals(bitstream)
        .iter()
        .any(|nal| !nal.is_empty() && matches!(nal[0] & 0x1F, 1..=5))
}

/// Extracts `profile_idc` from the first SPS NAL (type 7) in an Annex-B H.264 bitstream.
pub fn extract_sps_profile_idc(bitstream: &[u8]) -> Option<u8> {
    for nal in split_annex_b_nals(bitstream) {
        if nal.len() >= 2 && (nal[0] & 0x1F) == 7 {
            return Some(nal[1]);
        }
    }
    None
}

/// Caches SPS (type 7) and PPS (type 8) independently so partial config units never clobber each other.
pub fn update_cached_sps_pps(
    cached_sps: &mut Vec<u8>,
    cached_pps: &mut Vec<u8>,
    bitstream: &[u8],
) {
    for nal in split_annex_b_nals(bitstream) {
        if nal.is_empty() {
            continue;
        }
        match nal[0] & 0x1F {
            7 => {
                cached_sps.clear();
                cached_sps.extend_from_slice(&[0, 0, 0, 1]);
                cached_sps.extend_from_slice(nal);
            }
            8 => {
                cached_pps.clear();
                cached_pps.extend_from_slice(&[0, 0, 0, 1]);
                cached_pps.extend_from_slice(nal);
            }
            _ => {}
        }
    }
}

/// Ensures an IDR access unit carries inline SPS+PPS NALs ahead of the slice (required by WebKit/VideoToolbox).
pub fn ensure_sps_pps_on_idr(
    data: Vec<u8>,
    cached_sps: &[u8],
    cached_pps: &[u8],
) -> Vec<u8> {
    if !is_idr_access_unit(&data) {
        return data;
    }
    let mut has_sps = false;
    let mut has_pps = false;
    for nal in split_annex_b_nals(&data) {
        if nal.is_empty() {
            continue;
        }
        match nal[0] & 0x1F {
            7 => has_sps = true,
            8 => has_pps = true,
            _ => {}
        }
    }
    let need_sps = !has_sps && !cached_sps.is_empty();
    let need_pps = !has_pps && !cached_pps.is_empty();
    if !need_sps && !need_pps {
        return data;
    }
    let prefix_len =
        (if need_sps { cached_sps.len() } else { 0 }) + (if need_pps { cached_pps.len() } else { 0 });
    let mut merged = Vec::with_capacity(prefix_len + data.len());
    if need_sps {
        merged.extend_from_slice(cached_sps);
    }
    if need_pps {
        merged.extend_from_slice(cached_pps);
    }
    merged.extend_from_slice(&data);
    merged
}

/// Computes strictly monotonic 90 kHz PTS aligned to real wall-clock time so RTP/RTCP SR never drifts.
pub fn compute_monotonic_pts_90khz(
    stream_start_ms: &mut Option<u64>,
    last_pts_90khz: &mut Option<u64>,
    now_ms: u64,
) -> u64 {
    let start = *stream_start_ms.get_or_insert(now_ms);
    let mut pts = now_ms.saturating_sub(start).saturating_mul(90);
    if let Some(prev) = *last_pts_90khz {
        if pts <= prev {
            pts = prev.saturating_add(90); // +1 ms guard keeps timestamps strictly monotonic
        }
    }
    *last_pts_90khz = Some(pts);
    pts
}

/// Computes strictly monotonic 90 kHz PTS from microsecond timestamps (sub-ms precision)
/// so capture cadence jitter at 60/144/200 Hz never quantizes to coarse 1 ms steps.
pub fn compute_monotonic_pts_90khz_us(
    stream_start_us: &mut Option<u64>,
    last_pts_90khz: &mut Option<u64>,
    now_us: u64,
) -> u64 {
    let start = *stream_start_us.get_or_insert(now_us);
    let mut pts = (now_us.saturating_sub(start).saturating_mul(90)) / 1000;
    if let Some(prev) = *last_pts_90khz {
        if pts <= prev {
            pts = prev.saturating_add(90);
        }
    }
    *last_pts_90khz = Some(pts);
    pts
}

/// Computes safe low-latency rate & GOP parameters for Media Foundation H.264 encoders:
/// `(mean_bps, max_bps, gop_frames)` with conservative 1.25x peak headroom.
pub fn compute_rate_and_gop_params(bitrate_kbps: u32, fps: u32) -> (u32, u32, u32) {
    let clamped_kbps = bitrate_kbps.clamp(400, 50_000);
    let mean_bps = clamped_kbps.saturating_mul(1000);
    let max_bps = clamped_kbps.saturating_mul(1250);
    let gop_frames = fps.clamp(15, 240).saturating_mul(10).clamp(120, 1200);
    (mean_bps, max_bps, gop_frames)
}

/// Computes a tight ~62.5 ms HRD/VBV CPB buffer size in **bytes** (not bits) for
/// `CODECAPI_AVEncCommonBufferSize`.
/// `mean_bps / 8` is bytes/sec; dividing by 16 (total `/ 128`) gives ~62.5 ms (~3.75 frames
/// at 60 fps, `140_625` B at 18 Mbps), clamped to `[48 KiB, 200 KiB]` to curb 350-420 KB
/// scene-cut P-frame bursts over LAN/Wi-Fi UDP without starving low-bitrate IDRs.
pub fn compute_vbv_buffer_bytes(mean_bps: u32) -> u32 {
    (mean_bps / 128).clamp(48 * 1024, 200 * 1024)
}

pub fn classify_encoder_vendor(friendly_name: &str) -> HardwareVendor {
    let upper = friendly_name.to_ascii_uppercase();
    if upper.contains("NVIDIA") || upper.contains("NVENC") || upper.contains("GEFORCE") {
        HardwareVendor::Nvenc
    } else if upper.contains("AMD") || upper.contains("AMF") || upper.contains("RADEON") {
        HardwareVendor::Amf
    } else if upper.contains("INTEL") || upper.contains("QUICKSYNC") || upper.contains("QSV") {
        HardwareVendor::Qsv
    } else {
        HardwareVendor::SoftwareMft
    }
}

fn vendor_priority(v: HardwareVendor) -> u8 {
    match v {
        HardwareVendor::Nvenc => 0,
        HardwareVendor::Amf => 1,
        HardwareVendor::Qsv => 2,
        HardwareVendor::SoftwareMft => 3,
        HardwareVendor::FallbackStub => 4,
    }
}

/// Ranks HW encoder MFT candidates for Zero-Copy so a hybrid-GPU host always prefers
/// the encoder whose adapter LUID matches the DXGI capture GPU before falling back.
pub fn sort_zero_copy_priority(
    vendor: HardwareVendor,
    act_luid: Option<u64>,
    capture_luid: u64,
) -> (u8, u8) {
    let tier = if vendor == HardwareVendor::SoftwareMft || vendor == HardwareVendor::FallbackStub {
        3
    } else {
        match (act_luid, capture_luid) {
            (Some(a), b) if a != 0 && b != 0 && a == b => 0,
            (None, _) | (Some(0), _) | (_, 0) => 1,
            _ => 2,
        }
    };
    (tier, vendor_priority(vendor))
}

#[cfg(target_os = "windows")]
mod win {
    use super::*;
    use std::ffi::OsString;
    use std::os::windows::ffi::OsStringExt;
    use windows::core::{Interface, IUnknown, GUID};
    use windows::Win32::Graphics::Direct3D11::ID3D11Texture2D;
    use windows::Win32::Media::MediaFoundation::{
        eAVEncCommonRateControlMode_CBR, eAVEncH264VProfile_Base,
        MFCreateDXGIDeviceManager, MFCreateDXGISurfaceBuffer,
        MFCreateMediaType, MFCreateMemoryBuffer, MFCreateSample, MFShutdown, MFStartup,
        MFTEnumEx, MFT_CATEGORY_VIDEO_ENCODER, MFT_ENUM_ADAPTER_LUID,
        MFT_ENUM_FLAG_ASYNCMFT, MFT_ENUM_FLAG_HARDWARE,
        MFT_ENUM_FLAG_SORTANDFILTER, MFT_ENUM_FLAG_SYNCMFT, MFT_MESSAGE_COMMAND_FLUSH,
        MFT_MESSAGE_NOTIFY_BEGIN_STREAMING, MFT_MESSAGE_NOTIFY_START_OF_STREAM,
        MFT_MESSAGE_SET_D3D_MANAGER,
        MFT_OUTPUT_DATA_BUFFER, MFT_REGISTER_TYPE_INFO, MFVideoFormat_H264, MFVideoFormat_NV12,
        MF_EVENT_FLAG_NO_WAIT, MF_MT_AVG_BITRATE, MF_MT_FRAME_RATE, MF_MT_FRAME_SIZE,
        MF_MT_INTERLACE_MODE, MF_MT_MAJOR_TYPE, MF_MT_MPEG2_PROFILE, MF_MT_PIXEL_ASPECT_RATIO,
        MF_MT_SUBTYPE, MF_MT_VIDEO_CHROMA_SITING, MF_MT_VIDEO_NOMINAL_RANGE,
        MF_MT_VIDEO_PRIMARIES, MF_MT_YUV_MATRIX, MF_TRANSFORM_ASYNC, MF_TRANSFORM_ASYNC_UNLOCK,
        MF_VERSION, MFMediaType_Video, IMF2DBuffer, IMFActivate, IMFDXGIDeviceManager,
        IMFMediaBuffer, IMFMediaEventGenerator, IMFMediaType,
        IMFSample, IMFTransform, MFVideoInterlace_Progressive, MFVideoPrimaries_BT709,
        MFVideoTransferMatrix_BT709, MFNominalRange_16_235,
    };
    const MF_STARTUP_NOSOCKET: u32 = 0x1;
    const MFT_FRIENDLY_NAME_ATTRIBUTE: GUID = GUID::from_u128(0x314ffbae_5b41_4c95_9c19_4e7d586face3);
    const MF_E_TRANSFORM_STREAM_CHANGE_CODE: i32 = 0xC00D_6D61u32 as i32;
    const MF_E_NOTACCEPTING_CODE: i32 = 0xC00D_36B5u32 as i32;
    const MF_E_NO_EVENTS_AVAILABLE_CODE: i32 = 0xC00D_3E80u32 as i32;
    const ME_TRANSFORM_NEED_INPUT: u32 = 601;
    const ME_TRANSFORM_HAVE_OUTPUT: u32 = 602;
    use windows::Win32::System::Com::{
        CoTaskMemFree, CoInitializeEx, COINIT_MULTITHREADED,
    };
    use windows::Win32::System::Variant::VARIANT;
    use windows::Win32::Media::MediaFoundation::ICodecAPI;

    // Standard Media Foundation ICodecAPI GUIDs
    const CODECAPI_AV_LOW_LATENCY_MODE: GUID = GUID::from_u128(0x9c27891a_ed7a_40e1_88e8_b22727a024ee);
    const MF_LOW_LATENCY: GUID = CODECAPI_AV_LOW_LATENCY_MODE;
    const CODECAPI_AV_ENC_COMMON_RATE_CONTROL_MODE: GUID = GUID::from_u128(0x1c0608e9_370c_4710_8a58_cb6181c42423);
    const CODECAPI_AV_ENC_COMMON_MEAN_BITRATE: GUID = GUID::from_u128(0xf7222374_2144_4815_b550_a37f8e12ee52);
    const CODECAPI_AV_ENC_MPV_DEFAULT_B_PICTURE_COUNT: GUID = GUID::from_u128(0x8d390aac_dc5c_4200_b57f_814d04babab2);
    const CODECAPI_AV_ENC_VIDEO_FORCE_KEY_FRAME: GUID = GUID::from_u128(0x398c1b98_8353_475a_9ef2_8f265d260345);
    const CODECAPI_AV_ENC_COMMON_QUALITY_VS_SPEED: GUID = GUID::from_u128(0x98332df8_03cd_476b_89fa_3f9e442dec9f);
    const CODECAPI_AV_ENC_COMMON_MAX_BITRATE: GUID = GUID::from_u128(0x9651eae4_39b9_4ebf_85ef_d7f444ec7465);
    const CODECAPI_AV_ENC_VIDEO_MAX_NUM_REF_FRAME: GUID = GUID::from_u128(0x964829ed_94f9_43b4_b74d_ef40944b69a0);
    const CODECAPI_AV_ENC_MPV_GOP_SIZE: GUID = GUID::from_u128(0x95f31b26_95a4_41aa_9303_246a7fc6eef1);
    const CODECAPI_AV_ENC_COMMON_BUFFER_SIZE: GUID = GUID::from_u128(0x0db96574_b6a4_4c8b_8106_3773de0310cd);

    fn pack_u64(hi: u32, lo: u32) -> u64 {
        ((hi as u64) << 32) | (lo as u64)
    }

    fn activate_name(act: &IMFActivate) -> String {
        let mut buf: windows::core::PWSTR = windows::core::PWSTR::null();
        let mut len: u32 = 0;
        let ok = unsafe { act.GetAllocatedString(&MFT_FRIENDLY_NAME_ATTRIBUTE, &mut buf, &mut len) };
        if ok.is_ok() && !buf.is_null() {
            let slice = unsafe { core::slice::from_raw_parts(buf.0, len as usize) };
            let name = OsString::from_wide(slice).to_string_lossy().into_owned();
            unsafe { CoTaskMemFree(Some(buf.0 as *const core::ffi::c_void)) };
            name
        } else {
            "MFT H.264 Encoder".to_string()
        }
    }

    struct PendingEncodeMeta {
        pts_90khz: u64,
        started_at: Instant,
        capture_ms: f32,
        used_zero_copy: bool,
        _gpu_lease: Option<Arc<GpuNv12Lease>>,
    }

    struct PendingOutputEntry {
        bytes: Vec<u8>,
        pts_90khz: u64,
        encode_ms: f32,
        capture_ms: f32,
        used_zero_copy: bool,
    }

    pub struct MftH264Encoder {
        config: EncoderConfig,
        transform: IMFTransform,
        event_gen: Option<IMFMediaEventGenerator>,
        is_async: bool,
        codec_api: Option<ICodecAPI>,
        d3d_manager: Option<IMFDXGIDeviceManager>,
        shared_d3d: Option<SharedD3D11Device>,
        vendor: HardwareVendor,
        gpu_name: String,
        init_diag: String,
        nv12_buf: Vec<u8>,
        cached_sps: Vec<u8>,
        cached_pps: Vec<u8>,
        pending_need_input: u32,
        pending_pts_queue: VecDeque<PendingEncodeMeta>,
        pending_outputs: VecDeque<PendingOutputEntry>,
        pending_idr: bool,
        keyframe_gate: KeyframeGate,
        stream_start_instant: Option<Instant>,
        last_pts_90khz: Option<u64>,
        mf_started: bool,
    }

    fn apply_low_latency_codec_api(codec_api: &Option<ICodecAPI>, bitrate_kbps: u32, fps: u32) {
        if let Some(api) = codec_api {
            let (mean_bps, max_bps, gop_frames) = compute_rate_and_gop_params(bitrate_kbps, fps);
            let low_lat = VARIANT::from(true);
            let _ = unsafe { api.SetValue(&CODECAPI_AV_LOW_LATENCY_MODE, &low_lat) };
            let zero_b = VARIANT::from(0u32);
            let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_MPV_DEFAULT_B_PICTURE_COUNT, &zero_b) };
            let one_ref = VARIANT::from(1u32);
            let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_VIDEO_MAX_NUM_REF_FRAME, &one_ref) };
            let qvs = VARIANT::from(33u32);
            let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_COMMON_QUALITY_VS_SPEED, &qvs) };
            let gop = VARIANT::from(gop_frames);
            let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_MPV_GOP_SIZE, &gop) };
            let cbr = VARIANT::from(eAVEncCommonRateControlMode_CBR.0 as u32);
            let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_COMMON_RATE_CONTROL_MODE, &cbr) };
            let mean = VARIANT::from(mean_bps);
            let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_COMMON_MEAN_BITRATE, &mean) };
            let max_br = VARIANT::from(max_bps);
            let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_COMMON_MAX_BITRATE, &max_br) };
            let vbv_buf = VARIANT::from(compute_vbv_buffer_bytes(mean_bps));
            let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_COMMON_BUFFER_SIZE, &vbv_buf) };
        }
    }

    fn build_h264_output_type(
        w: u32,
        h: u32,
        fps: u32,
        bitrate_kbps: u32,
        profile: Option<u32>,
    ) -> Result<IMFMediaType, String> {
        let out_mt: IMFMediaType = unsafe { MFCreateMediaType() }
            .map_err(|e| format!("MFCreateMediaType out failed: {e}"))?;
        unsafe {
            out_mt
                .SetGUID(&MF_MT_MAJOR_TYPE, &MFMediaType_Video)
                .and_then(|_| out_mt.SetGUID(&MF_MT_SUBTYPE, &MFVideoFormat_H264))
                .and_then(|_| out_mt.SetUINT32(&MF_MT_AVG_BITRATE, bitrate_kbps.saturating_mul(1000)))
                .and_then(|_| out_mt.SetUINT64(&MF_MT_FRAME_SIZE, pack_u64(w, h)))
                .and_then(|_| out_mt.SetUINT64(&MF_MT_FRAME_RATE, pack_u64(fps, 1)))
                .and_then(|_| out_mt.SetUINT64(&MF_MT_PIXEL_ASPECT_RATIO, pack_u64(1, 1)))
                .and_then(|_| out_mt.SetUINT32(&MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive.0 as u32))
                .map_err(|e| format!("Set out_mt core attrs failed: {e}"))?;
            if let Some(p) = profile {
                let _ = out_mt.SetUINT32(&MF_MT_MPEG2_PROFILE, p);
            }
        }
        Ok(out_mt)
    }

    fn configure_candidate_mft(
        chosen: &IMFActivate,
        gpu_name: &str,
        config: &EncoderConfig,
        d3d: Option<&SharedD3D11Device>,
    ) -> Result<
        (
            IMFTransform,
            Option<IMFMediaEventGenerator>,
            bool,
            Option<ICodecAPI>,
            Option<IMFDXGIDeviceManager>,
        ),
        String,
    > {
        let transform: IMFTransform = unsafe { chosen.ActivateObject() }
            .map_err(|e| format!("ActivateObject for {gpu_name} failed: {e}"))?;

        let is_async = unsafe {
            transform
                .GetAttributes()
                .ok()
                .and_then(|attrs| attrs.GetUINT32(&MF_TRANSFORM_ASYNC).ok())
                .map(|v| v != 0)
                .unwrap_or(false)
        };
        let mut event_gen: Option<IMFMediaEventGenerator> = None;
        if is_async {
            let attrs = unsafe { transform.GetAttributes() }
                .map_err(|e| format!("GetAttributes for async {gpu_name} failed: {e}"))?;
            unsafe { attrs.SetUINT32(&MF_TRANSFORM_ASYNC_UNLOCK, 1) }
                .map_err(|e| format!("MF_TRANSFORM_ASYNC_UNLOCK failed for {gpu_name}: {e}"))?;
            event_gen = Some(
                transform
                    .cast::<IMFMediaEventGenerator>()
                    .map_err(|e| format!("IMFMediaEventGenerator cast failed for {gpu_name}: {e}"))?,
            );
        }

        let mut d3d_manager: Option<IMFDXGIDeviceManager> = None;
        if let Some(shared_d3d) = d3d {
            let mut reset_token: u32 = 0;
            let mut mgr_opt: Option<IMFDXGIDeviceManager> = None;
            unsafe { MFCreateDXGIDeviceManager(&mut reset_token, &mut mgr_opt) }
                .map_err(|e| format!("MFCreateDXGIDeviceManager failed for {gpu_name}: {e}"))?;
            let mgr = mgr_opt
                .ok_or_else(|| format!("MFCreateDXGIDeviceManager returned None for {gpu_name}"))?;
            let dev_unk: IUnknown = shared_d3d
                .device
                .cast()
                .map_err(|e| format!("ID3D11Device->IUnknown cast failed for {gpu_name}: {e}"))?;
            unsafe { mgr.ResetDevice(&dev_unk, reset_token) }
                .map_err(|e| format!("IMFDXGIDeviceManager::ResetDevice failed for {gpu_name}: {e}"))?;
            unsafe { transform.ProcessMessage(MFT_MESSAGE_SET_D3D_MANAGER, mgr.as_raw() as usize) }
                .map_err(|e| format!("MFT_MESSAGE_SET_D3D_MANAGER failed for {gpu_name}: {e}"))?;
            d3d_manager = Some(mgr);
        }

        let clear_d3d_on_err = |tf: &IMFTransform, has_mgr: bool| {
            if has_mgr {
                let _ = unsafe { tf.ProcessMessage(MFT_MESSAGE_SET_D3D_MANAGER, 0) };
            }
        };

        // Request strict 1-in-1-out low-latency mode on the MFT attribute store before type negotiation
        // (NVENC / AMF / QSV MFTs read MF_LOW_LATENCY during SetOutputType/SetInputType).
        if let Ok(attrs) = unsafe { transform.GetAttributes() } {
            let _ = unsafe { attrs.SetUINT32(&MF_LOW_LATENCY, 1) };
        }

        let codec_api: Option<ICodecAPI> = transform.cast().ok();
        let w = config.width.max(16) & !1;
        let h = config.height.max(16) & !1;
        let fps = config.fps.clamp(15, 240);

        // Apply low-latency hints best-effort BEFORE media types (older QSV/AMF).
        apply_low_latency_codec_api(&codec_api, config.bitrate_kbps, fps);

        // Output media type: prefer Baseline (widest WebKit/iPad + Android HW compatibility),
        // then fall back to driver default profile if SetOutputType rejects Baseline.
        let out_base = match build_h264_output_type(
            w,
            h,
            fps,
            config.bitrate_kbps,
            Some(eAVEncH264VProfile_Base.0 as u32),
        ) {
            Ok(mt) => mt,
            Err(e) => {
                clear_d3d_on_err(&transform, d3d_manager.is_some());
                return Err(e);
            }
        };
        let base_res = unsafe { transform.SetOutputType(0, &out_base, 0) };
        if let Err(first_err) = base_res {
            let out_default = match build_h264_output_type(w, h, fps, config.bitrate_kbps, None) {
                Ok(mt) => mt,
                Err(e) => {
                    clear_d3d_on_err(&transform, d3d_manager.is_some());
                    return Err(e);
                }
            };
            if let Err(e) = unsafe { transform.SetOutputType(0, &out_default, 0) } {
                clear_d3d_on_err(&transform, d3d_manager.is_some());
                return Err(format!(
                    "SetOutputType H.264 failed for {gpu_name} (base: {first_err}, default: {e})"
                ));
            }
        }

        // Input media type: NV12 (optional color metadata never breaks init)
        let in_mt: IMFMediaType = match unsafe { MFCreateMediaType() } {
            Ok(mt) => mt,
            Err(e) => {
                clear_d3d_on_err(&transform, d3d_manager.is_some());
                return Err(format!("MFCreateMediaType in failed: {e}"));
            }
        };
        let in_res = unsafe {
            in_mt
                .SetGUID(&MF_MT_MAJOR_TYPE, &MFMediaType_Video)
                .and_then(|_| in_mt.SetGUID(&MF_MT_SUBTYPE, &MFVideoFormat_NV12))
                .and_then(|_| in_mt.SetUINT64(&MF_MT_FRAME_SIZE, pack_u64(w, h)))
                .and_then(|_| in_mt.SetUINT64(&MF_MT_FRAME_RATE, pack_u64(fps, 1)))
                .and_then(|_| in_mt.SetUINT64(&MF_MT_PIXEL_ASPECT_RATIO, pack_u64(1, 1)))
                .and_then(|_| in_mt.SetUINT32(&MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive.0 as u32))
                .map_err(|e| format!("Set in_mt core attrs failed: {e}"))
                .and_then(|_| {
                    let _ = in_mt.SetUINT32(&MF_MT_VIDEO_PRIMARIES, MFVideoPrimaries_BT709.0 as u32);
                    let _ = in_mt.SetUINT32(&MF_MT_YUV_MATRIX, MFVideoTransferMatrix_BT709.0 as u32);
                    let _ = in_mt.SetUINT32(&MF_MT_VIDEO_NOMINAL_RANGE, MFNominalRange_16_235.0 as u32);
                    let _ = in_mt.SetUINT32(&MF_MT_VIDEO_CHROMA_SITING, 1);
                    transform
                        .SetInputType(0, &in_mt, 0)
                        .map_err(|e| format!("SetInputType NV12 failed for {gpu_name}: {e}"))
                })
        };
        if let Err(e) = in_res {
            clear_d3d_on_err(&transform, d3d_manager.is_some());
            return Err(e);
        }

        // Re-apply low-latency hints AFTER media type negotiation (NVENC / MS MFT respect post-type values).
        apply_low_latency_codec_api(&codec_api, config.bitrate_kbps, fps);

        unsafe {
            let _ = transform.ProcessMessage(MFT_MESSAGE_NOTIFY_BEGIN_STREAMING, 0);
            let _ = transform.ProcessMessage(MFT_MESSAGE_NOTIFY_START_OF_STREAM, 0);
        }

        Ok((transform, event_gen, is_async, codec_api, d3d_manager))
    }

    impl MftH264Encoder {
        pub fn new(config: EncoderConfig) -> Result<Self, String> {
            Self::new_with_d3d(config, None)
        }

        pub fn new_with_d3d(
            config: EncoderConfig,
            d3d: Option<SharedD3D11Device>,
        ) -> Result<Self, String> {
            unsafe {
                let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
                MFStartup(MF_VERSION, MF_STARTUP_NOSOCKET)
                    .map_err(|e| format!("MFStartup failed: {e}"))?;
            }

            let out_type = MFT_REGISTER_TYPE_INFO {
                guidMajorType: MFMediaType_Video,
                guidSubtype: MFVideoFormat_H264,
            };

            let mut candidates: Vec<(HardwareVendor, String, Option<u64>, IMFActivate)> = Vec::new();
            for flags in [
                MFT_ENUM_FLAG_HARDWARE | MFT_ENUM_FLAG_ASYNCMFT | MFT_ENUM_FLAG_SORTANDFILTER,
                MFT_ENUM_FLAG_SYNCMFT | MFT_ENUM_FLAG_SORTANDFILTER,
            ] {
                let mut pp_activate: *mut Option<IMFActivate> = core::ptr::null_mut();
                let mut count: u32 = 0;
                let res = unsafe {
                    MFTEnumEx(
                        MFT_CATEGORY_VIDEO_ENCODER,
                        flags,
                        None,
                        Some(&out_type),
                        &mut pp_activate,
                        &mut count,
                    )
                };
                if res.is_ok() && !pp_activate.is_null() && count > 0 {
                    let slice = unsafe { core::slice::from_raw_parts(pp_activate, count as usize) };
                    for item in slice {
                        if let Some(act) = item {
                            let name = activate_name(act);
                            let vendor = if (flags.0 & MFT_ENUM_FLAG_SYNCMFT.0) != 0 {
                                HardwareVendor::SoftwareMft
                            } else {
                                classify_encoder_vendor(&name)
                            };
                            let act_luid = unsafe { act.GetUINT64(&MFT_ENUM_ADAPTER_LUID) }.ok();
                            candidates.push((vendor, name, act_luid, act.clone()));
                        }
                    }
                    unsafe { CoTaskMemFree(Some(pp_activate as *const core::ffi::c_void)) };
                }
            }

            let mut normalized_cfg = config;
            normalized_cfg.width = normalized_cfg.width.max(16) & !1;
            normalized_cfg.height = normalized_cfg.height.max(16) & !1;

            let mut errors: Vec<String> = Vec::new();
            let mut zc_errors: Vec<String> = Vec::new();

            // Pass 1 (Zero-Copy HW): strictly prefer HW MFTs whose adapter LUID matches the DXGI capture GPU.
            if let Some(sd) = d3d.as_ref() {
                let mut zc_order: Vec<usize> = (0..candidates.len()).collect();
                zc_order.sort_by_key(|&i| {
                    sort_zero_copy_priority(candidates[i].0, candidates[i].2, sd.adapter_luid)
                });
                for idx in zc_order {
                    let (vendor, gpu_name, act_luid, chosen) = &candidates[idx];
                    let (tier, _) = sort_zero_copy_priority(*vendor, *act_luid, sd.adapter_luid);
                    if tier > 1 {
                        continue;
                    }
                    match configure_candidate_mft(chosen, gpu_name, &normalized_cfg, Some(sd)) {
                        Ok((transform, event_gen, is_async, codec_api, d3d_manager)) => {
                            let display_name = if d3d_manager.is_some() {
                                format!("{gpu_name} [Zero-Copy]")
                            } else {
                                gpu_name.clone()
                            };
                            let init_diag = format!(
                                "encoder_init mode=ZC vendor={} gpu='{}' cap_luid=0x{:x} enc_luid=0x{:x} async={}",
                                vendor.as_str(),
                                gpu_name,
                                sd.adapter_luid,
                                act_luid.unwrap_or(0),
                                is_async
                            );
                            return Ok(Self {
                                keyframe_gate: KeyframeGate::new(normalized_cfg.keyframe_cooldown_ms),
                                config: normalized_cfg,
                                transform,
                                event_gen,
                                is_async,
                                codec_api,
                                d3d_manager,
                                shared_d3d: d3d.clone(),
                                vendor: *vendor,
                                gpu_name: display_name,
                                init_diag,
                                nv12_buf: Vec::new(),
                                cached_sps: Vec::new(),
                                cached_pps: Vec::new(),
                                pending_need_input: 0,
                                pending_pts_queue: VecDeque::with_capacity(MAX_IN_FLIGHT_INPUTS),
                                pending_outputs: VecDeque::with_capacity(MAX_PENDING_ENCODER_OUTPUTS),
                                pending_idr: true,
                                stream_start_instant: None,
                                last_pts_90khz: None,
                                mf_started: true,
                            });
                        }
                        Err(d3d_err) => {
                            zc_errors.push(d3d_err.clone());
                            errors.push(d3d_err);
                        }
                    }
                }
            }

            // Pass 2 (CPU fallback): only reached if Zero-Copy was unavailable or every Pass 1 HW MFT failed.
            candidates.sort_by_key(|(v, _, _, _)| vendor_priority(*v));
            for (vendor, gpu_name, act_luid, chosen) in candidates {
                match configure_candidate_mft(&chosen, &gpu_name, &normalized_cfg, None) {
                    Ok((transform, event_gen, is_async, codec_api, _)) => {
                        let cap_luid = d3d.as_ref().map(|s| s.adapter_luid).unwrap_or(0);
                        let display_name = if d3d.is_some() {
                            format!("{gpu_name} [CPU]")
                        } else {
                            gpu_name.clone()
                        };
                        let reason = if d3d.is_none() {
                            "no_d3d_device".to_string()
                        } else if zc_errors.is_empty() {
                            "no_same_luid_hw_mft".to_string()
                        } else {
                            zc_errors.join("; ")
                        };
                        let init_diag = format!(
                            "encoder_init mode=CPU vendor={} gpu='{}' cap_luid=0x{:x} enc_luid=0x{:x} async={} reason={}",
                            vendor.as_str(),
                            gpu_name,
                            cap_luid,
                            act_luid.unwrap_or(0),
                            is_async,
                            reason
                        );
                        return Ok(Self {
                            keyframe_gate: KeyframeGate::new(normalized_cfg.keyframe_cooldown_ms),
                            config: normalized_cfg,
                            transform,
                            event_gen,
                            is_async,
                            codec_api,
                            d3d_manager: None,
                            shared_d3d: None,
                            vendor,
                            gpu_name: display_name,
                            init_diag,
                            nv12_buf: Vec::new(),
                            cached_sps: Vec::new(),
                            cached_pps: Vec::new(),
                            pending_need_input: 0,
                            pending_pts_queue: VecDeque::with_capacity(MAX_IN_FLIGHT_INPUTS),
                            pending_outputs: VecDeque::with_capacity(MAX_PENDING_ENCODER_OUTPUTS),
                            pending_idr: true,
                            stream_start_instant: None,
                            last_pts_90khz: None,
                            mf_started: true,
                        });
                    }
                    Err(e) => {
                        errors.push(e);
                    }
                }
            }

            unsafe {
                let _ = MFShutdown();
            }
            if errors.is_empty() {
                Err("No H.264 Media Foundation encoder available".to_string())
            } else {
                Err(format!(
                    "All H.264 MFT encoders failed ({})",
                    errors.join(" | ")
                ))
            }
        }

        pub fn is_gpu_zero_copy(&self) -> bool {
            self.d3d_manager.is_some()
        }

        pub fn active_vendor(&self) -> HardwareVendor {
            self.vendor
        }

        pub fn active_gpu_name(&self) -> &str {
            &self.gpu_name
        }

        pub fn init_diag(&self) -> &str {
            &self.init_diag
        }

        pub fn set_bitrate_kbps(&mut self, kbps: u32) {
            let clamped = kbps.clamp(400, 50_000);
            if clamped == self.config.bitrate_kbps {
                return;
            }
            self.config.bitrate_kbps = clamped;
            if let Some(api) = &self.codec_api {
                let (mean_bps, max_bps, _) = compute_rate_and_gop_params(clamped, self.config.fps);
                let mean = VARIANT::from(mean_bps);
                let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_COMMON_MEAN_BITRATE, &mean) };
                let max_br = VARIANT::from(max_bps);
                let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_COMMON_MAX_BITRATE, &max_br) };
                let vbv_buf = VARIANT::from(compute_vbv_buffer_bytes(mean_bps));
                let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_COMMON_BUFFER_SIZE, &vbv_buf) };
            }
        }

        fn next_pts_90khz_from_instant(&mut self, ts: Instant) -> u64 {
            let origin = *self.stream_start_instant.get_or_insert(ts);
            let elapsed_us = ts.saturating_duration_since(origin).as_micros() as u64;
            let mut zero_start = Some(0u64);
            compute_monotonic_pts_90khz_us(&mut zero_start, &mut self.last_pts_90khz, elapsed_us)
        }

        pub fn can_accept_input(&mut self, now_ms: u64) -> bool {
            if self.is_async {
                self.drain_async_events(now_ms);
                self.pending_need_input > 0
            } else {
                true
            }
        }

        pub fn request_idr(&mut self, now_ms: u64) -> bool {
            if !self.keyframe_gate.allow_idr(now_ms) {
                return false;
            }
            self.pending_idr = true;
            if let Some(api) = &self.codec_api {
                let force = VARIANT::from(1u32);
                return unsafe { api.SetValue(&CODECAPI_AV_ENC_VIDEO_FORCE_KEY_FRAME, &force) }.is_ok();
            }
            false
        }

        pub fn has_pending_idr(&self) -> bool {
            self.pending_idr
        }

        pub fn has_in_flight(&self) -> bool {
            self.is_async && !self.pending_pts_queue.is_empty()
        }

        pub fn has_pending_outputs(&self) -> bool {
            !self.pending_outputs.is_empty()
        }

        fn push_pending_output(&mut self, entry: PendingOutputEntry) {
            if entry.bytes.is_empty() {
                return;
            }
            if self.pending_outputs.len() >= MAX_PENDING_ENCODER_OUTPUTS {
                if is_idr_access_unit(&entry.bytes) {
                    self.pending_outputs.clear();
                    self.pending_outputs.push_back(entry);
                } else {
                    self.pending_outputs.retain(|e| is_idr_access_unit(&e.bytes));
                    self.pending_idr = true;
                }
                return;
            }
            self.pending_outputs.push_back(entry);
        }

        fn drain_async_events(&mut self, _fallback_now_ms: u64) {
            if !self.is_async {
                return;
            }
            let Some(eg) = self.event_gen.clone() else {
                return;
            };
            for _ in 0..64 {
                let ev = match unsafe { eg.GetEvent(MF_EVENT_FLAG_NO_WAIT) } {
                    Ok(e) => e,
                    Err(err) => {
                        if err.code().0 == MF_E_NO_EVENTS_AVAILABLE_CODE {
                            break;
                        }
                        break;
                    }
                };
                let ev_type = unsafe { ev.GetType() }.unwrap_or(0);
                if ev_type == ME_TRANSFORM_NEED_INPUT {
                    // Never drop async input-credit tokens or the HW encoder can starve permanently.
                    self.pending_need_input = self.pending_need_input.saturating_add(1);
                } else if ev_type == ME_TRANSFORM_HAVE_OUTPUT {
                    let output_opt = self.drain_one_output();
                    // Always pop and drop the matching metadata/GPU slot lease even if ProcessOutput returned None.
                    let meta = self.pending_pts_queue.pop_front();
                    if let Some(bytes) = output_opt {
                        let (pts, started_at, capture_ms, used_zero_copy) = match meta {
                            Some(m) => (m.pts_90khz, m.started_at, m.capture_ms, m.used_zero_copy),
                            None => (
                                self.next_pts_90khz_from_instant(Instant::now()),
                                Instant::now(),
                                0.0,
                                false,
                            ),
                        };
                        let enc_ms = started_at.elapsed().as_secs_f32() * 1000.0;
                        self.push_pending_output(PendingOutputEntry {
                            bytes,
                            pts_90khz: pts,
                            encode_ms: enc_ms,
                            capture_ms,
                            used_zero_copy,
                        });
                    }
                }
            }
        }

        fn finalize_access_unit(&mut self, entry: PendingOutputEntry) -> Option<EncodedAccessUnit> {
            update_cached_sps_pps(&mut self.cached_sps, &mut self.cached_pps, &entry.bytes);
            if !has_slice_nal(&entry.bytes) {
                return None;
            }
            let data = ensure_sps_pps_on_idr(entry.bytes, &self.cached_sps, &self.cached_pps);
            let is_keyframe = is_idr_access_unit(&data);
            Some(EncodedAccessUnit {
                data,
                is_keyframe,
                pts_90khz: entry.pts_90khz,
                encode_ms: entry.encode_ms,
                capture_ms: entry.capture_ms,
                used_zero_copy: entry.used_zero_copy,
            })
        }

        pub fn drain_outputs(&mut self, now_ms: u64) -> Vec<EncodedAccessUnit> {
            self.drain_async_events(now_ms);
            let mut out = Vec::with_capacity(self.pending_outputs.len());
            while let Some(entry) = self.pending_outputs.pop_front() {
                if let Some(au) = self.finalize_access_unit(entry) {
                    out.push(au);
                }
            }
            out
        }

        fn drain_one_output(&mut self) -> Option<Vec<u8>> {
            let stream_info = unsafe { self.transform.GetOutputStreamInfo(0) }.unwrap_or_default();
            let make_out_sample = |sz: u32, flags: u32| -> Option<IMFSample> {
                if (flags & 0x100) != 0 {
                    return None;
                }
                let s = unsafe { MFCreateSample() }.ok()?;
                let cap = sz.max(256 * 1024);
                let b = unsafe { MFCreateMemoryBuffer(cap) }.ok()?;
                unsafe {
                    let _ = s.AddBuffer(&b);
                }
                Some(s)
            };

            for retry in 0..3 {
                let out_sample = make_out_sample(stream_info.cbSize, stream_info.dwFlags);
                let mut out_buf = MFT_OUTPUT_DATA_BUFFER {
                    dwStreamID: 0,
                    pSample: core::mem::ManuallyDrop::new(out_sample),
                    dwStatus: 0,
                    pEvents: core::mem::ManuallyDrop::new(None),
                };
                let mut status: u32 = 0;
                let res = unsafe {
                    self.transform
                        .ProcessOutput(0, core::slice::from_mut(&mut out_buf), &mut status)
                };

                let mut stream_changed = false;
                let produced = match res {
                    Ok(()) => {
                        if let Some(s) = out_buf.pSample.as_ref() {
                            if let Ok(contiguous) = unsafe { s.ConvertToContiguousBuffer() } {
                                let mut ptr: *mut u8 = core::ptr::null_mut();
                                let mut cur_len: u32 = 0;
                                if unsafe { contiguous.Lock(&mut ptr, None, Some(&mut cur_len)) }.is_ok() {
                                    let bytes =
                                        unsafe { core::slice::from_raw_parts(ptr, cur_len as usize) }.to_vec();
                                    let _ = unsafe { contiguous.Unlock() };
                                    Some(bytes)
                                } else {
                                    None
                                }
                            } else {
                                None
                            }
                        } else {
                            None
                        }
                    }
                    Err(e) if e.code().0 == MF_E_TRANSFORM_STREAM_CHANGE_CODE && retry < 2 => {
                        stream_changed = true;
                        None
                    }
                    Err(_) => None,
                };

                unsafe {
                    core::mem::ManuallyDrop::drop(&mut out_buf.pSample);
                    core::mem::ManuallyDrop::drop(&mut out_buf.pEvents);
                }

                if stream_changed {
                    if let Ok(new_mt) = unsafe { self.transform.GetOutputAvailableType(0, 0) } {
                        let _ = unsafe { self.transform.SetOutputType(0, &new_mt, 0) };
                        continue;
                    }
                }
                return produced;
            }
            None
        }

        pub fn encode_bgra_multi(
            &mut self,
            frame: &CapturedFrame,
            now_ms: u64,
        ) -> Result<Vec<EncodedAccessUnit>, String> {
            let started = Instant::now();
            let fw = frame.width.max(16) & !1;
            let fh = frame.height.max(16) & !1;
            if fw != self.config.width || fh != self.config.height {
                let mut new_cfg = self.config.clone();
                new_cfg.width = fw;
                new_cfg.height = fh;
                let rebuilt = Self::new_with_d3d(new_cfg, self.shared_d3d.clone())
                    .map_err(|e| format!("MFT encoder rebuild for {fw}x{fh} failed: {e}"))?;
                *self = rebuilt;
            }

            let pts_90khz = self.next_pts_90khz_from_instant(frame.captured_at);
            let pts_100ns = (pts_90khz.saturating_mul(10_000_000)) / 90_000;
            let dur_100ns = (10_000_000u64) / (self.config.fps.max(1) as u64);

            // Always drain pending async events first so input-credit tokens and finished frames stay current.
            if self.is_async {
                self.drain_async_events(now_ms);
            }

            let can_feed = !self.is_async || self.pending_need_input > 0;
            if can_feed {
                let use_gpu_zc = self.d3d_manager.is_some()
                    && frame
                        .gpu_nv12
                        .as_ref()
                        .map(|g| g.width == fw && g.height == fh)
                        .unwrap_or(false);

                let sample_opt: Option<IMFSample> = if use_gpu_zc {
                    let gpu_nv12 = frame.gpu_nv12.as_ref().unwrap();
                    let sample: IMFSample = unsafe { MFCreateSample() }
                        .map_err(|e| format!("MFCreateSample failed: {e}"))?;
                    let surf_unk: IUnknown = gpu_nv12
                        .texture
                        .cast()
                        .map_err(|e| format!("ID3D11Texture2D->IUnknown cast failed: {e}"))?;
                    let dxgi_buf: IMFMediaBuffer = unsafe {
                        MFCreateDXGISurfaceBuffer(&ID3D11Texture2D::IID, &surf_unk, 0, false)
                    }
                    .map_err(|e| format!("MFCreateDXGISurfaceBuffer failed: {e}"))?;
                    if let Ok(buf2d) = dxgi_buf.cast::<IMF2DBuffer>() {
                        if let Ok(len) = unsafe { buf2d.GetContiguousLength() } {
                            let _ = unsafe { dxgi_buf.SetCurrentLength(len) };
                        }
                    }
                    unsafe {
                        sample
                            .AddBuffer(&dxgi_buf)
                            .map_err(|e| format!("AddBuffer(DXGI) failed: {e}"))?;
                        let _ = sample.SetSampleTime(pts_100ns as i64);
                        let _ = sample.SetSampleDuration(dur_100ns as i64);
                    }
                    Some(sample)
                } else if frame.bgra.is_empty() {
                    // Transient frame during GPU zero-copy -> CPU fallback switch; skip cleanly.
                    None
                } else {
                    bgra_to_nv12_bt709(&frame.bgra, frame.width, frame.height, frame.stride, &mut self.nv12_buf);

                    let sample: IMFSample = unsafe { MFCreateSample() }
                        .map_err(|e| format!("MFCreateSample failed: {e}"))?;
                    let mem_buf = unsafe { MFCreateMemoryBuffer(self.nv12_buf.len() as u32) }
                        .map_err(|e| format!("MFCreateMemoryBuffer failed: {e}"))?;

                    unsafe {
                        let mut ptr: *mut u8 = core::ptr::null_mut();
                        mem_buf.Lock(&mut ptr, None, None)
                            .map_err(|e| format!("IMFMediaBuffer::Lock failed: {e}"))?;
                        core::ptr::copy_nonoverlapping(self.nv12_buf.as_ptr(), ptr, self.nv12_buf.len());
                        mem_buf.Unlock().map_err(|e| format!("IMFMediaBuffer::Unlock failed: {e}"))?;
                        mem_buf.SetCurrentLength(self.nv12_buf.len() as u32)
                            .map_err(|e| format!("SetCurrentLength failed: {e}"))?;
                        sample.AddBuffer(&mem_buf)
                            .map_err(|e| format!("AddBuffer failed: {e}"))?;
                        let _ = sample.SetSampleTime(pts_100ns as i64);
                        let _ = sample.SetSampleDuration(dur_100ns as i64);
                    }
                    Some(sample)
                };

                if let Some(sample) = sample_opt {
                    if self.pending_idr {
                        if let Some(api) = &self.codec_api {
                            let force = VARIANT::from(1u32);
                            let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_VIDEO_FORCE_KEY_FRAME, &force) };
                        }
                    }

                    let gpu_lease = if use_gpu_zc {
                        frame.gpu_nv12.as_ref().map(|g| Arc::clone(&g.lease))
                    } else {
                        None
                    };

                    if self.is_async {
                        match unsafe { self.transform.ProcessInput(0, &sample, 0) } {
                            Ok(()) => {
                                self.pending_need_input = self.pending_need_input.saturating_sub(1);
                                self.pending_idr = false;
                                while self.pending_pts_queue.len() >= MAX_IN_FLIGHT_INPUTS {
                                    self.pending_pts_queue.pop_front();
                                }
                                self.pending_pts_queue.push_back(PendingEncodeMeta {
                                    pts_90khz,
                                    started_at: started,
                                    capture_ms: frame.capture_ms,
                                    used_zero_copy: use_gpu_zc,
                                    _gpu_lease: gpu_lease,
                                });
                            }
                            Err(e) if e.code().0 == MF_E_NOTACCEPTING_CODE => {
                                self.pending_need_input = 0;
                            }
                            Err(e) => {
                                if use_gpu_zc || self.d3d_manager.is_some() {
                                    if let Ok(mut cpu_enc) = Self::new_with_d3d(self.config.clone(), None) {
                                        cpu_enc.init_diag = format!("{} | fallback_from_async_input={e}", cpu_enc.init_diag);
                                        *self = cpu_enc;
                                        return Ok(Vec::new());
                                    }
                                }
                                return Err(format!("Async MFT ProcessInput failed: {e}"));
                            }
                        }
                        self.drain_async_events(now_ms);
                    } else {
                        match unsafe { self.transform.ProcessInput(0, &sample, 0) } {
                            Ok(()) => {
                                self.pending_idr = false;
                            }
                            Err(e) if e.code().0 == MF_E_NOTACCEPTING_CODE => {}
                            Err(e) => {
                                if use_gpu_zc || self.d3d_manager.is_some() {
                                    if let Ok(mut cpu_enc) = Self::new_with_d3d(self.config.clone(), None) {
                                        cpu_enc.init_diag = format!("{} | fallback_from_sync_input={e}", cpu_enc.init_diag);
                                        *self = cpu_enc;
                                        return Ok(Vec::new());
                                    }
                                }
                                return Err(format!("MFT ProcessInput failed: {e}"));
                            }
                        }
                        for _ in 0..4 {
                            if let Some(bytes) = self.drain_one_output() {
                                let enc_ms = started.elapsed().as_secs_f32() * 1000.0;
                                self.push_pending_output(PendingOutputEntry {
                                    bytes,
                                    pts_90khz,
                                    encode_ms: enc_ms,
                                    capture_ms: frame.capture_ms,
                                    used_zero_copy: use_gpu_zc,
                                });
                            } else {
                                break;
                            }
                        }
                    }
                }
            }

            let mut out = Vec::with_capacity(self.pending_outputs.len());
            while let Some(entry) = self.pending_outputs.pop_front() {
                if let Some(au) = self.finalize_access_unit(entry) {
                    out.push(au);
                }
            }
            Ok(out)
        }

        pub fn encode_bgra(
            &mut self,
            frame: &CapturedFrame,
            now_ms: u64,
        ) -> Result<Option<EncodedAccessUnit>, String> {
            let mut aus = self.encode_bgra_multi(frame, now_ms)?;
            if aus.len() > 1 {
                // Prefer preserving any IDR frame if caller only consumes one AU.
                if let Some(idx) = aus.iter().position(|a| a.is_keyframe) {
                    return Ok(Some(aus.swap_remove(idx)));
                }
            }
            Ok(aus.pop())
        }
    }

    impl Drop for MftH264Encoder {
        fn drop(&mut self) {
            if self.mf_started {
                unsafe {
                    let _ = self.transform.ProcessMessage(MFT_MESSAGE_COMMAND_FLUSH, 0);
                    if self.d3d_manager.is_some() {
                        let _ = self.transform.ProcessMessage(MFT_MESSAGE_SET_D3D_MANAGER, 0);
                        self.d3d_manager = None;
                    }
                    self.shared_d3d = None;
                    let _ = MFShutdown();
                }
                self.mf_started = false;
            }
        }
    }
}

#[cfg(not(target_os = "windows"))]
mod win {
    use super::*;

    pub struct MftH264Encoder {
        config: EncoderConfig,
        keyframe_gate: KeyframeGate,
        force_next_idr: bool,
        stream_start_instant: Option<Instant>,
        last_pts_90khz: Option<u64>,
        nv12_buf: Vec<u8>,
    }

    impl MftH264Encoder {
        pub fn new(config: EncoderConfig) -> Result<Self, String> {
            Ok(Self {
                keyframe_gate: KeyframeGate::new(config.keyframe_cooldown_ms),
                config,
                force_next_idr: true,
                stream_start_instant: None,
                last_pts_90khz: None,
                nv12_buf: Vec::new(),
            })
        }

        pub fn new_with_d3d(
            config: EncoderConfig,
            _d3d: Option<SharedD3D11Device>,
        ) -> Result<Self, String> {
            Self::new(config)
        }

        pub fn is_gpu_zero_copy(&self) -> bool {
            false
        }

        pub fn active_vendor(&self) -> HardwareVendor {
            HardwareVendor::FallbackStub
        }

        pub fn active_gpu_name(&self) -> &str {
            "NonWindows-Stub"
        }

        pub fn init_diag(&self) -> &str {
            "encoder_init mode=CPU vendor=Stub"
        }

        pub fn set_bitrate_kbps(&mut self, kbps: u32) {
            self.config.bitrate_kbps = kbps.clamp(400, 50_000);
        }

        pub fn request_idr(&mut self, now_ms: u64) -> bool {
            if self.keyframe_gate.allow_idr(now_ms) {
                self.force_next_idr = true;
                true
            } else {
                false
            }
        }

        pub fn has_pending_idr(&self) -> bool {
            self.force_next_idr
        }

        pub fn has_in_flight(&self) -> bool {
            false
        }

        pub fn has_pending_outputs(&self) -> bool {
            false
        }

        pub fn can_accept_input(&mut self, _now_ms: u64) -> bool {
            true
        }

        pub fn drain_outputs(&mut self, _now_ms: u64) -> Vec<EncodedAccessUnit> {
            Vec::new()
        }

        pub fn encode_bgra_multi(
            &mut self,
            frame: &CapturedFrame,
            now_ms: u64,
        ) -> Result<Vec<EncodedAccessUnit>, String> {
            Ok(self.encode_bgra(frame, now_ms)?.into_iter().collect())
        }

        pub fn encode_bgra(
            &mut self,
            frame: &CapturedFrame,
            _now_ms: u64,
        ) -> Result<Option<EncodedAccessUnit>, String> {
            let started = Instant::now();
            bgra_to_nv12_bt709(&frame.bgra, frame.width, frame.height, frame.stride, &mut self.nv12_buf);
            let is_idr = self.force_next_idr;
            self.force_next_idr = false;
            let nal_type = if is_idr { 0x65 } else { 0x41 };
            let data = vec![0x00, 0x00, 0x00, 0x01, nal_type, 0x88];
            let origin = *self.stream_start_instant.get_or_insert(frame.captured_at);
            let elapsed_us = frame.captured_at.saturating_duration_since(origin).as_micros() as u64;
            let mut zero_start = Some(0u64);
            let pts_90khz =
                compute_monotonic_pts_90khz_us(&mut zero_start, &mut self.last_pts_90khz, elapsed_us);
            Ok(Some(EncodedAccessUnit {
                data,
                is_keyframe: is_idr,
                pts_90khz,
                encode_ms: started.elapsed().as_secs_f32() * 1000.0,
                capture_ms: frame.capture_ms,
                used_zero_copy: false,
            }))
        }
    }
}

pub use win::MftH264Encoder;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bgra_to_nv12_bt709_produces_expected_plane_sizes() {
        let bgra = vec![255u8; 8 * 8 * 4];
        let mut nv12 = Vec::new();
        let (w, h) = bgra_to_nv12_bt709(&bgra, 8, 8, 32, &mut nv12);
        assert_eq!((w, h), (8, 8));
        assert_eq!(nv12.len(), 8 * 8 * 3 / 2);
        assert_eq!(nv12[0], 235);
    }

    #[test]
    fn annex_b_splitter_detects_idr_and_non_idr() {
        let idr = [0, 0, 0, 1, 0x67, 0x42, 0, 0, 0, 1, 0x68, 0xCE, 0, 0, 1, 0x65, 0x88];
        let nals = split_annex_b_nals(&idr);
        assert_eq!(nals.len(), 3);
        assert!(is_idr_access_unit(&idr));
        assert!(has_slice_nal(&idr));
        assert_eq!(extract_sps_profile_idc(&idr), Some(0x42));

        let sps_pps_only = [0, 0, 0, 1, 0x67, 0x42, 0xE0, 0x1F, 0, 0, 0, 1, 0x68, 0xCE];
        assert!(!is_idr_access_unit(&sps_pps_only));
        assert!(!has_slice_nal(&sps_pps_only));

        let p_frame = [0, 0, 0, 1, 0x41, 0x9A];
        assert!(!is_idr_access_unit(&p_frame));
        assert!(has_slice_nal(&p_frame));
    }

    #[test]
    fn sps_pps_cache_preserves_independent_nal_units_and_prepends_on_idr() {
        let mut sps = Vec::new();
        let mut pps = Vec::new();
        update_cached_sps_pps(&mut sps, &mut pps, &[0, 0, 0, 1, 0x67, 0x42, 0xE0, 0x1F]);
        update_cached_sps_pps(&mut sps, &mut pps, &[0, 0, 0, 1, 0x68, 0xCE]);
        assert!(!sps.is_empty());
        assert!(!pps.is_empty());

        let bare_idr = vec![0, 0, 0, 1, 0x65, 0x88];
        let merged = ensure_sps_pps_on_idr(bare_idr, &sps, &pps);
        assert_eq!(split_annex_b_nals(&merged).len(), 3);
        assert!(is_idr_access_unit(&merged));
    }

    #[test]
    fn monotonic_pts_90khz_tracks_wallclock_and_prevents_backward_steps() {
        let mut start = None;
        let mut last = None;
        assert_eq!(compute_monotonic_pts_90khz(&mut start, &mut last, 1000), 0);
        assert_eq!(compute_monotonic_pts_90khz(&mut start, &mut last, 1016), 1440);
        assert_eq!(compute_monotonic_pts_90khz(&mut start, &mut last, 1016), 1530);
        assert_eq!(compute_monotonic_pts_90khz(&mut start, &mut last, 3000), 180_000);
    }

    #[test]
    fn keyframe_gate_enforces_250ms_cooldown() {
        let mut gate = KeyframeGate::new(250);
        assert!(gate.allow_idr(1000));
        assert!(!gate.allow_idr(1100));
        assert!(!gate.allow_idr(1249));
        assert!(gate.allow_idr(1250));
    }

    #[test]
    fn bitrate_controller_adapts_by_route_tier_and_loss() {
        let mut bc = BitrateController::for_tier(RouteTier::Lan);
        assert_eq!(bc.current_kbps(), 18_000);
        assert!(bc.on_network_sample(6.0, 20.0) < 18_000);
        bc.set_max_cap_kbps(6_000);
        assert_eq!(bc.current_kbps(), 6_000);
        assert_eq!(bc.on_network_sample(6.0, 20.0), 4_500);
        assert_eq!(bc.set_tier(RouteTier::Relay), 2_000);
        assert!(bc.on_network_sample(8.0, 300.0) <= 2_000);
    }

    #[test]
    fn classify_encoder_vendor_prioritizes_nvenc_amf_qsv() {
        assert_eq!(classify_encoder_vendor("NVIDIA H.264 Encoder MFT"), HardwareVendor::Nvenc);
        assert_eq!(classify_encoder_vendor("AMD HW H.264 Encoder"), HardwareVendor::Amf);
        assert_eq!(classify_encoder_vendor("Intel QuickSync H.264"), HardwareVendor::Qsv);
        assert_eq!(classify_encoder_vendor("Microsoft H264 Video Encoder"), HardwareVendor::SoftwareMft);
    }

    #[test]
    fn sort_zero_copy_priority_prefers_same_luid_gpu_on_hybrid_laptop() {
        let rtx_luid = 0x10DE_0001u64;
        let amd_luid = 0x1002_0002u64;

        // Monitor attached to RTX 3050 -> NVENC is tier 0, AMF is tier 2.
        assert_eq!(sort_zero_copy_priority(HardwareVendor::Nvenc, Some(rtx_luid), rtx_luid), (0, 0));
        assert_eq!(sort_zero_copy_priority(HardwareVendor::Amf, Some(amd_luid), rtx_luid), (2, 1));

        // Monitor attached to AMD Radeon 760M -> AMF is tier 0 ahead of NVENC tier 2.
        let amf_on_amd = sort_zero_copy_priority(HardwareVendor::Amf, Some(amd_luid), amd_luid);
        let nvenc_on_amd = sort_zero_copy_priority(HardwareVendor::Nvenc, Some(rtx_luid), amd_luid);
        assert_eq!(amf_on_amd, (0, 1));
        assert_eq!(nvenc_on_amd, (2, 0));
        assert!(amf_on_amd < nvenc_on_amd);

        // Unknown LUID is tier 1; software MFT is always tier 3.
        assert_eq!(sort_zero_copy_priority(HardwareVendor::Qsv, None, amd_luid), (1, 2));
        assert_eq!(sort_zero_copy_priority(HardwareVendor::SoftwareMft, Some(amd_luid), amd_luid), (3, 3));
    }

    #[test]
    fn compute_rate_and_gop_params_scales_cleanly() {
        let (mean, max_br, gop) = compute_rate_and_gop_params(18_000, 60);
        assert_eq!(mean, 18_000_000);
        assert_eq!(max_br, 22_500_000);
        assert_eq!(gop, 600);

        let (low_mean, low_max, low_gop) = compute_rate_and_gop_params(100, 10);
        assert_eq!(low_mean, 400_000);
        assert_eq!(low_max, 500_000);
        assert_eq!(low_gop, 150);

        let (hi_mean, hi_max, hi_gop) = compute_rate_and_gop_params(100_000, 240);
        assert_eq!(hi_mean, 50_000_000);
        assert_eq!(hi_max, 62_500_000);
        assert_eq!(hi_gop, 1200);
    }

    #[test]
    fn monotonic_pts_90khz_us_preserves_subms_cadence() {
        let mut start = Some(0u64);
        let mut last = None;
        assert_eq!(compute_monotonic_pts_90khz_us(&mut start, &mut last, 0), 0);
        assert_eq!(compute_monotonic_pts_90khz_us(&mut start, &mut last, 16_667), 1500);
        assert_eq!(compute_monotonic_pts_90khz_us(&mut start, &mut last, 16_667), 1590);
        // 200 Hz (5.0 ms) = 450 ticks per frame.
        assert_eq!(compute_monotonic_pts_90khz_us(&mut start, &mut last, 25_000), 2250);
    }

    #[test]
    fn compute_vbv_buffer_bytes_uses_bytes_and_clamps_bounds() {
        assert_eq!(compute_vbv_buffer_bytes(400_000), 48 * 1024);
        assert_eq!(compute_vbv_buffer_bytes(14_000_000), 109_375);
        assert_eq!(compute_vbv_buffer_bytes(18_000_000), 140_625);
        assert_eq!(compute_vbv_buffer_bytes(25_000_000), 195_312);
        assert_eq!(compute_vbv_buffer_bytes(35_000_000), 200 * 1024);
        assert_eq!(compute_vbv_buffer_bytes(u32::MAX), 200 * 1024);
    }
}
