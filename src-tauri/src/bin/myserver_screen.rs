// Prevents additional console window on Windows release builds.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    if let Err(err) = app_lib::screen_host::run_sidecar_cli() {
        eprintln!("myserver-screen fatal error: {err}");
        std::process::exit(1);
    }
}
