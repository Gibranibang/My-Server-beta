use myserver_stream_proto::{
    clamp_norm_f32, clamp_rel_delta, clamp_scroll_delta, normalize_pin, sanitize_unicode_text,
    validate_pin, AndroidNavAction, DeadManWatchdog, InputCodecError, InputEvent, InputPacket,
    MonitorInfo, MouseButton, PermissionMode, PlatformKind, RouteTier, SecurityError,
    SelfMirrorGuard, SignalingMessage, StreamStatsSnapshot, StreamTargetInfo, TargetKind,
    TouchAction, TrustedDeviceClaim, DEFAULT_DEAD_MAN_TIMEOUT_MS, INPUT_PACKET_VERSION,
    MAX_REL_DELTA, MAX_SCROLL_DELTA, MAX_UNICODE_TEXT_BYTES, PROTOCOL_VERSION,
};

#[test]
fn input_packet_roundtrip_all_variants() {
    let cases = vec![
        InputEvent::MoveRel { dx: -42, dy: 120 },
        InputEvent::MoveAbs {
            x_norm: 32768,
            y_norm: 65535,
        },
        InputEvent::MouseBtn {
            button: MouseButton::Right,
            pressed: true,
        },
        InputEvent::Scroll { dx: -15, dy: 120 },
        InputEvent::KeyScancode {
            scancode: 0x001E,
            pressed: true,
            extended: true,
        },
        InputEvent::UnicodeText {
            text: "Halo dunia!".to_string(),
        },
        InputEvent::TouchPoint {
            pointer_id: 2,
            action: TouchAction::Move,
            x_norm: 1000,
            y_norm: 2000,
            pressure: 180,
        },
        InputEvent::AndroidNav {
            action: AndroidNavAction::Recents,
        },
        InputEvent::GamepadState {
            controller_id: 0,
            buttons: 0x1041,
            lt: 12,
            rt: 255,
            lx: -32768,
            ly: 16384,
            rx: 0,
            ry: 32767,
        },
        InputEvent::InputHeartbeat,
        InputEvent::ReleaseAll,
    ];

    for (idx, event) in cases.into_iter().enumerate() {
        let pkt = InputPacket::new(idx as u32 + 1, event);
        let raw = pkt.encode().expect("encode should succeed");
        let decoded = InputPacket::decode(&raw).expect("decode should succeed");
        assert_eq!(decoded, pkt);
        assert_eq!(decoded.version, INPUT_PACKET_VERSION);
    }
}

#[test]
fn input_clamping_and_unicode_sanitization() {
    assert_eq!(clamp_norm_f32(f32::NAN), 0);
    assert_eq!(clamp_norm_f32(-0.5), 0);
    assert_eq!(clamp_norm_f32(1.5), u16::MAX);
    assert_eq!(clamp_rel_delta(99999), MAX_REL_DELTA);
    assert_eq!(clamp_rel_delta(-99999), -MAX_REL_DELTA);
    assert_eq!(clamp_scroll_delta(99999), MAX_SCROLL_DELTA);
    assert_eq!(clamp_scroll_delta(-99999), -MAX_SCROLL_DELTA);

    let dirty = "ab\x00\x1f\x7fcd";
    assert_eq!(sanitize_unicode_text(dirty), "abcd");

    let long_utf8 = "é".repeat(MAX_UNICODE_TEXT_BYTES);
    let truncated = sanitize_unicode_text(&long_utf8);
    assert!(truncated.len() <= MAX_UNICODE_TEXT_BYTES);
    assert!(truncated.is_char_boundary(truncated.len()));

    let clamped_pkt = InputPacket::new(
        7,
        InputEvent::MoveRel {
            dx: MAX_REL_DELTA + 500,
            dy: -(MAX_REL_DELTA + 500),
        },
    );
    let raw = clamped_pkt.encode().expect("encode should clamp");
    let decoded = InputPacket::decode(&raw).expect("decode should succeed");
    assert_eq!(
        decoded.event,
        InputEvent::MoveRel {
            dx: MAX_REL_DELTA,
            dy: -MAX_REL_DELTA,
        }
    );
}

#[test]
fn input_codec_rejects_malformed_packets() {
    assert_eq!(
        InputPacket::decode(&[1, 2]),
        Err(InputCodecError::PacketTooShort(2))
    );
    assert_eq!(
        InputPacket::decode(&[99, 0x0A, 0, 0, 0, 1]),
        Err(InputCodecError::UnsupportedVersion(99))
    );
    assert_eq!(
        InputPacket::decode(&[1, 0x0A, 0, 0, 0, 1, 0xFF]),
        Err(InputCodecError::InvalidPayloadLen {
            kind: 0x0A,
            got: 1,
            expected: 0,
        })
    );
    assert_eq!(
        InputPacket::decode(&[1, 0xFE, 0, 0, 0, 1]),
        Err(InputCodecError::UnknownKind(0xFE))
    );
}

