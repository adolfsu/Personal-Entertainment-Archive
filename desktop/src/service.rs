use crate::{LOADING, ORIGIN};
use serde::Deserialize;
use std::{
    ffi::OsStr,
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    net::{SocketAddr, TcpStream},
    os::windows::{ffi::OsStrExt, io::AsRawHandle, process::CommandExt},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    ptr::{null, null_mut},
    sync::mpsc::Receiver,
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tauri::{AppHandle, WebviewWindow};
use windows_sys::Win32::{
    Foundation::{CloseHandle, HANDLE},
    System::{
        JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, IsProcessInJob,
            JobObjectExtendedLimitInformation, SetInformationJobObject, TerminateJobObject,
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        },
        Threading::{
            OpenProcess, WaitForSingleObject, CREATE_NO_WINDOW, PROCESS_QUERY_LIMITED_INFORMATION,
            PROCESS_SYNCHRONIZE,
        },
    },
    UI::{
        Shell::ShellExecuteW,
        WindowsAndMessaging::{MessageBoxW, IDOK, MB_ICONWARNING, MB_OKCANCEL, SW_SHOWNORMAL},
    },
};

const PORT: u16 = 8777;
const TICK: Duration = Duration::from_millis(250);

pub enum Control {
    Restart,
    Stop,
    Quit,
    ForceQuit,
}

struct Job(HANDLE);

impl Job {
    fn new() -> io::Result<Self> {
        // The handle is not inherited. Windows kills all members when the last handle closes.
        let handle = unsafe { CreateJobObjectW(null(), null()) };
        if handle.is_null() {
            return Err(io::Error::last_os_error());
        }
        let job = Self(handle);
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        if unsafe {
            SetInformationJobObject(
                handle,
                JobObjectExtendedLimitInformation,
                (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                std::mem::size_of_val(&limits) as u32,
            )
        } == 0
        {
            return Err(io::Error::last_os_error());
        }
        Ok(job)
    }

    fn contains(&self, pid: u32) -> bool {
        let handle = unsafe {
            OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
                0,
                pid,
            )
        };
        if handle.is_null() {
            return false;
        }
        let mut member = 0;
        let ok = unsafe {
            IsProcessInJob(handle, self.0, &mut member) != 0
                && WaitForSingleObject(handle, 0) == 258
        };
        unsafe {
            CloseHandle(handle);
        }
        ok && member != 0
    }

    fn terminate(&self) {
        unsafe {
            TerminateJobObject(self.0, 1);
        }
    }
}

impl Drop for Job {
    fn drop(&mut self) {
        unsafe {
            CloseHandle(self.0);
        }
    }
}

#[derive(Clone, Deserialize)]
struct Record {
    desktop: String,
    pid: u32,
    port: u16,
    instance: String,
    version: String,
    stop: String,
}

#[derive(Deserialize)]
struct Health {
    instance: String,
    version: String,
}

fn read_json<T: serde::de::DeserializeOwned>(path: &Path) -> Option<T> {
    let mut bytes = Vec::new();
    File::open(path)
        .ok()?
        .take(16385)
        .read_to_end(&mut bytes)
        .ok()?;
    serde_json::from_slice(&bytes).ok()
}

fn update_busy(base: &Path, ready: bool) -> bool {
    #[derive(Deserialize)]
    #[serde(rename_all = "camelCase")]
    struct State {
        phase: String,
        updated_at: u64,
    }
    let Some(state) = read_json::<State>(&base.join(".pea-updates/state.json")) else {
        return false;
    };
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    let age = now.saturating_sub(state.updated_at);
    (state.phase == "restarting" && age < 210)
        || (ready && state.phase == "downloading" && age < 600)
}

fn socket() -> io::Result<TcpStream> {
    TcpStream::connect_timeout(
        &SocketAddr::from(([127, 0, 0, 1], PORT)),
        Duration::from_millis(200),
    )
}

fn health() -> Option<Health> {
    let mut stream = socket().ok()?;
    stream.set_read_timeout(Some(TICK)).ok()?;
    stream.set_write_timeout(Some(TICK)).ok()?;
    stream
        .write_all(
            b"GET /api/update/health HTTP/1.1\r\nHost: 127.0.0.1:8777\r\nConnection: close\r\n\r\n",
        )
        .ok()?;
    let mut bytes = Vec::new();
    stream.take(4096).read_to_end(&mut bytes).ok()?;
    if !bytes.starts_with(b"HTTP/1.1 200 ") {
        return None;
    }
    let header = bytes.windows(4).position(|b| b == b"\r\n\r\n")?;
    serde_json::from_slice(&bytes[header + 4..]).ok()
}

fn stop_id(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}

