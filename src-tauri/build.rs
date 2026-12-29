const APP_COMMANDS: &[&str] = &[
  "log_frontend",
  "minimize_window",
  "hide_window",
  "show_window",
  "exit_app",
  "start_drag",
  "position_above_taskbar",
  "set_wizard_mode",
  "open_app_window",
  "open_in_browser",
  "call_core_api",
  "open_share_window",
  "close_share_window",
  "get_share_window_target",
  "open_transfer_window",
  "close_transfer_window",
  "get_transfer_window_state",
  "open_backend_window",
  "hide_backend_window",
  "open_backend_window_with_intent",
  "take_backend_open_intent",
  "get_backend_bootstrap",
  "sync_backend_profiles",
  "resolve_active_backend_route",
  "set_backend_route_preference",
  "update_backend_route_config",
  "set_explorer_hotkey_enabled",
  "get_desktop_scan_default_dir",
  "pick_desktop_folder",
  "save_desktop_base64_file",
  "open_desktop_folder",
];

fn main() {
  println!("cargo:rerun-if-changed=icons/icon.ico");
  tauri_build::try_build(
    tauri_build::Attributes::new()
      .app_manifest(tauri_build::AppManifest::new().commands(APP_COMMANDS)),
  )
  .expect("failed to run tauri-build");
}
