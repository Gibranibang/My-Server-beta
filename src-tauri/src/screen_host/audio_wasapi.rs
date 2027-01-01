//! WASAPI Loopback audio capture and pure-Rust Opus (`mousiki`) encoder.
//!
//! Captures Windows default render audio at 48 kHz stereo (`10-20 ms` frames), supports optional
//! local speaker mute with guaranteed restoration on stop/drop, and automatically recovers when
//! the user switches their default Windows audio output device mid-stream.

use mousiki::{Application, Bitrate, Channels, Encoder as MousikiEncoder};

pub const OPUS_SAMPLE_RATE: u32 = 48_000;
pub const OPUS_CHANNELS: usize = 2;

#[derive(Debug, Clone)]
pub struct AudioConfig {
    pub sample_rate: u32,
    pub channels: usize,
    pub frame_ms: u32,
    pub bitrate_bps: i32,
    pub mute_local_speaker: bool,
}

impl Default for AudioConfig {
    fn default() -> Self {
        Self {
            sample_rate: OPUS_SAMPLE_RATE,
            channels: OPUS_CHANNELS,
            frame_ms: 20,
            bitrate_bps: 128_000,
            mute_local_speaker: false,
        }
    }
}

#[derive(Debug, Clone)]
pub struct EncodedAudioPacket {
    pub data: Vec<u8>,
    pub pts_48khz: u64,
    pub samples_per_channel: usize,
}

/// Stateful linear resampler preserving fractional phase across chunk boundaries
/// to avoid clicks, pops, and drift when converting e.g. 44.1 kHz -> 48 kHz.
#[derive(Debug, Clone)]
pub struct ContinuousResampler {
    phase: f64,
    prev_l: f32,
    prev_r: f32,
    has_prev: bool,
    last_src_rate: u32,
    last_dst_rate: u32,
}

impl Default for ContinuousResampler {
    fn default() -> Self {
        Self::new()
    }
}

impl ContinuousResampler {
    pub fn new() -> Self {
        Self {
            phase: 0.0,
            prev_l: 0.0,
            prev_r: 0.0,
            has_prev: false,
            last_src_rate: 0,
            last_dst_rate: 0,
        }
    }

    pub fn reset(&mut self) {
        self.phase = 0.0;
        self.prev_l = 0.0;
        self.prev_r = 0.0;
        self.has_prev = false;
        self.last_src_rate = 0;
        self.last_dst_rate = 0;
    }

    pub fn process(
        &mut self,
        input: &[f32],
        src_rate: u32,
        src_channels: usize,
        dst_rate: u32,
    ) -> Vec<f32> {
        if input.is_empty() || src_channels == 0 || src_rate == 0 || dst_rate == 0 {
            return Vec::new();
        }
        let src_frames = input.len() / src_channels;
        if src_frames == 0 {
            return Vec::new();
        }

        if self.last_src_rate != src_rate || self.last_dst_rate != dst_rate {
            self.reset();
            self.last_src_rate = src_rate;
            self.last_dst_rate = dst_rate;
        }

        let mut stereo = Vec::with_capacity(src_frames * 2);
        for frame in 0..src_frames {
            let base = frame * src_channels;
            let l = input[base];
            let r = if src_channels >= 2 { input[base + 1] } else { l };
            stereo.push(l);
            stereo.push(r);
        }

        if src_rate == dst_rate {
            self.prev_l = stereo[(src_frames - 1) * 2];
            self.prev_r = stereo[(src_frames - 1) * 2 + 1];
            self.has_prev = true;
            self.phase = 0.0;
            return stereo;
        }

        let ratio = src_rate as f64 / dst_rate as f64;
        let max_out = ((src_frames as f64) / ratio).ceil() as usize + 2;
        let mut out = Vec::with_capacity(max_out * 2);
        let mut pos = self.phase;

        let sample_at = |idx: isize, prev_l: f32, prev_r: f32| -> (f32, f32) {
            if idx < 0 {
                (prev_l, prev_r)
            } else {
                let u = (idx as usize).min(src_frames - 1);
                (stereo[u * 2], stereo[u * 2 + 1])
            }
        };

        let limit = src_frames as f64;
        while pos < limit {
            let idx0 = pos.floor() as isize;
            let frac = (pos - idx0 as f64) as f32;
            let (l0, r0) = sample_at(idx0, self.prev_l, self.prev_r);
            let (l1, r1) = if idx0 + 1 < src_frames as isize {
                sample_at(idx0 + 1, self.prev_l, self.prev_r)
            } else {
                break;
            };
            out.push(l0 + (l1 - l0) * frac);
            out.push(r0 + (r1 - r0) * frac);
            pos += ratio;
        }

        self.phase = pos - limit;
        if self.phase < -1.0 {
            self.phase = 0.0;
        }
        self.prev_l = stereo[(src_frames - 1) * 2];
        self.prev_r = stereo[(src_frames - 1) * 2 + 1];
        self.has_prev = true;
        out
    }
}

