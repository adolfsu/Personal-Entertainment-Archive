fn main() {
    // 与更新包共用版本校验，直接运行 cargo build 也能检查网页和已生成的清单。
    for file in [
        "Cargo.toml",
        "Cargo.lock",
        "tauri.conf.json",
        "../VERSION",
        "../web/index.html",
        "../update_release.py",
        "../desktop.ico",
    ] {
        println!("cargo:rerun-if-changed={file}");
    }
    if std::path::Path::new("../dist").is_dir() {
        println!("cargo:rerun-if-changed=../dist");
    }
    println!("cargo:rerun-if-env-changed=PEA_PYTHON");
    let python = std::env::var_os("PEA_PYTHON").unwrap_or_else(|| {
        let portable = "../runtime/python/python.exe";
        if std::path::Path::new(portable).is_file() {
            portable.into()
        } else {
            "python".into()
        }
    });
    let status = std::process::Command::new(python)
        .args(["-X", "utf8", "-B", "../update_release.py", "check-version"])
        .status()
        .expect("版本检查需要 Python 3.9+，可通过 PEA_PYTHON 指定解释器");
    assert!(status.success(), "版本校验失败，请核对上方列出的文件");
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
