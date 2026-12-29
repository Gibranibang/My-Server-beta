use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RouteTier {
    Lan,
    P2p,
    Relay,
    Unknown,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StreamStatsSnapshot {
    pub route_tier: RouteTier,
    pub capture_ms: f32,
    pub encode_ms: f32,
    pub net_rtt_ms: f32,
    pub jitter_ms: f32,
    pub packet_loss_pct: f32,
    pub decode_ms: f32,
    pub render_ms: f32,
    pub fps: f32,
    pub bitrate_kbps: u32,
    pub dropped_frames: u64,
    pub active_codec: String,
    pub active_gpu: String,
    pub timestamp_ms: u64,
}

impl StreamStatsSnapshot {
    pub fn total_estimated_latency_ms(&self) -> f32 {
        let one_way_net = (self.net_rtt_ms.max(0.0)) * 0.5;
        self.capture_ms.max(0.0)
            + self.encode_ms.max(0.0)
            + one_way_net
            + self.decode_ms.max(0.0)
            + self.render_ms.max(0.0)
    }
}