/// Converts packed 24-bit little-endian signed PCM bytes into normalized `f32` samples.
pub fn decode_pcm_i24_le(bytes: &[u8], out: &mut Vec<f32>) {
    let samples = bytes.len() / 3;
    out.clear();
    out.reserve(samples);
    for i in 0..samples {
        let b0 = bytes[i * 3] as u32;
        let b1 = bytes[i * 3 + 1] as u32;
        let b2 = bytes[i * 3 + 2] as u32;
        let mut v = (b0 | (b1 << 8) | (b2 << 16)) as i32;
        if (v & 0x0080_0000) != 0 {
            v |= !0x00FF_FFFF;
        }
        out.push((v as f32) / 8_388_608.0);
    }
}

/// Resamples interleaved `f32` PCM from any device rate/channel count into 48 kHz stereo.
pub fn resample_interleaved_f32(
    input: &[f32],
    src_rate: u32,
    src_channels: usize,
    dst_rate: u32,
) -> Vec<f32> {
    if input.is_empty() || src_channels == 0 || src_rate == 0 || dst_rate == 0 {
        return Vec::new();
    }
    let src_frames = input.len() / src_channels;
    if src_frames == 0 {
        return Vec::new();
    }

    let mut stereo = Vec::with_capacity(src_frames * 2);
    for frame in 0..src_frames {
        let base = frame * src_channels;
        let l = input[base];
        let r = if src_channels >= 2 { input[base + 1] } else { l };
        stereo.push(l);
        stereo.push(r);
    }

    if src_rate == dst_rate {
        return stereo;
    }

    let ratio = src_rate as f64 / dst_rate as f64;
    let dst_frames = ((src_frames as f64) / ratio).round().max(1.0) as usize;
    let mut out = Vec::with_capacity(dst_frames * 2);
    for i in 0..dst_frames {
        let pos = (i as f64) * ratio;
        let idx0 = pos.floor() as usize;
        let idx1 = (idx0 + 1).min(src_frames - 1);
        let frac = (pos - idx0 as f64) as f32;
        let l0 = stereo[idx0 * 2];
        let r0 = stereo[idx0 * 2 + 1];
        let l1 = stereo[idx1 * 2];
        let r1 = stereo[idx1 * 2 + 1];
        out.push(l0 + (l1 - l0) * frac);
        out.push(r0 + (r1 - r0) * frac);
    }
    out
}

/// Pure-Rust Opus frame accumulator and encoder emitting exact 10 ms or 20 ms stereo frames.
pub struct OpusFrameEncoder {
    encoder: MousikiEncoder,
    frame_samples: usize,
    residual: Vec<f32>,
    pts_48khz: u64,
    scratch_packet: Vec<u8>,
}

impl OpusFrameEncoder {
    pub fn new(frame_ms: u32, bitrate_bps: i32) -> Result<Self, String> {
        let clamped_ms = if frame_ms <= 10 { 10 } else { 20 };
        let frame_samples = ((OPUS_SAMPLE_RATE as usize) * (clamped_ms as usize)) / 1000;
        let clamped_bps = bitrate_bps.clamp(32_000, 192_000);
        let encoder = MousikiEncoder::builder(
            OPUS_SAMPLE_RATE,
            Channels::Stereo,
            Application::LowDelay,
        )
        .bitrate(Bitrate::Bits(clamped_bps))
        .build()
        .map_err(|e| format!("Failed to initialize Opus encoder: {e:?}"))?;

        Ok(Self {
            encoder,
            frame_samples,
            residual: Vec::with_capacity(frame_samples * OPUS_CHANNELS * 4),
            pts_48khz: 0,
            scratch_packet: vec![0u8; 4000],
        })
    }

    pub fn frame_samples(&self) -> usize {
        self.frame_samples
    }