#[test]
fn dead_man_watchdog_trips_at_300ms_only_when_active() {
    let mut wd = DeadManWatchdog::default_300ms();
    assert_eq!(wd.timeout_ms(), DEFAULT_DEAD_MAN_TIMEOUT_MS);
    assert!(!wd.check_expired(1000));

    wd.on_input(1000, true);
    assert!(wd.has_active_inputs());
    assert!(!wd.check_expired(1299));

    wd.on_heartbeat(1200);
    assert!(!wd.check_expired(1499));
    assert!(wd.check_expired(1500));

    wd.reset(1500);
    assert!(!wd.has_active_inputs());
    assert!(!wd.check_expired(5000));
}

#[test]
fn pin_normalization_and_validation() {
    assert_eq!(normalize_pin("ab23-cd45"), "AB23CD45");
    assert_eq!(validate_pin("ab23-cd").unwrap(), "AB23CD");
    assert_eq!(validate_pin("23456789").unwrap(), "23456789");
    assert_eq!(validate_pin("ABCDE"), Err(SecurityError::InvalidPinLength));
    assert_eq!(
        validate_pin("ABCDEFGHJ"),
        Err(SecurityError::InvalidPinLength)
    );
    for bad in ['0', 'O', '1', 'I', 'L'] {
        let code = format!("ABCD2{bad}");
        assert_eq!(validate_pin(&code), Err(SecurityError::InvalidPinChar(bad)));
    }
}

#[test]
fn self_mirror_guard_and_trusted_claim() {
    let mut guard = SelfMirrorGuard::new();
    assert_eq!(guard.can_start("pc-a", "pc-a"), Err(SecurityError::SameDeviceLoop));
    guard
        .register_session("s1", "pc-a", "phone-b")
        .expect("A->B allowed");
    assert_eq!(guard.active_count(), 1);
    assert_eq!(
        guard.can_start("phone-b", "pc-a"),
        Err(SecurityError::ReverseMirrorLoopActive)
    );
    assert!(guard.remove_session("s1"));
    guard
        .can_start("phone-b", "pc-a")
        .expect("B->A allowed after close");

    let claim = TrustedDeviceClaim {
        owner_user_id: 1,
        host_device_id: "pc-a".to_string(),
        client_device_id: "phone-b".to_string(),
        client_name: "Pixel".to_string(),
        client_pubkey_b64: "client_pk".to_string(),
        host_pubkey_b64: "host_pk".to_string(),
        issued_at: 1_700_000_000,
    };
    claim.validate().expect("claim valid");
}

#[test]
fn signaling_and_telemetry_json_roundtrip() {
    let messages = vec![
        SignalingMessage::Hello {
            device_id: "pc-1".to_string(),
            device_name: "Gaming PC".to_string(),
            platform: PlatformKind::Windows,
            target_kind: Some(TargetKind::PcHost),
            protocol_version: PROTOCOL_VERSION,
            host_ready: true,
            pubkey_b64: Some("pk123".to_string()),
        },
        SignalingMessage::DevicesUpdate {
            targets: vec![StreamTargetInfo {
                device_id: "pc-1".to_string(),
                device_name: "Gaming PC".to_string(),
                platform: PlatformKind::Windows,
                target_kind: TargetKind::PcHost,
                online: true,
                trusted: true,
                require_pin_every_session: false,
            }],
        },
        SignalingMessage::GuestPinCreate {
            host_device_id: "pc-1".to_string(),
            mode: PermissionMode::ViewOnly,
            ttl_sec: 180,
        },
        SignalingMessage::HostDecision {
            session_id: "s-1".to_string(),
            accepted: true,
            reason: None,
            granted_mode: Some(PermissionMode::Control),
        },
        SignalingMessage::MonitorList {
            session_id: "s-1".to_string(),
            monitors: vec![MonitorInfo {
                id: "DISPLAY1".to_string(),
                name: "Primary".to_string(),
                width: 1920,
                height: 1080,
                x: 0,
                y: 0,
                dpi_scale: 100,
                is_primary: true,
            }],
        },
        SignalingMessage::SessionRevoked {
            reason: "logout_all".to_string(),
            session_id: Some("s-1".to_string()),
        },
        SignalingMessage::Error {
            code: "self_mirror_blocked".to_string(),
            message: "Reverse loop blocked".to_string(),
            session_id: None,
        },
    ];

    for msg in messages {
        let json = msg.to_json().expect("serialize signaling");
        let parsed = SignalingMessage::from_json(&json).expect("deserialize signaling");
        assert_eq!(parsed, msg);
    }

    let stats = StreamStatsSnapshot {
        route_tier: RouteTier::Lan,
        capture_ms: 2.0,
        encode_ms: 3.0,
        net_rtt_ms: 4.0,
        jitter_ms: 0.5,
        packet_loss_pct: 0.0,
        decode_ms: 2.0,
        render_ms: 1.0,
        fps: 120.0,
        bitrate_kbps: 25000,
        dropped_frames: 0,
        active_codec: "h264".to_string(),
        active_gpu: "nvenc".to_string(),
        timestamp_ms: 1_700_000_000_000,
    };
    let stats_json = serde_json::to_string(&stats).expect("serialize stats");
    let parsed_stats: StreamStatsSnapshot =
        serde_json::from_str(&stats_json).expect("deserialize stats");
    assert_eq!(parsed_stats, stats);
    assert!((parsed_stats.total_estimated_latency_ms() - 10.0).abs() < 0.01);
}
