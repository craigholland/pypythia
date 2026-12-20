use serde_json::Value;
use std::{
    env, fs, os::windows::process::CommandExt, path::PathBuf, process::Command, time::Duration,
};
use tauri::Manager;
use tonic::transport::{Certificate, Channel, ClientTlsConfig};
mod pb {
    tonic::include_proto!("proof.v1");
}
type R<T> = Result<T, Box<dyn std::error::Error + Send + Sync>>;

async fn rpc(action: &str, id: &str, batches: u32, work: u32, mode: &str) -> R<Value> {
    let home = PathBuf::from(env::var("PROBE_HOME")?);
    let config: Value = serde_json::from_slice(&fs::read(home.join("settings.json"))?)?;
    let tls = ClientTlsConfig::new()
        .ca_certificate(Certificate::from_pem(fs::read(home.join("tls.pem"))?));
    let channel = Channel::from_shared(format!("https://127.0.0.1:{}", config["port"]))?
        .tls_config(tls)?
        .connect_timeout(Duration::from_secs(3))
        .timeout(Duration::from_secs(25))
        .connect()
        .await?;
    let mut client = pb::research_client::ResearchClient::new(channel);
    let mut req = tonic::Request::new(pb::Request {
        action: action.into(),
        run_id: id.into(),
        batches,
        work,
        mode: mode.into(),
    });
    req.metadata_mut().insert(
        "authorization",
        fs::read_to_string(home.join("token"))?.parse()?,
    );
    Ok(serde_json::from_str(
        &client.call(req).await?.into_inner().json,
    )?)
}

fn launch() -> R<()> {
    let src = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .to_owned();
    let python = env::var_os("PROBE_PYTHON")
        .map(PathBuf::from)
        .unwrap_or(src.join(".venv/Scripts/python.exe"));
    let child = Command::new(python)
        .current_dir(src)
        .args(["-B", "lifecycle.py", "ensure"])
        .creation_flags(0x08000000)
        .output()?;
    if !child.status.success() {
        return Err(String::from_utf8_lossy(&child.stderr).to_string().into());
    }
    Ok(())
}

#[tauri::command]
async fn operate(action: String, id: String) -> Result<Value, String> {
    if !matches!(action.as_str(), "start" | "submit" | "status") {
        return Err("unsupported".into());
    }
    if action == "start" {
        tauri::async_runtime::spawn_blocking(launch)
            .await
            .map_err(|e| e.to_string())?
            .map_err(|e| e.to_string())?;
    }
    let verb = if action == "start" { "status" } else { &action };
    rpc(verb, &id, 200, 250, "cpu")
        .await
        .map_err(|e| e.to_string())
}

#[tauri::command]
fn smoke() -> String {
    env::var("PROBE_DESKTOP_TEST").unwrap_or_default()
}

#[tauri::command]
fn observed(window: tauri::WebviewWindow, value: Value) -> Result<(), String> {
    let mode = smoke();
    if mode == "stay" || mode == "close" {
        println!("WEBVIEW {}", value);
        if mode == "close" {
            window.close().map_err(|e| e.to_string())?;
        }
    }
    Ok(())
}

async fn cli(args: &[String]) -> R<()> {
    let v = |index: usize, default: &str| {
        args.get(index)
            .cloned()
            .unwrap_or_else(|| default.to_string())
    };
    let verb = v(1, "status");
    if verb == "start" {
        launch()?;
    }
    let response = rpc(
        if verb == "start" { "status" } else { &verb },
        &v(2, ""),
        v(3, "100").parse()?,
        v(4, "80").parse()?,
        &v(5, "cpu"),
    )
    .await?;
    println!("{response}");
    Ok(())
}
fn main() {
    let args: Vec<_> = env::args().collect();
    if args.get(1).is_some_and(|s| s != "desktop") {
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        if let Err(e) = rt.block_on(cli(&args)) {
            eprintln!("{e}");
            std::process::exit(1);
        }
        return;
    }
    tauri::Builder::default()
        .setup(|app| {
            if smoke().is_empty() {
                app.get_webview_window("main").unwrap().show()?;
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![operate, smoke, observed])
        .run(tauri::generate_context!())
        .expect("Tauri runtime");
}