fn python(base: &Path) -> Option<PathBuf> {
    let portable = base.join("runtime/python/python.exe");
    if portable.is_file() {
        return Some(portable);
    }
    std::env::var_os("PATH")
        .into_iter()
        .flat_map(|p| std::env::split_paths(&p).collect::<Vec<_>>())
        .map(|dir| dir.join("python.exe"))
        .find(|path| {
            path.is_file()
                && !path
                    .components()
                    .any(|p| p.as_os_str().eq_ignore_ascii_case("WindowsApps"))
        })
}

struct Service {
    child: Child,
    job: Job,
    owner: String,
    active: Option<Record>,
    ready: bool,
    deadline: Instant,
}

impl Service {
    fn launch(base: &Path) -> Result<Self, String> {
        if !base.join("server.py").is_file() {
            return Err("找不到 server.py。请把娱乐档案.exe 放在项目根目录。".into());
        }
        if socket().is_ok() {
            return Err(
                "8777 端口已被占用。请先关闭命令行版档案馆或占用端口的程序，再从菜单重试。".into(),
            );
        }
        let python = python(base)
            .ok_or("找不到 Python。请安装 Python 3 或放入 runtime/python/python.exe。")?;
        let owner = uuid::Uuid::new_v4().simple().to_string();
        let job = Job::new().map_err(|e| format!("无法建立后台进程组：{e}"))?;
        let logs = base.join("logs");
        fs::create_dir_all(&logs).map_err(|e| format!("无法创建日志目录：{e}"))?;
        let log = OpenOptions::new()
            .create(true)
            .append(true)
            .open(logs.join("desktop-service.log"))
            .map_err(|e| format!("无法打开启动日志：{e}"))?;
        let stderr = log.try_clone().map_err(|e| e.to_string())?;
        let mut child = Command::new(python)
            .args(["-B", "-u"])
            .arg(base.join("server.py"))
            .current_dir(base)
            .env("GRDAG_BASE_DIR", base)
            .env("GRDAG_PORT", PORT.to_string())
            .env("GRDAG_NO_BROWSER", "1")
            .env_remove("PEA_UPDATE_INSTANCE")
            .env("PEA_DESKTOP_INSTANCE", &owner)
            .stdin(Stdio::null())
            .stdout(log)
            .stderr(stderr)
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .map_err(|e| format!("无法启动 Python 服务：{e}"))?;
        if unsafe { AssignProcessToJobObject(job.0, child.as_raw_handle().cast()) } == 0 {
            let error = io::Error::last_os_error();
            let _ = child.kill();
            let _ = child.wait();
            return Err(format!("无法接管本次后台进程，已停止启动：{error}"));
        }
        Ok(Self {
            child,
            job,
            owner,
            active: None,
            ready: false,
            deadline: Instant::now() + Duration::from_secs(18),
        })
    }

    fn refresh(&mut self, base: &Path) -> bool {
        let new = read_json::<Record>(&base.join(".pea-control/service.json")).filter(|r| {
            r.desktop == self.owner
                && r.port == PORT
                && stop_id(&r.stop)
                && self.job.contains(r.pid)
        });
        if let Some(record) = new {
            if self
                .active
                .as_ref()
                .is_some_and(|old| old.instance == record.instance && old.pid == record.pid)
                || health()
                    .is_some_and(|h| h.instance == record.instance && h.version == record.version)
            {
                self.active = Some(record);
                return true;
            }
        }
        self.active = None;
        false
    }

    fn stop(mut self, base: &Path, force: bool) {
        if !force && self.refresh(base) {
            if let Some(record) = &self.active {
                let path = base
                    .join(".pea-control")
                    .join(format!("stop-{}", record.stop));
                if OpenOptions::new()
                    .write(true)
                    .create_new(true)
                    .open(&path)
                    .is_ok()
                    || path.is_file()
                {
                    let deadline = Instant::now() + Duration::from_secs(8);
                    while self.job.contains(record.pid) && Instant::now() < deadline {
                        thread::sleep(TICK);
                    }
                }
            }
        }
        self.job.terminate();
        let deadline = Instant::now() + Duration::from_secs(3);
        while self.child.try_wait().ok().flatten().is_none() && Instant::now() < deadline {
            thread::sleep(TICK);
        }
        if let Some(record) = &self.active {
            while self.job.contains(record.pid) && Instant::now() < deadline {
                thread::sleep(TICK);
            }
        }
    }
}

pub fn diagnostics(base: &Path) -> String {
    let record = read_json::<Record>(&base.join(".pea-control/service.json"));
    match (record, health()) {
        (Some(r), Some(h)) if r.instance == h.instance => format!(
            "服务正在运行 · 版本 {} · PID {}\n地址：{ORIGIN}\n项目：{}",
            r.version,
            r.pid,
            base.display()
        ),
        _ => format!("本地服务暂未就绪\n项目：{}", base.display()),
    }
}

