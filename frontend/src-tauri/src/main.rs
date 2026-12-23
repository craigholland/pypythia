#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod runtime;
use runtime::Runtime;
use serde_json::Value;
use tauri::{ipc::Channel, Manager, State, WebviewWindow};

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
    if cfg!(debug_assertions) && std::env::var_os("PYPYTHIA_SMOKE").is_some() {
        println!("WEBVIEW {snapshot}");
        window.close().map_err(|e| e.to_string())?;
    }
    Ok(())
}

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            app.manage(Runtime::start()?);
            if !cfg!(debug_assertions) || std::env::var_os("PYPYTHIA_SMOKE").is_none() {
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
