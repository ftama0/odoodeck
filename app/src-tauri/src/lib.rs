mod core;
mod tray;

use tauri::{AppHandle, Manager, WebviewWindow, WindowEvent};
use tauri_plugin_window_state::StateFlags;

pub(crate) fn show_main(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

/// Brings the window back from the tray, e.g. when a start from the tray menu needs an answer.
#[tauri::command]
fn show_window(app: AppHandle) {
    show_main(&app);
}

/// The window-state plugin keeps a saved position when any corner of the window is on a monitor. With no
/// native title bar the top edge must be reachable too, so a window whose title bar ended up off screen
/// (a monitor that is gone, a changed layout) is centered instead.
fn keep_title_bar_on_screen(window: &WebviewWindow) {
    let (Ok(pos), Ok(size), Ok(monitors)) = (window.outer_position(), window.outer_size(), window.available_monitors())
    else {
        return;
    };
    let x = pos.x + (size.width as i32 / 2).min(200);
    let y = pos.y + 20;
    let reachable = monitors.iter().any(|m| {
        let area = m.work_area();
        x >= area.position.x
            && x < area.position.x + area.size.width as i32
            && y >= area.position.y
            && y < area.position.y + area.size.height as i32
    });
    if !reachable {
        let _ = window.center();
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_notification::init())
        // Size, position and maximized only: the window always opens visible, even if it was quit from the tray.
        .plugin(
            tauri_plugin_window_state::Builder::default()
                .with_state_flags(StateFlags::SIZE | StateFlags::POSITION | StateFlags::MAXIMIZED)
                .build(),
        )
        .manage(core::CoreState::default())
        .setup(|app| {
            if let Some(window) = app.get_webview_window("main") {
                keep_title_bar_on_screen(&window);
            }
            tray::create(app)?;
            core::spawn(app.handle().clone());
            Ok(())
        })
        .on_window_event(|window, event| {
            // Closing the window hides it to the tray; instances keep running (spec: Technical decisions).
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .invoke_handler(tauri::generate_handler![core::core_status, tray::set_tray_projects, show_window])
        .run(tauri::generate_context!())
        .expect("error while running OdooDeck");
}
