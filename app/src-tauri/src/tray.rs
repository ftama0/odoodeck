//! Tray icon and menu: show the window, quit, and start, stop or open each project.
//!
//! The webview holds the core connection, so it sends the project list here whenever it changes and gets
//! Start and Stop clicks back as a `tray-action` event. Open goes straight to the browser from here.

use serde::{Deserialize, Serialize};
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{App, AppHandle, Emitter, Wry};
use tauri_plugin_opener::OpenerExt;

const TRAY_ID: &str = "main";
const NAME_MAX: usize = 40;

#[derive(Deserialize)]
pub struct TrayProject {
    id: i64,
    name: String,
    state: String,
    port: Option<u16>,
}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct TrayAction {
    action: &'static str,
    project_id: i64,
}

fn state_label(state: &str) -> &'static str {
    match state {
        "running" => "Running",
        "starting" => "Starting",
        "stopping" => "Stopping",
        "failed" => "Failed",
        _ => "Stopped",
    }
}

/// Menu text: Windows reads `&` as a mnemonic, and a very long name would stretch the menu.
fn menu_text(name: &str) -> String {
    let short: String = if name.chars().count() > NAME_MAX {
        name.chars().take(NAME_MAX - 1).chain(std::iter::once('…')).collect()
    } else {
        name.to_string()
    };
    short.replace('&', "&&")
}

fn item(app: &AppHandle, id: String, text: String, enabled: bool) -> tauri::Result<MenuItem<Wry>> {
    MenuItem::with_id(app, id, text, enabled, None::<&str>)
}

fn build_menu(app: &AppHandle, projects: &[TrayProject]) -> tauri::Result<Menu<Wry>> {
    let menu = Menu::new(app)?;
    menu.append(&item(app, "show".into(), "Show OdooDeck".into(), true)?)?;
    if !projects.is_empty() {
        menu.append(&PredefinedMenuItem::separator(app)?)?;
    }
    for p in projects {
        let label = format!("{} · {}", menu_text(&p.name), state_label(&p.state));
        let sub = Submenu::new(app, label, true)?;
        match p.state.as_str() {
            "running" => {
                if let Some(port) = p.port {
                    sub.append(&item(app, format!("open:{port}"), format!("Open localhost:{port}"), true)?)?;
                }
                sub.append(&item(app, format!("stop:{}", p.id), "Stop".into(), true)?)?;
            }
            "starting" => sub.append(&item(app, format!("stop:{}", p.id), "Stop".into(), true)?)?,
            "stopping" => sub.append(&item(app, format!("busy:{}", p.id), "Stopping…".into(), false)?)?,
            _ => sub.append(&item(app, format!("start:{}", p.id), "Start".into(), true)?)?,
        }
        menu.append(&sub)?;
    }
    menu.append(&PredefinedMenuItem::separator(app)?)?;
    // Instances stop with the core.
    menu.append(&item(app, "quit".into(), "Quit OdooDeck".into(), true)?)?;
    Ok(menu)
}

fn on_menu(app: &AppHandle, id: &str) {
    match id.split_once(':') {
        None if id == "show" => crate::show_main(app),
        None if id == "quit" => app.exit(0),
        Some(("open", port)) => {
            let _ = app.opener().open_url(format!("http://localhost:{port}"), None::<&str>);
        }
        Some(("start", project)) => send_action(app, "start", project),
        Some(("stop", project)) => send_action(app, "stop", project),
        _ => {}
    }
}

fn send_action(app: &AppHandle, action: &'static str, project: &str) {
    if let Ok(project_id) = project.parse() {
        let _ = app.emit("tray-action", TrayAction { action, project_id });
    }
}

pub fn create(app: &App) -> Result<(), Box<dyn std::error::Error>> {
    let menu = build_menu(app.handle(), &[])?;
    let icon = app.default_window_icon().cloned().ok_or("no app icon")?;
    TrayIconBuilder::with_id(TRAY_ID)
        .icon(icon)
        .tooltip("OdooDeck")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| on_menu(app, event.id.as_ref()))
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = event {
                crate::show_main(tray.app_handle());
            }
        })
        .build(app)?;
    Ok(())
}

/// The webview sends the project list whenever a state or port changes; the menu is rebuilt from it.
#[tauri::command]
pub fn set_tray_projects(app: AppHandle, projects: Vec<TrayProject>) -> Result<(), String> {
    let tray = app.tray_by_id(TRAY_ID).ok_or("The tray icon is missing")?;
    let menu = build_menu(&app, &projects).map_err(|e| e.to_string())?;
    tray.set_menu(Some(menu)).map_err(|e| e.to_string())
}
