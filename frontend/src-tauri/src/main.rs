#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod profile;
mod runtime;
use profile::{Edit, Placement, Snapshot, Store};
use runtime::Runtime;
use serde_json::Value;
use std::{env, path::PathBuf};
use tauri::{ipc::Channel, Manager, State, WebviewWindow};

fn smoke() -> bool {
    cfg!(debug_assertions) && env::var_os("PYPYTHIA_SMOKE").is_some()
}

fn profile_directory(app: &tauri::App) -> Option<PathBuf> {
    let base = if smoke() {
        // A smoke run without an isolated WebView directory must never fall back to user data.
        PathBuf::from(env::var_os("WEBVIEW2_USER_DATA_FOLDER")?)
    } else {
        app.path().app_local_data_dir().ok()?
    };
    let roots = [
        env::var_os("PYPYTHIA_RUNTIME").map(PathBuf::from),
        env::var_os("PYPYTHIA_HOME").map(|p| PathBuf::from(p).join("Runtime")),
    ];
    profile::separate_directory(base.join("Profile"), roots.into_iter().flatten())
}

#[tauri::command]
fn desktop_profile(
    window: WebviewWindow,
    store: State<'_, Store>,
    change: Edit,
) -> Result<Snapshot, &'static str> {
    let placement = if matches!(change, Edit::Save { .. }) {
        let failure = "Could not read the window position. Try saving again.";
        let monitor = window
            .current_monitor()
            .map_err(|_| failure)?
            .ok_or(failure)?;
        let position = window.outer_position().map_err(|_| failure)?;
        let size = window.outer_size().map_err(|_| failure)?;
        Some(Placement {
            monitor: monitor.name().cloned().ok_or(failure)?,
            x: position.x,
            y: position.y,
            width: size.width,
            height: size.height,
            maximized: window.is_maximized().map_err(|_| failure)?,
        })
    } else {
        None
    };
    store.apply(window.label(), change, placement)
}

#[tauri::command]
fn subscribe(
    window: WebviewWindow,
    runtime: State<'_, Runtime>,
    updates: Channel<Value>,
) -> Result<(), String> {
    runtime.subscribe(window.label(), updates)
}

#[tauri::command]
fn unsubscribe(window: WebviewWindow, runtime: State<'_, Runtime>, id: u32) {
    runtime.detach(window.label(), Some(id));
}

#[tauri::command]
async fn operate(
    runtime: State<'_, Runtime>,
    action: String,
    label: String,
    executor: String,
) -> Result<Value, String> {
    let mut data = runtime.operate(&action, &label, &executor).await?;
    if matches!(action.as_str(), "diagnose" | "receipt") {
        decimal_fields(&mut data)?;
    }
    Ok(data)
}

// Preserve the full wire range before WebView JSON parsing can round a uint64.
fn decimal_fields(receipt: &mut Value) -> Result<(), String> {
    for field in ["row_count", "checksum"] {
        let number = receipt[field]
            .as_u64()
            .ok_or_else(|| format!("Invalid {field}"))?;
        receipt[field] = Value::String(number.to_string());
    }
    Ok(())
}

// In integration mode the real React mount reports its first health response and exits.
#[tauri::command]
fn mounted(window: tauri::WebviewWindow, snapshot: Value) -> Result<(), String> {
    if smoke() {
        println!("WEBVIEW {snapshot}");
        window.close().map_err(|e| e.to_string())?;
    }
    Ok(())
}

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            app.manage(Store::open(profile_directory(app)));
            app.manage(Runtime::start()?);
            if !smoke() {
                app.get_webview_window("main").unwrap().show()?;
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if matches!(event, tauri::WindowEvent::Destroyed) {
                window.state::<Runtime>().detach(window.label(), None);
            }
        })
        .invoke_handler(tauri::generate_handler![
            desktop_profile,
            subscribe,
            unsubscribe,
            operate,
            mounted
        ])
        .build(tauri::generate_context!())
        .expect("build desktop")
        .run(|app, event| {
            if matches!(event, tauri::RunEvent::Exit) {
                app.state::<Runtime>().shutdown();
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn decimal_strings_are_exact_and_only_for_uint64_fields() {
        let mut receipt =
            json!({"row_count": 9007199254740993u64, "checksum": u64::MAX, "worker_pid": 9});
        decimal_fields(&mut receipt).unwrap();
        assert_eq!(
            receipt,
            json!({"row_count": "9007199254740993", "checksum": "18446744073709551615", "worker_pid": 9})
        );
        for mut invalid in [
            json!({}),
            json!({"row_count":1,"checksum":-1}),
            json!({"row_count":1.5,"checksum":0}),
        ] {
            assert!(decimal_fields(&mut invalid).is_err());
        }
    }
}
