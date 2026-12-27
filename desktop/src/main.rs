#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod service;

use serde::{Deserialize, Serialize};
use std::{path::PathBuf, sync::mpsc::Sender, thread};
use tauri::{
    menu::{Menu, SubmenuBuilder},
    webview::NewWindowResponse,
    AppHandle, Manager, State, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent,
};
use tauri_plugin_dialog::DialogExt;

const WINDOW: &str = "archive";
const ORIGIN: &str = "http://127.0.0.1:8777";
const LOADING: &str = "http://tauri.localhost/index.html";

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Action {
    Status,
    Restart,
    Stop,
    Project,
    Data,
    Backups,
    Logs,
    LogFile,
    ChooseUpscaleFolder,
}

struct Desktop {
    base: PathBuf,
    tx: Sender<service::Control>,
}

#[derive(Serialize)]
struct Reply {
    text: String,
    folder: Option<String>,
}

impl Desktop {
    fn request(&self, cmd: service::Control) -> Result<(), String> {
        self.tx
            .send(cmd)
            .map_err(|_| "桌面服务已停止，请重新打开娱乐档案。".into())
    }

    fn open(&self, action: Action) -> Result<(), String> {
        let path = match action {
            Action::Project => self.base.clone(),
            Action::Data => self.base.join("data"),
            Action::Backups => self.base.join("backups"),
            Action::Logs => self.base.join("logs"),
            Action::LogFile => self.base.join("logs/app.log"),
            _ => return Err("不支持此桌面操作。".into()),
        };
        // Only these fixed targets can reach the Windows shell; no URL/path from IPC is accepted.
        service::open_shell(path.as_os_str())
    }
}

#[tauri::command]
async fn desktop_action(
    window: WebviewWindow,
    desktop: State<'_, Desktop>,
    action: Action,
) -> Result<Reply, String> {
    if window.label() != WINDOW || !window.url().is_ok_and(|url| archive_url(&url)) {
        return Err("请在娱乐档案桌面窗口中操作。".into());
    }
    let text = match action {
        Action::Status => service::diagnostics(&desktop.base),
        Action::Restart => {
            desktop.request(service::Control::Restart)?;
            "正在重启本地服务…".into()
        }
        Action::Stop => {
            desktop.request(service::Control::Stop)?;
            "正在停止本地服务…".into()
        }
        Action::ChooseUpscaleFolder => {
            let result = window
                .dialog()
                .file()
                .set_parent(&window)
                .set_title("选择 Upscayl 安装目录或 resources 目录")
                .blocking_pick_folder();
            return Ok(Reply {
                text: String::new(),
                folder: result
                    .and_then(|p| p.into_path().ok())
                    .map(|path| path.to_string_lossy().into_owned()),
            });
        }
        action => {
            desktop.open(action)?;
            String::new()
        }
    };
    Ok(Reply { text, folder: None })
}

fn archive_url(url: &tauri::Url) -> bool {
    url.origin().ascii_serialization() == ORIGIN
        && url.username().is_empty()
        && url.password().is_none()
}

fn startup_url(url: &tauri::Url) -> bool {
    // Tauri uses the localhost asset protocol on WebView2 (http[s] URL on Windows).
    matches!(
        url.as_str(),
        LOADING
            | "tauri://localhost/index.html"
            | "http://tauri.localhost/"
            | "https://tauri.localhost/index.html"
            | "https://tauri.localhost/"
            | "tauri://localhost/"
    )
}

fn external(url: &tauri::Url) {
    if matches!(url.scheme(), "http" | "https") && url.host_str().is_some() && !archive_url(url) {
        let _ = service::open_shell(std::ffi::OsStr::new(url.as_str()));
    }
}

fn focus(app: &AppHandle) {
    if let Some(window) = app.get_webview_window(WINDOW) {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

fn main() {
    let result = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| focus(app)))
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![desktop_action])
        .setup(|app| {
            let exe = std::env::current_exe()?;
            let base = exe.parent().ok_or("找不到程序目录")?.to_path_buf();
            let (tx, rx) = std::sync::mpsc::channel();
            app.manage(Desktop {
                base: base.clone(),
                tx,
            });
            let menu = SubmenuBuilder::new(app, "档案")
                .text("restart", "启动或重启服务")
                .text("logs", "打开日志目录")
                .text("force", "强制结束后台并退出…")
                .separator()
                .text("quit", "退出娱乐档案")
                .build()?;
            app.set_menu(Menu::with_items(app, &[&menu])?)?;
            let window =
                WebviewWindowBuilder::new(app, WINDOW, WebviewUrl::App("index.html".into()))
                    .title("娱乐档案")
                    .inner_size(1360.0, 880.0)
                    .min_inner_size(820.0, 600.0)
                    .center()
                    .data_directory(base.join(".pea-desktop/webview"))
                    .initialization_script(include_str!("bridge.js"))
                    .on_navigation(|url| {
                        if archive_url(url) || startup_url(url) {
                            return true;
                        }
                        external(url);
                        false
                    })
                    .on_new_window(|url, _| {
                        external(&url);
                        NewWindowResponse::Deny
                    })
                    .build()?;
            let handle = app.handle().clone();
            thread::spawn(move || service::supervise(handle, window, base, rx));
            Ok(())
        })
        .on_menu_event(|app, event| {
            let desktop = app.state::<Desktop>();
            match event.id().as_ref() {
                "restart" => {
                    if service::confirm("启动或重启本地服务？请先保存正在编辑的内容。")
                    {
                        let _ = desktop.request(service::Control::Restart);
                    }
                }
                "logs" => {
                    if let Err(message) = desktop.open(Action::Logs) {
                        service::notice(&message);
                    }
                }
                "force" => {
                    if service::confirm("强制结束可能中断当前操作。确认退出？") {
                        let _ = desktop.request(service::Control::ForceQuit);
                    }
                }
                "quit" => {
                    let _ = desktop.request(service::Control::Quit);
                }
                _ => {}
            }
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == WINDOW {
                    api.prevent_close();
                    let _ = window.state::<Desktop>().request(service::Control::Quit);
                }
            }
        })
        .build(tauri::generate_context!());
    match result {
        Ok(app) => app.run(|_, _| {}),
        Err(error) => service::notice(&format!(
            "无法打开娱乐档案：{error}\n请检查 WebView2 运行时。"
        )),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bridge_is_limited_to_the_exact_backend_origin() {
        for (input, expected) in [
            ("http://127.0.0.1:8777/", true),
            ("http://127.0.0.1:8777/#settings", true),
            ("http://127.0.0.1:8778/", false),
            ("http://localhost:8777/", false),
            ("https://127.0.0.1:8777/", false),
            ("http://example.test/", false),
        ] {
            assert_eq!(archive_url(&input.parse().unwrap()), expected, "{input}");
        }
    }
}