fn status(window: &WebviewWindow, message: &str) {
    let _ = window.set_title(if message.is_empty() {
        "娱乐档案"
    } else {
        "娱乐档案 · 本地服务"
    });
    let text = serde_json::to_string(message).unwrap();
    let _ = window.eval(&format!("{{const status=document.getElementById('status');if(status&&location.hostname!=='127.0.0.1')status.textContent={text};}}"));
}

pub fn supervise(app: AppHandle, window: WebviewWindow, base: PathBuf, rx: Receiver<Control>) {
    let mut service = launch(&window, &base);
    let mut pending_quit = false;
    loop {
        let event = rx.recv_timeout(TICK);
        // A ready package may be applied before the first page is shown. Keep the
        // installer and both startup attempts in the desktop job until validated.
        let busy = service
            .as_ref()
            .is_some_and(|s| update_busy(&base, s.ready));
        match event {
            Ok(Control::ForceQuit) => {
                if busy {
                    pending_quit = true;
                } else {
                    if let Some(s) = service.take() {
                        s.stop(&base, true);
                    }
                    app.exit(0);
                    return;
                }
            }
            Ok(Control::Quit) | Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => {
                pending_quit = true
            }
            Ok(Control::Restart) if !pending_quit => {
                if busy {
                    notice("程序正在更新，请等待当前更新完成。");
                } else {
                    let _ = window.navigate(LOADING.parse().unwrap());
                    if let Some(s) = service.take() {
                        s.stop(&base, false);
                    }
                    service = launch(&window, &base);
                }
            }
            Ok(Control::Stop) if !pending_quit => {
                if busy {
                    notice("程序正在更新，请等待当前更新完成。");
                } else {
                    let _ = window.navigate(LOADING.parse().unwrap());
                    if let Some(s) = service.take() {
                        s.stop(&base, false);
                    }
                    status(&window, "本地服务已停止。可以通过「档案」菜单重新启动。");
                }
            }
            _ => {}
        }
        if pending_quit && !busy {
            if let Some(s) = service.take() {
                s.stop(&base, false);
            }
            app.exit(0);
            return;
        }
        let Some(s) = &mut service else {
            continue;
        };
        if busy && !s.ready {
            continue;
        }
        if s.refresh(&base) {
            if !s.ready {
                s.ready = true;
                let _ = window.navigate(ORIGIN.parse().unwrap());
                status(&window, "");
            }
        } else {
            let exit = s.child.try_wait().ok().flatten();
            if s.ready && exit.is_some_and(|e| e.code() == Some(75)) && busy {
                continue;
            }
            // The program-only updater may take over the original Python child. Any replacement
            // must still be in this job and prove its ownership in service.json before navigation.
            if exit.is_some() || (!s.ready && Instant::now() >= s.deadline) {
                let reason = exit
                    .map(|e| format!("本地服务已停止（{e}）。请检查日志或从菜单重试。"))
                    .unwrap_or_else(|| "本地服务启动超时。请检查日志或从菜单重试。".into());
                let _ = window.navigate(LOADING.parse().unwrap());
                let title = format!("娱乐档案 · {reason}");
                let _ = window.set_title(&title);
                if let Some(s) = service.take() {
                    s.stop(&base, true);
                }
            }
        }
    }
}

fn launch(window: &WebviewWindow, base: &Path) -> Option<Service> {
    match Service::launch(base) {
        Ok(service) => Some(service),
        Err(reason) => {
            status(window, &reason);
            let title = format!("娱乐档案 · {reason}");
            let _ = window.set_title(&title);
            None
        }
    }
}

fn wide(s: &OsStr) -> Vec<u16> {
    s.encode_wide().chain(Some(0)).collect()
}

pub fn open_shell(target: &OsStr) -> Result<(), String> {
    let target = wide(target);
    let operation = wide(OsStr::new("open"));
    let code = unsafe {
        ShellExecuteW(
            null_mut(),
            operation.as_ptr(),
            target.as_ptr(),
            null(),
            null(),
            SW_SHOWNORMAL,
        )
    } as isize;
    if code > 32 {
        Ok(())
    } else {
        Err("无法打开该位置，请检查目录、文件或系统默认应用。".into())
    }
}

pub fn notice(text: &str) {
    message(text, 0);
}
pub fn confirm(text: &str) -> bool {
    message(text, MB_OKCANCEL | MB_ICONWARNING) == IDOK
}
fn message(text: &str, flags: u32) -> i32 {
    let text = wide(OsStr::new(text));
    let title = wide(OsStr::new("娱乐档案"));
    unsafe { MessageBoxW(null_mut(), text.as_ptr(), title.as_ptr(), flags) }
}
