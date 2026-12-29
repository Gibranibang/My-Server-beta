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

    pub struct WasapiLoopbackCapture {
        config: AudioConfig,
        audio_client: Option<IAudioClient>,
        capture_client: Option<IAudioCaptureClient>,
        endpoint_volume: Option<IAudioEndpointVolume>,
        original_muted: Option<bool>,
        active_device_id: String,
        src_rate: u32,
        src_channels: usize,
        is_float: bool,
        opus: OpusFrameEncoder,
        last_device_check: std::time::Instant,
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
                is_float: true,
                opus,
                last_device_check: std::time::Instant::now(),
            };
            cap.init_default_device()?;
            Ok(cap)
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
            self.is_float = if mix_fmt.wFormatTag == WAVE_FORMAT_EXTENSIBLE_TAG {
                let ext = unsafe { &*(mix_ptr as *const WAVEFORMATEXTENSIBLE) };
                ext.SubFormat.data1 == 3 // KSDATAFORMAT_SUBTYPE_IEEE_FLOAT
            } else {
                mix_fmt.wFormatTag == WAVE_FORMAT_IEEE_FLOAT_TAG || mix_fmt.wBitsPerSample == 32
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
                let _ = self.init_default_device();
                return Ok(Vec::new());
            }

            let cap = match self.capture_client.as_ref() {
                Some(c) => c,
                None => {
                    let _ = self.init_default_device();
                    return Ok(Vec::new());
                }
            };

            let mut out_packets = Vec::new();
            loop {
                let next_frames = match unsafe { cap.GetNextPacketSize() } {
                    Ok(n) => n,
                    Err(e) => {
                        let code = e.code();
                        if code == AUDCLNT_E_DEVICE_INVALIDATED || code == AUDCLNT_E_SERVICE_NOT_RUNNING {
                            let _ = self.init_default_device();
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
                        let _ = self.init_default_device();
                        return Ok(out_packets);
                    }
                    return Err(format!("GetBuffer failed: {e}"));
                }

                let sample_count = (num_frames as usize) * self.src_channels;
                let pcm_f32: Vec<f32> = if (flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32) != 0 || data_ptr.is_null() {
                    vec![0.0f32; sample_count]
                } else if self.is_float {
                    let slice = unsafe { core::slice::from_raw_parts(data_ptr as *const f32, sample_count) };
                    slice.to_vec()
                } else {
                    let slice = unsafe { core::slice::from_raw_parts(data_ptr as *const i16, sample_count) };
                    slice.iter().map(|&s| (s as f32) / 32768.0).collect()
                };

                let _ = unsafe { cap.ReleaseBuffer(num_frames) };

                let resampled =
                    resample_interleaved_f32(&pcm_f32, self.src_rate, self.src_channels, OPUS_SAMPLE_RATE);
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
}
