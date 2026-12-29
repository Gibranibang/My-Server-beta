//! Hardware H.264 encoder for Windows host sidecar (`myserver-screen.exe`).
//!
//! Uses Windows Media Foundation (`IMFTransform`) preferring GPU encoders in order:
//! **NVENC -> AMF -> QSV -> Software MFT fallback**, configured for ultra-low-latency:
//! - `CODECAPI_AVLowLatencyMode = true`
//! - `CODECAPI_AVEncMPVDefaultBPictureCount = 0` (0 B-frames)
//! - Dynamic CBR bitrate driven by active `RouteTier` (`Lan` / `P2p` / `Relay`)
//! - On-demand IDR keyframes gated by a `250 ms` cooldown
//! - BT.709 limited-range `BGRA -> NV12` conversion helper.

use super::capture_dxgi::CapturedFrame;
use myserver_stream_proto::telemetry::RouteTier;
use std::time::Instant;

pub const DEFAULT_KEYFRAME_COOLDOWN_MS: u64 = 250;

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
}

impl BitrateController {
    pub fn for_tier(tier: RouteTier) -> Self {
        let (min_kbps, max_kbps, start_kbps) = tier_bounds(tier);
        Self {
            tier,
            current_kbps: start_kbps,
            min_kbps,
            max_kbps,
        }
    }

    pub fn set_tier(&mut self, tier: RouteTier) -> u32 {
        self.tier = tier;
        let (min_kbps, max_kbps, start_kbps) = tier_bounds(tier);
        self.min_kbps = min_kbps;
        self.max_kbps = max_kbps;
        self.current_kbps = start_kbps;
        self.current_kbps
    }

    pub fn current_kbps(&self) -> u32 {
        self.current_kbps
    }

    pub fn tier(&self) -> RouteTier {
        self.tier
    }

