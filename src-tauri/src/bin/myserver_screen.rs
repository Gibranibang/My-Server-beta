// Prevents additional console window on Windows release builds.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    let mut args = std::env::args().skip(1);
    if args.next().as_deref() == Some("--viewer-kbd-hook") {
        if let Err(err) = app_lib::explorer_hook::run_viewer_hook_helper_cli(args) {
            eprintln!("myserver-screen viewer-kbd-hook fatal error: {err}");
            std::process::exit(1);
        }
        return;
    }
    if let Err(err) = app_lib::screen_host::run_sidecar_cli() {
        eprintln!("myserver-screen fatal error: {err}");
        std::process::exit(1);
    }
}
