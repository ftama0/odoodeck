//! Starts the Python core and hands its port and token to the webview (spec: Architecture).
//!
//! The core is started off the main thread so the window shows at once. Tauri keeps the core's
//! stdin open; when this process exits or crashes the pipe closes and the core stops, and the
//! core's Job Object stops every Odoo instance with it.

use std::io::{BufRead, BufReader};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;

use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager};

#[derive(Clone, Serialize)]
#[serde(tag = "state", rename_all = "lowercase")]
pub enum CoreStatus {
    Starting,
    Ready { port: u16, token: String },
    Failed { message: String },
}

pub struct CoreState {
    pub status: Mutex<CoreStatus>,
    child: Mutex<Option<Child>>,
}

impl Default for CoreState {
    fn default() -> Self {
        Self { status: Mutex::new(CoreStatus::Starting), child: Mutex::new(None) }
    }
}

#[tauri::command]
pub fn core_status(state: tauri::State<'_, CoreState>) -> CoreStatus {
    state.status.lock().unwrap().clone()
}

fn new_token() -> Result<String, String> {
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes).map_err(|e| e.to_string())?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

fn core_command(app: &AppHandle) -> Result<Command, String> {
    if cfg!(debug_assertions) {
        // Development: run the core from source, no PyInstaller build needed.
        let core_dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("..").join("core");
        let mut cmd = Command::new("uv");
        cmd.arg("run").arg("--project").arg(core_dir).arg("odoodeck").arg("serve");
        cmd.args(["--dev-origin", "http://localhost:1420"]);
        Ok(cmd)
    } else {
        // Release: the PyInstaller onedir build ships under bundle.resources as core/.
        let exe = app
            .path()
            .resource_dir()
            .map_err(|e| e.to_string())?
            .join("core")
            .join("odoodeck-core.exe");
        let mut cmd = Command::new(exe);
        cmd.arg("serve");
        Ok(cmd)
    }
}

fn start(app: &AppHandle) -> Result<(Child, u16, String), String> {
    let token = new_token()?;
    let mut cmd = core_command(app)?;
    cmd.args(["--port", "0", "--token", &token, "--watch-stdin"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    let mut child = cmd.spawn().map_err(|e| format!("Could not start the OdooDeck core: {e}"))?;
    let mut reader = BufReader::new(child.stdout.take().ok_or("core stdout missing")?);
    let mut line = String::new();
    loop {
        line.clear();
        if reader.read_line(&mut line).map_err(|e| e.to_string())? == 0 {
            let _ = child.kill();
            return Err("The OdooDeck core stopped before it was ready.".into());
        }
        if line.starts_with("READY ") {
            break;
        }
        eprintln!("core: {}", line.trim_end());
    }
    let port = line
        .split_whitespace()
        .find_map(|part| part.strip_prefix("port="))
        .and_then(|p| p.parse().ok())
        .ok_or("The core's READY line had no port")?;
    std::thread::spawn(move || {
        for l in reader.lines().map_while(Result::ok) {
            eprintln!("core: {l}");
        }
    });
    Ok((child, port, token))
}

pub fn spawn(app: AppHandle) {
    std::thread::spawn(move || {
        let state = app.state::<CoreState>();
        let status = match start(&app) {
            Ok((child, port, token)) => {
                *state.child.lock().unwrap() = Some(child);
                CoreStatus::Ready { port, token }
            }
            Err(message) => CoreStatus::Failed { message },
        };
        *state.status.lock().unwrap() = status.clone();
        let _ = app.emit("core-status", status);
    });
}