    pub fn on_network_sample(&mut self, packet_loss_pct: f32, net_rtt_ms: f32) -> u32 {
        if packet_loss_pct >= 5.0 || net_rtt_ms >= 250.0 {
            let reduced = ((self.current_kbps as f32) * 0.75).round() as u32;
            self.current_kbps = reduced.clamp(self.min_kbps, self.max_kbps);
        } else if packet_loss_pct >= 1.5 || net_rtt_ms >= 140.0 {
            let reduced = ((self.current_kbps as f32) * 0.90).round() as u32;
            self.current_kbps = reduced.clamp(self.min_kbps, self.max_kbps);
        } else if packet_loss_pct < 0.5 && net_rtt_ms < 80.0 {
            let step = (self.max_kbps / 20).max(150);
            self.current_kbps = self.current_kbps.saturating_add(step).min(self.max_kbps);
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

    for row in 0..h {
        let src_row = row * s;
        let dst_row = row * w;
        for col in 0..w {
            let px = src_row + col * 4;
            let b = bgra[px] as i32;
            let g = bgra[px + 1] as i32;
            let r = bgra[px + 2] as i32;
            // BT.709 limited-range luma: Y = 16 + (47*R + 157*G + 16*B + 128) >> 8
            let y = 16 + ((47 * r + 157 * g + 16 * b + 128) >> 8);
            y_plane[dst_row + col] = y.clamp(16, 235) as u8;
        }
    }

    let mut uv_idx = 0usize;
    for row in (0..h).step_by(2) {
        let src_row0 = row * s;
        let src_row1 = (row + 1) * s;
        for col in (0..w).step_by(2) {
            let p00 = src_row0 + col * 4;
            let p01 = p00 + 4;
            let p10 = src_row1 + col * 4;
            let p11 = p10 + 4;

            let b = (bgra[p00] as i32 + bgra[p01] as i32 + bgra[p10] as i32 + bgra[p11] as i32 + 2) >> 2;
            let g = (bgra[p00 + 1] as i32 + bgra[p01 + 1] as i32 + bgra[p10 + 1] as i32 + bgra[p11 + 1] as i32 + 2) >> 2;
            let r = (bgra[p00 + 2] as i32 + bgra[p01 + 2] as i32 + bgra[p10 + 2] as i32 + bgra[p11 + 2] as i32 + 2) >> 2;

            // BT.709 limited-range chroma
            let u = 128 + ((-26 * r - 87 * g + 112 * b + 128) >> 8);
            let v = 128 + ((112 * r - 102 * g - 10 * b + 128) >> 8);
            uv_plane[uv_idx] = u.clamp(16, 240) as u8;
            uv_plane[uv_idx + 1] = v.clamp(16, 240) as u8;
            uv_idx += 2;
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

/// Returns true if an Annex-B H.264 access unit contains an IDR slice (5), SPS (7), or PPS (8).
pub fn is_idr_access_unit(bitstream: &[u8]) -> bool {
    split_annex_b_nals(bitstream).iter().any(|nal| {
        if nal.is_empty() {
            return false;
        }
        let nal_type = nal[0] & 0x1F;
        matches!(nal_type, 5 | 7 | 8)
    })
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

#[cfg(target_os = "windows")]
mod win {
    use super::*;
    use std::ffi::OsString;
    use std::os::windows::ffi::OsStringExt;
    use windows::core::{Interface, GUID};
    use windows::Win32::Media::MediaFoundation::{
        eAVEncCommonRateControlMode_CBR, eAVEncH264VProfile_Base,
        MFCreateMediaType, MFCreateMemoryBuffer, MFCreateSample, MFShutdown, MFStartup,
        MFTEnumEx, MFT_CATEGORY_VIDEO_ENCODER, MFT_ENUM_FLAG_ASYNCMFT, MFT_ENUM_FLAG_HARDWARE,
        MFT_ENUM_FLAG_SORTANDFILTER, MFT_ENUM_FLAG_SYNCMFT, MFT_MESSAGE_COMMAND_FLUSH,
        MFT_MESSAGE_NOTIFY_BEGIN_STREAMING, MFT_MESSAGE_NOTIFY_START_OF_STREAM,
        MFT_OUTPUT_DATA_BUFFER, MFT_REGISTER_TYPE_INFO, MFVideoFormat_H264, MFVideoFormat_NV12,
        MF_EVENT_FLAG_NO_WAIT, MF_MT_AVG_BITRATE, MF_MT_FRAME_RATE, MF_MT_FRAME_SIZE,
        MF_MT_INTERLACE_MODE, MF_MT_MAJOR_TYPE, MF_MT_MPEG2_PROFILE, MF_MT_PIXEL_ASPECT_RATIO,
        MF_MT_SUBTYPE, MF_MT_VIDEO_CHROMA_SITING, MF_MT_VIDEO_NOMINAL_RANGE,
        MF_MT_VIDEO_PRIMARIES, MF_MT_YUV_MATRIX, MF_TRANSFORM_ASYNC, MF_TRANSFORM_ASYNC_UNLOCK,
        MF_VERSION, MFMediaType_Video, IMFActivate, IMFMediaEventGenerator, IMFMediaType,
        IMFSample, IMFTransform, MFVideoInterlace_Progressive, MFVideoPrimaries_BT709,
        MFVideoTransferMatrix_BT709, MFNominalRange_16_235,
    };
    const MF_STARTUP_NOSOCKET: u32 = 0x1;
    const MFT_FRIENDLY_NAME_ATTRIBUTE: GUID = GUID::from_u128(0x314ffbae_5b41_4c95_9c19_4e7d586face3);
    const MF_E_TRANSFORM_STREAM_CHANGE_CODE: i32 = 0xC00D_6D61u32 as i32;
    const ME_TRANSFORM_NEED_INPUT: u32 = 601;
    const ME_TRANSFORM_HAVE_OUTPUT: u32 = 602;
    use windows::Win32::System::Com::{
        CoTaskMemFree, CoInitializeEx, COINIT_MULTITHREADED,
    };
    use windows::Win32::System::Variant::VARIANT;
    use windows::Win32::Media::MediaFoundation::ICodecAPI;

    // Standard Media Foundation ICodecAPI GUIDs
    const CODECAPI_AV_LOW_LATENCY_MODE: GUID = GUID::from_u128(0x9c27891a_ed7a_40e1_88e8_b22727a024ee);
    const CODECAPI_AV_ENC_COMMON_RATE_CONTROL_MODE: GUID = GUID::from_u128(0x1c0608e9_370c_4710_8a58_cb6181c42423);
    const CODECAPI_AV_ENC_COMMON_MEAN_BITRATE: GUID = GUID::from_u128(0xf7222374_2144_4815_b550_a37f8e12ee52);
    const CODECAPI_AV_ENC_MPV_DEFAULT_B_PICTURE_COUNT: GUID = GUID::from_u128(0x8d390aac_dc5c_4200_b57f_814d04babab2);
    const CODECAPI_AV_ENC_VIDEO_FORCE_KEY_FRAME: GUID = GUID::from_u128(0x398c1b98_8353_475a_9ef2_8f265d260345);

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

    pub struct MftH264Encoder {
        config: EncoderConfig,
        transform: IMFTransform,
        event_gen: Option<IMFMediaEventGenerator>,
        is_async: bool,
        codec_api: Option<ICodecAPI>,
        vendor: HardwareVendor,
        gpu_name: String,
        nv12_buf: Vec<u8>,
        cached_sps_pps: Vec<u8>,
        keyframe_gate: KeyframeGate,
        frame_index: u64,
        mf_started: bool,
    }

    fn extract_sps_pps_prefix(bitstream: &[u8]) -> Vec<u8> {
        let mut out = Vec::new();
        for nal in split_annex_b_nals(bitstream) {
            if nal.is_empty() {
                continue;
            }
            let nt = nal[0] & 0x1F;
            if nt == 7 || nt == 8 {
                out.extend_from_slice(&[0, 0, 0, 1]);
                out.extend_from_slice(nal);
            }
        }
        out
    }

    fn has_sps_pps(bitstream: &[u8]) -> bool {
        split_annex_b_nals(bitstream).iter().any(|nal| {
            !nal.is_empty() && matches!(nal[0] & 0x1F, 7 | 8)
        })
    }

    fn has_idr_slice(bitstream: &[u8]) -> bool {
        split_annex_b_nals(bitstream).iter().any(|nal| {
            !nal.is_empty() && (nal[0] & 0x1F) == 5
        })
    }

    fn configure_candidate_mft(
        chosen: &IMFActivate,
        gpu_name: &str,
        config: &EncoderConfig,
    ) -> Result<(IMFTransform, Option<IMFMediaEventGenerator>, bool, Option<ICodecAPI>), String> {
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

        let codec_api: Option<ICodecAPI> = transform.cast().ok();
        let w = config.width.max(16) & !1;
        let h = config.height.max(16) & !1;
        let fps = config.fps.clamp(15, 240);

        if let Some(api) = &codec_api {
            let low_lat = VARIANT::from(true);
            let _ = unsafe { api.SetValue(&CODECAPI_AV_LOW_LATENCY_MODE, &low_lat) };
            let zero_b = VARIANT::from(0u32);
            let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_MPV_DEFAULT_B_PICTURE_COUNT, &zero_b) };
            let cbr = VARIANT::from(eAVEncCommonRateControlMode_CBR.0 as u32);
            let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_COMMON_RATE_CONTROL_MODE, &cbr) };
            let bitrate = VARIANT::from(config.bitrate_kbps.saturating_mul(1000));
            let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_COMMON_MEAN_BITRATE, &bitrate) };
        }

        // Output media type: H.264 (strict core attrs, optional profile fallback)
        let out_mt: IMFMediaType = unsafe { MFCreateMediaType() }
            .map_err(|e| format!("MFCreateMediaType out failed: {e}"))?;
        unsafe {
            out_mt
                .SetGUID(&MF_MT_MAJOR_TYPE, &MFMediaType_Video)
                .and_then(|_| out_mt.SetGUID(&MF_MT_SUBTYPE, &MFVideoFormat_H264))
                .and_then(|_| out_mt.SetUINT32(&MF_MT_AVG_BITRATE, config.bitrate_kbps.saturating_mul(1000)))
                .and_then(|_| out_mt.SetUINT64(&MF_MT_FRAME_SIZE, pack_u64(w, h)))
                .and_then(|_| out_mt.SetUINT64(&MF_MT_FRAME_RATE, pack_u64(fps, 1)))
                .and_then(|_| out_mt.SetUINT64(&MF_MT_PIXEL_ASPECT_RATIO, pack_u64(1, 1)))
                .and_then(|_| out_mt.SetUINT32(&MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive.0 as u32))
                .map_err(|e| format!("Set out_mt core attrs failed: {e}"))?;
            let _ = out_mt.SetUINT32(&MF_MT_MPEG2_PROFILE, eAVEncH264VProfile_Base.0 as u32);
            transform
                .SetOutputType(0, &out_mt, 0)
                .map_err(|e| format!("SetOutputType H.264 failed for {gpu_name}: {e}"))?;
        }

        // Input media type: NV12 (optional color metadata never breaks init)
        let in_mt: IMFMediaType = unsafe { MFCreateMediaType() }
            .map_err(|e| format!("MFCreateMediaType in failed: {e}"))?;
        unsafe {
            in_mt
                .SetGUID(&MF_MT_MAJOR_TYPE, &MFMediaType_Video)
                .and_then(|_| in_mt.SetGUID(&MF_MT_SUBTYPE, &MFVideoFormat_NV12))
                .and_then(|_| in_mt.SetUINT64(&MF_MT_FRAME_SIZE, pack_u64(w, h)))
                .and_then(|_| in_mt.SetUINT64(&MF_MT_FRAME_RATE, pack_u64(fps, 1)))
                .and_then(|_| in_mt.SetUINT64(&MF_MT_PIXEL_ASPECT_RATIO, pack_u64(1, 1)))
                .and_then(|_| in_mt.SetUINT32(&MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive.0 as u32))
                .map_err(|e| format!("Set in_mt core attrs failed: {e}"))?;
            let _ = in_mt.SetUINT32(&MF_MT_VIDEO_PRIMARIES, MFVideoPrimaries_BT709.0 as u32);
            let _ = in_mt.SetUINT32(&MF_MT_YUV_MATRIX, MFVideoTransferMatrix_BT709.0 as u32);
            let _ = in_mt.SetUINT32(&MF_MT_VIDEO_NOMINAL_RANGE, MFNominalRange_16_235.0 as u32);
            let _ = in_mt.SetUINT32(&MF_MT_VIDEO_CHROMA_SITING, 1);
            transform
                .SetInputType(0, &in_mt, 0)
                .map_err(|e| format!("SetInputType NV12 failed for {gpu_name}: {e}"))?;
        }

        unsafe {
            let _ = transform.ProcessMessage(MFT_MESSAGE_NOTIFY_BEGIN_STREAMING, 0);
            let _ = transform.ProcessMessage(MFT_MESSAGE_NOTIFY_START_OF_STREAM, 0);
        }

        Ok((transform, event_gen, is_async, codec_api))
    }