    pub fn reset_buffer(&mut self) {
        self.residual.clear();
    }

    pub fn push_pcm_stereo_48khz(&mut self, interleaved_f32: &[f32]) -> Result<Vec<EncodedAudioPacket>, String> {
        self.residual.extend_from_slice(interleaved_f32);
        let chunk_len = self.frame_samples * OPUS_CHANNELS;
        let mut packets = Vec::new();

        while self.residual.len() >= chunk_len {
            let frame_slice = &self.residual[..chunk_len];
            let written = self
                .encoder
                .encode_float(frame_slice, &mut self.scratch_packet)
                .map_err(|e| format!("Opus encode_float failed: {e:?}"))?;
            let pts = self.pts_48khz;
            self.pts_48khz = self.pts_48khz.saturating_add(self.frame_samples as u64);
            packets.push(EncodedAudioPacket {
                data: self.scratch_packet[..written].to_vec(),
                pts_48khz: pts,
                samples_per_channel: self.frame_samples,
            });
            self.residual.drain(..chunk_len);
        }

        Ok(packets)
    }
}

#[cfg(target_os = "windows")]
mod win {
    use super::*;
    use std::ffi::OsString;
    use std::os::windows::ffi::OsStringExt;
    use windows::core::Interface;
    use windows::Win32::Media::Audio::{
        eConsole, eRender, IAudioCaptureClient, IAudioClient, IMMDevice, IMMDeviceEnumerator,
        MMDeviceEnumerator, AUDCLNT_BUFFERFLAGS_SILENT, AUDCLNT_E_DEVICE_INVALIDATED,
        AUDCLNT_E_SERVICE_NOT_RUNNING, AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_LOOPBACK,
        WAVEFORMATEX, WAVEFORMATEXTENSIBLE,
    };
    use windows::Win32::Media::Audio::Endpoints::IAudioEndpointVolume;
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CoTaskMemFree, CLSCTX_ALL, COINIT_MULTITHREADED,
    };

    const WAVE_FORMAT_IEEE_FLOAT_TAG: u16 = 0x0003;
    const WAVE_FORMAT_EXTENSIBLE_TAG: u16 = 0xFFFE;

    #[derive(Debug, Clone, Copy, PartialEq, Eq)]
    enum PcmSampleFormat {
        Float32,
        Int16,
        Int24Packed,
        Int32,
    }

    pub struct WasapiLoopbackCapture {
        config: AudioConfig,
        audio_client: Option<IAudioClient>,
        capture_client: Option<IAudioCaptureClient>,
        endpoint_volume: Option<IAudioEndpointVolume>,
        original_muted: Option<bool>,
        active_device_id: String,
        src_rate: u32,
        src_channels: usize,
        sample_format: PcmSampleFormat,
        resampler: ContinuousResampler,
        pcm_scratch: Vec<f32>,
        opus: OpusFrameEncoder,
        last_device_check: std::time::Instant,
        retry_attempt: u32,
        next_retry_at: Option<std::time::Instant>,
    }

    impl WasapiLoopbackCapture {
        pub fn new(config: AudioConfig) -> Result<Self, String> {
            unsafe {
                let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            }
            let opus = OpusFrameEncoder::new(config.frame_ms, config.bitrate_bps)?;
            let mut cap = Self {
                config,
                audio_client: None,
                capture_client: None,
                endpoint_volume: None,
                original_muted: None,
                active_device_id: String::new(),
                src_rate: OPUS_SAMPLE_RATE,
                src_channels: OPUS_CHANNELS,
                sample_format: PcmSampleFormat::Float32,
                resampler: ContinuousResampler::new(),
                pcm_scratch: Vec::new(),
                opus,
                last_device_check: std::time::Instant::now(),
                retry_attempt: 0,
                next_retry_at: None,
            };
            cap.init_default_device()?;
            Ok(cap)
        }

        fn schedule_retry(&mut self) {
            let steps_ms = [250u64, 500, 1000, 2000, 5000];
            let idx = (self.retry_attempt as usize).min(steps_ms.len() - 1);
            self.retry_attempt = self.retry_attempt.saturating_add(1);
            self.next_retry_at = Some(
                std::time::Instant::now() + std::time::Duration::from_millis(steps_ms[idx]),
            );
        }

        fn can_retry_now(&self) -> bool {
            match self.next_retry_at {
                Some(t) => std::time::Instant::now() >= t,
                None => true,
            }
        }

        fn device_id_string(device: &IMMDevice) -> String {
            if let Ok(pwstr) = unsafe { device.GetId() } {
                if !pwstr.is_null() {
                    let mut len = 0usize;
                    unsafe {
                        while *pwstr.0.add(len) != 0 {
                            len += 1;
                        }
                        let s = OsString::from_wide(core::slice::from_raw_parts(pwstr.0, len))
                            .to_string_lossy()
                            .into_owned();
                        CoTaskMemFree(Some(pwstr.0 as *const core::ffi::c_void));
                        return s;
                    }
                }
            }
            String::new()
        }

        fn init_default_device(&mut self) -> Result<(), String> {
            self.restore_local_mute();
            self.audio_client = None;
            self.capture_client = None;
            self.endpoint_volume = None;

            let enumerator: IMMDeviceEnumerator =
                unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL) }
                    .map_err(|e| format!("MMDeviceEnumerator failed: {e}"))?;
            let device = unsafe { enumerator.GetDefaultAudioEndpoint(eRender, eConsole) }
                .map_err(|e| format!("GetDefaultAudioEndpoint failed: {e}"))?;
            self.active_device_id = Self::device_id_string(&device);

            let client: IAudioClient = unsafe { device.Activate(CLSCTX_ALL, None) }
                .map_err(|e| format!("Activate IAudioClient failed: {e}"))?;
            let mix_ptr = unsafe { client.GetMixFormat() }
                .map_err(|e| format!("GetMixFormat failed: {e}"))?;
            let mix_fmt: &WAVEFORMATEX = unsafe { &*mix_ptr };
            self.src_rate = mix_fmt.nSamplesPerSec.max(8_000);
            self.src_channels = (mix_fmt.nChannels as usize).max(1);
            let is_float = if mix_fmt.wFormatTag == WAVE_FORMAT_EXTENSIBLE_TAG {
                let ext = unsafe { &*(mix_ptr as *const WAVEFORMATEXTENSIBLE) };
                ext.SubFormat.data1 == 3 // KSDATAFORMAT_SUBTYPE_IEEE_FLOAT
            } else {
                mix_fmt.wFormatTag == WAVE_FORMAT_IEEE_FLOAT_TAG
            };
            self.sample_format = if is_float {
                PcmSampleFormat::Float32
            } else if mix_fmt.wBitsPerSample == 24 {
                PcmSampleFormat::Int24Packed
            } else if mix_fmt.wBitsPerSample == 32 {
                PcmSampleFormat::Int32
            } else {
                PcmSampleFormat::Int16
            };

            let buffer_duration_100ns = 1_000_000i64; // 100 ms
            let init_res = unsafe {
                client.Initialize(
                    AUDCLNT_SHAREMODE_SHARED,
                    AUDCLNT_STREAMFLAGS_LOOPBACK,
                    buffer_duration_100ns,
                    0,
                    mix_ptr,
                    None,
                )
            };
            unsafe { CoTaskMemFree(Some(mix_ptr as *const core::ffi::c_void)) };
            init_res.map_err(|e| format!("IAudioClient::Initialize loopback failed: {e}"))?;

            let capture: IAudioCaptureClient = unsafe { client.GetService() }
                .map_err(|e| format!("GetService IAudioCaptureClient failed: {e}"))?;
            unsafe { client.Start() }.map_err(|e| format!("IAudioClient::Start failed: {e}"))?;

            if let Ok(vol) = unsafe { device.Activate::<IAudioEndpointVolume>(CLSCTX_ALL, None) } {
                let orig = unsafe { vol.GetMute() }.ok().map(|b| b.as_bool());
                self.original_muted = orig;
                if self.config.mute_local_speaker {
                    let _ = unsafe { vol.SetMute(true, core::ptr::null()) };
                }
                self.endpoint_volume = Some(vol);
            }

            self.audio_client = Some(client);
            self.capture_client = Some(capture);
            self.opus.reset_buffer();
            self.resampler.reset();
            self.retry_attempt = 0;
            self.next_retry_at = None;
            Ok(())
        }

        pub fn set_mute_local_speaker(&mut self, mute: bool) {
            self.config.mute_local_speaker = mute;
            if let Some(vol) = &self.endpoint_volume {
                if mute {
                    if self.original_muted.is_none() {
                        self.original_muted = unsafe { vol.GetMute() }.ok().map(|b| b.as_bool());
                    }
                    let _ = unsafe { vol.SetMute(true, core::ptr::null()) };
                } else {
                    self.restore_local_mute();
                }
            }
        }

        pub fn restore_local_mute(&mut self) {
            if let (Some(vol), Some(orig)) = (&self.endpoint_volume, self.original_muted.take()) {
                let _ = unsafe { vol.SetMute(orig, core::ptr::null()) };
            }
        }

        fn check_device_changed(&mut self) -> bool {
            if self.last_device_check.elapsed() < std::time::Duration::from_secs(2) {
                return false;
            }
            self.last_device_check = std::time::Instant::now();
            if let Ok(enumerator) =
                unsafe { CoCreateInstance::<_, IMMDeviceEnumerator>(&MMDeviceEnumerator, None, CLSCTX_ALL) }
            {
                if let Ok(dev) = unsafe { enumerator.GetDefaultAudioEndpoint(eRender, eConsole) } {
                    let id = Self::device_id_string(&dev);
                    return !id.is_empty() && !self.active_device_id.is_empty() && id != self.active_device_id;
                }
            }
            false
        }

        pub fn poll_packets(&mut self) -> Result<Vec<EncodedAudioPacket>, String> {
            if self.check_device_changed() {
                if self.init_default_device().is_err() {
                    self.schedule_retry();
                }
                return Ok(Vec::new());
            }

            if self.capture_client.is_none() {
                if self.can_retry_now() && self.init_default_device().is_err() {
                    self.schedule_retry();
                }
                return Ok(Vec::new());
            }

            let cap = match self.capture_client.as_ref() {
                Some(c) => c.clone(),
                None => return Ok(Vec::new()),
            };

            let mut out_packets = Vec::new();
            loop {
                let next_frames = match unsafe { cap.GetNextPacketSize() } {
                    Ok(n) => n,
                    Err(e) => {
                        let code = e.code();
                        if code == AUDCLNT_E_DEVICE_INVALIDATED || code == AUDCLNT_E_SERVICE_NOT_RUNNING {
                            if self.init_default_device().is_err() {
                                self.schedule_retry();
                            }
                            return Ok(out_packets);
                        }
                        return Err(format!("GetNextPacketSize failed: {e}"));
                    }
                };
                if next_frames == 0 {
                    break;
                }

                let mut data_ptr: *mut u8 = core::ptr::null_mut();
                let mut num_frames: u32 = 0;
                let mut flags: u32 = 0;
                let buf_res = unsafe { cap.GetBuffer(&mut data_ptr, &mut num_frames, &mut flags, None, None) };
                if let Err(e) = buf_res {
                    let code = e.code();
                    if code == AUDCLNT_E_DEVICE_INVALIDATED || code == AUDCLNT_E_SERVICE_NOT_RUNNING {
                        if self.init_default_device().is_err() {
                            self.schedule_retry();
                        }
                        return Ok(out_packets);
                    }
                    return Err(format!("GetBuffer failed: {e}"));
                }

                let sample_count = (num_frames as usize) * self.src_channels;
                if (flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32) != 0 || data_ptr.is_null() {
                    self.pcm_scratch.clear();
                    self.pcm_scratch.resize(sample_count, 0.0f32);
                } else {
                    match self.sample_format {
                        PcmSampleFormat::Float32 => {
                            let slice = unsafe {
                                core::slice::from_raw_parts(data_ptr as *const f32, sample_count)
                            };
                            self.pcm_scratch.clear();
                            self.pcm_scratch.extend_from_slice(slice);
                        }
                        PcmSampleFormat::Int16 => {
                            let slice = unsafe {
                                core::slice::from_raw_parts(data_ptr as *const i16, sample_count)
                            };
                            self.pcm_scratch.clear();
                            self.pcm_scratch
                                .extend(slice.iter().map(|&s| (s as f32) / 32768.0));
                        }
                        PcmSampleFormat::Int24Packed => {
                            let bytes = unsafe {
                                core::slice::from_raw_parts(data_ptr, sample_count * 3)
                            };
                            decode_pcm_i24_le(bytes, &mut self.pcm_scratch);
                        }
                        PcmSampleFormat::Int32 => {
                            let slice = unsafe {
                                core::slice::from_raw_parts(data_ptr as *const i32, sample_count)
                            };
                            self.pcm_scratch.clear();
                            self.pcm_scratch
                                .extend(slice.iter().map(|&s| (s as f32) / 2_147_483_648.0));
                        }
                    }
                }

                let _ = unsafe { cap.ReleaseBuffer(num_frames) };

                let resampled = self.resampler.process(
                    &self.pcm_scratch,
                    self.src_rate,
                    self.src_channels,
                    OPUS_SAMPLE_RATE,
                );
                if !resampled.is_empty() {
                    let encoded = self.opus.push_pcm_stereo_48khz(&resampled)?;
                    out_packets.extend(encoded);
                }
            }
            Ok(out_packets)
        }
    }

    impl Drop for WasapiLoopbackCapture {
        fn drop(&mut self) {
            self.restore_local_mute();
            if let Some(client) = &self.audio_client {
                let _ = unsafe { client.Stop() };
            }
        }
    }
}

