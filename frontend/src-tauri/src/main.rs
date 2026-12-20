#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
use serde_json::Value;
use tauri::Manager;

#[tauri::command]
async fn operate(action: String, label: String, executor: String) -> Result<Value, String> {
    pythia_client::execute(&action, &label, &executor)
        .await
        .map_err(|e| e.to_string())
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
            if !cfg!(debug_assertions) || std::env::var_os("PYPYTHIA_SMOKE").is_none() {
                app.get_webview_window("main").unwrap().show()?;
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![operate, mounted])
        .run(tauri::generate_context!())
        .expect("run desktop");
}