    impl MftH264Encoder {
        pub fn new(config: EncoderConfig) -> Result<Self, String> {
            unsafe {
                let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
                MFStartup(MF_VERSION, MF_STARTUP_NOSOCKET)
                    .map_err(|e| format!("MFStartup failed: {e}"))?;
            }

            let out_type = MFT_REGISTER_TYPE_INFO {
                guidMajorType: MFMediaType_Video,
                guidSubtype: MFVideoFormat_H264,
            };

            let mut candidates: Vec<(HardwareVendor, String, IMFActivate)> = Vec::new();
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
                            candidates.push((vendor, name, act.clone()));
                        }
                    }
                    unsafe { CoTaskMemFree(Some(pp_activate as *const core::ffi::c_void)) };
                }
            }

            candidates.sort_by_key(|(v, _, _)| vendor_priority(*v));
            let mut normalized_cfg = config;
            normalized_cfg.width = normalized_cfg.width.max(16) & !1;
            normalized_cfg.height = normalized_cfg.height.max(16) & !1;

            let mut errors: Vec<String> = Vec::new();
            for (vendor, gpu_name, chosen) in candidates {
                match configure_candidate_mft(&chosen, &gpu_name, &normalized_cfg) {
                    Ok((transform, event_gen, is_async, codec_api)) => {
                        return Ok(Self {
                            keyframe_gate: KeyframeGate::new(normalized_cfg.keyframe_cooldown_ms),
                            config: normalized_cfg,
                            transform,
                            event_gen,
                            is_async,
                            codec_api,
                            vendor,
                            gpu_name,
                            nv12_buf: Vec::new(),
                            cached_sps_pps: Vec::new(),
                            frame_index: 0,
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

        pub fn active_vendor(&self) -> HardwareVendor {
            self.vendor
        }

        pub fn active_gpu_name(&self) -> &str {
            &self.gpu_name
        }

        pub fn set_bitrate_kbps(&mut self, kbps: u32) {
            let clamped = kbps.clamp(400, 50_000);
            self.config.bitrate_kbps = clamped;
            if let Some(api) = &self.codec_api {
                let bitrate = VARIANT::from(clamped.saturating_mul(1000));
                let _ = unsafe { api.SetValue(&CODECAPI_AV_ENC_COMMON_MEAN_BITRATE, &bitrate) };
            }
        }

        pub fn request_idr(&mut self, now_ms: u64) -> bool {
            if !self.keyframe_gate.allow_idr(now_ms) {
                return false;
            }
            if let Some(api) = &self.codec_api {
                let force = VARIANT::from(1u32);
                return unsafe { api.SetValue(&CODECAPI_AV_ENC_VIDEO_FORCE_KEY_FRAME, &force) }.is_ok();
            }
            false
        }

        fn drain_one_output(&mut self) -> Option<Vec<u8>> {
            let stream_info = unsafe { self.transform.GetOutputStreamInfo(0) }.unwrap_or_default();
            let make_out_sample = |sz: u32, flags: u32| -> Option<IMFSample> {
                if (flags & 0x100) != 0 {
                    return None;
                }
                let s = unsafe { MFCreateSample() }.ok()?;
                let cap = sz.max(128 * 1024);
                let b = unsafe { MFCreateMemoryBuffer(cap) }.ok()?;
                unsafe {
                    let _ = s.AddBuffer(&b);
                }
                Some(s)
            };

            for retry in 0..2 {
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
                    Err(e) if e.code().0 == MF_E_TRANSFORM_STREAM_CHANGE_CODE && retry == 0 => {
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

        pub fn encode_bgra(
            &mut self,
            frame: &CapturedFrame,
            _now_ms: u64,
        ) -> Result<Option<EncodedAccessUnit>, String> {
            let started = Instant::now();
            let fw = frame.width.max(16) & !1;
            let fh = frame.height.max(16) & !1;
            if fw != self.config.width || fh != self.config.height {
                let mut new_cfg = self.config.clone();
                new_cfg.width = fw;
                new_cfg.height = fh;
                if let Ok(rebuilt) = Self::new(new_cfg) {
                    *self = rebuilt;
                }
            }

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
            }

            let dur_100ns = (10_000_000u64) / (self.config.fps.max(1) as u64);
            let pts_100ns = self.frame_index.saturating_mul(dur_100ns);
            let pts_90khz = (pts_100ns.saturating_mul(90_000)) / 10_000_000;
            self.frame_index = self.frame_index.saturating_add(1);

            unsafe {
                let _ = sample.SetSampleTime(pts_100ns as i64);
                let _ = sample.SetSampleDuration(dur_100ns as i64);
            }

            let mut produced: Option<Vec<u8>> = None;
            if self.is_async {
                if let Some(eg) = self.event_gen.clone() {
                    let mut input_fed = false;
                    for _ in 0..8 {
                        let ev = match unsafe { eg.GetEvent(MF_EVENT_FLAG_NO_WAIT) } {
                            Ok(e) => e,
                            Err(_) => break,
                        };
                        let ev_type = unsafe { ev.GetType() }.unwrap_or(0);
                        if ev_type == ME_TRANSFORM_NEED_INPUT && !input_fed {
                            if unsafe { self.transform.ProcessInput(0, &sample, 0) }.is_ok() {
                                input_fed = true;
                            }
                        } else if ev_type == ME_TRANSFORM_HAVE_OUTPUT {
                            if let Some(bytes) = self.drain_one_output() {
                                if !bytes.is_empty() {
                                    produced = Some(bytes);
                                }
                            }
                        }
                    }
                    if !input_fed {
                        let _ = unsafe { self.transform.ProcessInput(0, &sample, 0) };
                    }
                    if produced.is_none() {
                        if let Some(bytes) = self.drain_one_output() {
                            if !bytes.is_empty() {
                                produced = Some(bytes);
                            }
                        }
                    }
                }
            } else {
                if let Err(e) = unsafe { self.transform.ProcessInput(0, &sample, 0) } {
                    return Err(format!("MFT ProcessInput failed: {e}"));
                }
                produced = self.drain_one_output();
            }

            match produced {
                Some(mut data) if !data.is_empty() => {
                    if has_sps_pps(&data) {
                        self.cached_sps_pps = extract_sps_pps_prefix(&data);
                    } else if has_idr_slice(&data) && !self.cached_sps_pps.is_empty() {
                        let mut merged = Vec::with_capacity(self.cached_sps_pps.len() + data.len());
                        merged.extend_from_slice(&self.cached_sps_pps);
                        merged.extend_from_slice(&data);
                        data = merged;
                    }
                    Ok(Some(EncodedAccessUnit {
                        is_keyframe: is_idr_access_unit(&data),
                        data,
                        pts_90khz,
                        encode_ms: started.elapsed().as_secs_f32() * 1000.0,
                    }))
                }
                _ => Ok(None),
            }
        }
    }

    impl Drop for MftH264Encoder {
        fn drop(&mut self) {
            if self.mf_started {
                unsafe {
                    let _ = self.transform.ProcessMessage(MFT_MESSAGE_COMMAND_FLUSH, 0);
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
        frame_index: u64,
        nv12_buf: Vec<u8>,
    }

    impl MftH264Encoder {
        pub fn new(config: EncoderConfig) -> Result<Self, String> {
            Ok(Self {
                keyframe_gate: KeyframeGate::new(config.keyframe_cooldown_ms),
                config,
                force_next_idr: true,
                frame_index: 0,
                nv12_buf: Vec::new(),
            })
        }

        pub fn active_vendor(&self) -> HardwareVendor {
            HardwareVendor::FallbackStub
        }

        pub fn active_gpu_name(&self) -> &str {
            "NonWindows-Stub"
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
            let pts_90khz = self
                .frame_index
                .saturating_mul((90_000u64) / (self.config.fps.max(1) as u64));
            self.frame_index = self.frame_index.saturating_add(1);
            Ok(Some(EncodedAccessUnit {
                data,
                is_keyframe: is_idr,
                pts_90khz,
                encode_ms: started.elapsed().as_secs_f32() * 1000.0,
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

        let p_frame = [0, 0, 0, 1, 0x41, 0x9A];
        assert!(!is_idr_access_unit(&p_frame));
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
}