#[cfg(not(target_os = "windows"))]
mod win {
    use super::*;

    pub struct WasapiLoopbackCapture {
        config: AudioConfig,
        opus: OpusFrameEncoder,
    }

    impl WasapiLoopbackCapture {
        pub fn new(config: AudioConfig) -> Result<Self, String> {
            let opus = OpusFrameEncoder::new(config.frame_ms, config.bitrate_bps)?;
            Ok(Self { config, opus })
        }

        pub fn set_mute_local_speaker(&mut self, mute: bool) {
            self.config.mute_local_speaker = mute;
        }

        pub fn restore_local_mute(&mut self) {}

        pub fn poll_packets(&mut self) -> Result<Vec<EncodedAudioPacket>, String> {
            let silence = vec![0.0f32; self.opus.frame_samples() * OPUS_CHANNELS];
            self.opus.push_pcm_stereo_48khz(&silence)
        }
    }
}

pub use win::WasapiLoopbackCapture;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resample_converts_mono_44100_to_stereo_48000() {
        let mono_44k = vec![0.25f32; 441];
        let stereo_48k = resample_interleaved_f32(&mono_44k, 44_100, 1, 48_000);
        assert_eq!(stereo_48k.len() % 2, 0);
        assert_eq!(stereo_48k.len() / 2, 480);
        assert!((stereo_48k[0] - 0.25).abs() < 1e-4);
        assert!((stereo_48k[1] - 0.25).abs() < 1e-4);
    }

    #[test]
    fn opus_frame_encoder_emits_20ms_packets() {
        let mut enc = OpusFrameEncoder::new(20, 128_000).expect("opus encoder");
        assert_eq!(enc.frame_samples(), 960);
        let half = vec![0.0f32; 480 * 2];
        assert!(enc.push_pcm_stereo_48khz(&half).unwrap().is_empty());
        let pkts = enc.push_pcm_stereo_48khz(&half).unwrap();
        assert_eq!(pkts.len(), 1);
        assert_eq!(pkts[0].pts_48khz, 0);
        assert!(!pkts[0].data.is_empty());
    }

    #[test]
    fn continuous_resampler_preserves_phase_across_chunks() {
        let mut r = ContinuousResampler::new();
        let a: Vec<f32> = (0..441).map(|i| (i as f32) / 441.0).collect();
        let b: Vec<f32> = (441..882).map(|i| (i as f32) / 441.0).collect();
        let out_a = r.process(&a, 44_100, 1, 48_000);
        let out_b = r.process(&b, 44_100, 1, 48_000);
        assert!(!out_a.is_empty());
        assert!(!out_b.is_empty());
        let last_a = out_a[out_a.len() - 2];
        let first_b = out_b[0];
        assert!(first_b >= last_a && (first_b - last_a) < 0.05);
    }

    #[test]
    fn decode_pcm_i24_le_handles_pos_and_neg_samples() {
        let mut out = Vec::new();
        // 0x000000 = 0.0, 0x400000 = +0.5, 0xC00000 = -0.5
        decode_pcm_i24_le(&[0x00, 0x00, 0x00, 0x00, 0x00, 0x40, 0x00, 0x00, 0xC0], &mut out);
        assert_eq!(out.len(), 3);
        assert!((out[0] - 0.0).abs() < 1e-5);
        assert!((out[1] - 0.5).abs() < 1e-5);
        assert!((out[2] + 0.5).abs() < 1e-5);
    }
}
