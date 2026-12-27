fn main() {
    println!("cargo:rerun-if-changed=../VERSION");
    println!("cargo:rerun-if-changed=../desktop.ico");
    let version = std::fs::read_to_string("../VERSION").expect("read VERSION");
    let version = version.trim_start_matches('﻿').trim();
    assert_eq!(
        version,
        env!("CARGO_PKG_VERSION"),
        "update Cargo.toml with VERSION"
    );
    let config: serde_json::Value = serde_json::from_str(include_str!("tauri.conf.json")).unwrap();
    assert_eq!(
        config["version"].as_str(),
        Some(version),
        "update tauri.conf.json with VERSION"
    );
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .windows_attributes(
                tauri_build::WindowsAttributes::new().window_icon_path("../desktop.ico"),
            )
            .app_manifest(tauri_build::AppManifest::new().commands(&["desktop_action"])),
    )
    .expect("build Tauri application");
}
