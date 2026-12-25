#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod desktop;
mod profile;
mod runtime;
#[cfg(debug_assertions)]
mod smoke;
use profile::Store;
use runtime::Runtime;
use serde_json::Value;
use std::{env, path::PathBuf, sync::Arc};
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
fn subscribe(
    window: WebviewWindow,
    runtime: State<'_, Runtime>,
    updates: Channel<Value>,
    notifications: Channel<runtime::Inbox>,
) -> Result<(), String> {
    runtime.subscribe(window.label(), updates, Some(notifications))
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
        #[cfg(debug_assertions)]
        if smoke::enabled() {
            println!(
                "MOUNT {}",
                serde_json::json!({"label":window.label(),"state":snapshot["state"]})
            );
            return Ok(());
        }
        println!("WEBVIEW {snapshot}");
        window.close().map_err(|e| e.to_string())?;
    }
    Ok(())
}

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            #[cfg(debug_assertions)]
            if smoke::enabled() {
                let home =
                    PathBuf::from(env::var_os("PYPYTHIA_HOME").ok_or("Missing isolated home")?);
                if !home.is_absolute()
                    || env::var_os("PYPYTHIA_RUNTIME").is_some()
                    || profile_directory(app) != Some(home.join("webview/Profile"))
                {
                    return Err("Expected a disposable home with an isolated webview folder".into());
                }
            }
            let store = Arc::new(Store::open(profile_directory(app)));
            app.manage(Runtime::start(store.clone())?);
            desktop::Desktop::start(app.handle(), store).map_err(|e| e.to_string())?;
            #[cfg(debug_assertions)]
            if smoke::enabled() {
                smoke::start(app.handle().clone());
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            use tauri::WindowEvent::*;
            if matches!(
                event,
                Moved(_) | Resized(_) | ScaleFactorChanged { .. } | Focused(true) | Destroyed
            ) {
                desktop::changed(window.app_handle());
            }
            if matches!(event, Destroyed) {
                window.state::<Runtime>().detach(window.label(), None);
                #[cfg(debug_assertions)]
                if smoke::enabled() {
                    println!("CLOSED");
                }
                if window.label() == "main" {
                    // Also handle an early close before the primary WebView mounted.
                    let app = window.app_handle().clone();
                    tauri::async_runtime::spawn_blocking(move || {
                        for w in app
                            .webview_windows()
                            .into_values()
                            .filter(|w| w.label() != "main")
                        {
                            let _ = w.destroy();
                        }
                    });
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            desktop::desktop_profile,
            desktop::desktop_layout,
            desktop::desktop_close,
            desktop::desktop_ready,
            subscribe,
            unsubscribe,
            runtime::market::market_read,
            runtime::market::cancel_bars,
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
