//! Shared native transport. The WebView never sees local credentials.
use serde_json::{json, Value};
use std::{
    env, fs,
    io::Write,
    os::windows::process::CommandExt,
    path::{Path, PathBuf},
    process::Command,
    time::Duration,
};
use tonic::transport::{Certificate, Channel, ClientTlsConfig};
use uuid::Uuid;

mod wire {
    tonic::include_proto!("pythia.v1");
}
use wire::{platform_client::PlatformClient, Empty, GpuRequest, Submission};

pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;

fn home() -> Result<PathBuf> {
    Ok(env::var_os("PYPYTHIA_HOME")
        .ok_or("Set PYPYTHIA_HOME first")?
        .into())
}

fn load(file: &Path) -> Result<Value> {
    Ok(serde_json::from_slice(&fs::read(file)?)?)
}

fn state(dir: &Path) -> Result<Value> {
    if !dir.join("settings.json").is_file() {
        return Err("Initialize PYPYTHIA_HOME first".into());
    }
    let file = dir.join("state.json");
    if !file.exists() {
        return Ok(json!({"state":"new"}));
    }
    load(&file)
}

fn control(action: &str) -> Result<()> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let output = Command::new(root.join(".venv/Scripts/python.exe"))
        .args(["-B", "-m", "backend.lifecycle", action])
        .current_dir(root)
        .creation_flags(0x08000000)
        .output()?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr)
            .trim()
            .to_string()
            .into());
    }
    Ok(())
}

// A named request is immutable. Publish a fully synced file without clobbering a
// concurrent writer. All contenders then use the winner's original UUID.
fn prepare(dir: &Path, label: &str, executor: &str) -> Result<Submission> {
    if label.is_empty()
        || label.len() > 60
        || !label
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"-_".contains(&c))
    {
        return Err("Use 1–60 letters, digits, hyphens or underscores for the request name".into());
    }
    if !matches!(executor, "cpu" | "gpu" | "extension" | "extension-gpu") {
        return Err("Unknown executor".into());
    }
    let dataset = fs::read_to_string(dir.join("dataset"))?;
    let queue = dir.join("requests");
    fs::create_dir_all(&queue)?;
    let path = queue.join(format!("request-{label}.json"));
    if !path.exists() {
        let id = Uuid::new_v4().to_string();
        let temp = queue.join(format!("{id}.tmp"));
        let data = Submission {
            submission_id: id,
            dataset: dataset.clone(),
            executor: executor.into(),
        };
        let mut file = fs::File::create_new(&temp)?;
        file.write_all(&serde_json::to_vec(&data)?)?;
        file.sync_all()?;
        drop(file);
        let linked = fs::hard_link(&temp, &path);
        fs::remove_file(temp)?;
        if let Err(error) = linked {
            if error.kind() != std::io::ErrorKind::AlreadyExists {
                return Err(error.into());
            }
        }
    }
    let saved: Submission = serde_json::from_slice(&fs::read(path)?)?;
    if saved.dataset != dataset || saved.executor != executor {
        return Err("Request name already bound to different inputs".into());
    }
    Ok(saved)
}

fn authenticated<T>(dir: &Path, message: T) -> Result<tonic::Request<T>> {
    let mut req = tonic::Request::new(message);
    req.metadata_mut().insert(
        "authorization",
        fs::read_to_string(dir.join("token"))?.parse()?,
    );
    Ok(req)
}

async fn connect(dir: &Path) -> Result<PlatformClient<Channel>> {
    let cfg = load(&dir.join("settings.json"))?;
    let tls = ClientTlsConfig::new()
        .ca_certificate(Certificate::from_pem(fs::read(dir.join("tls.pem"))?));
    let channel = Channel::from_shared(format!("https://127.0.0.1:{}", cfg["port"]))?
        .tls_config(tls)?
        .connect_timeout(Duration::from_secs(3))
        .timeout(Duration::from_secs(30))
        .connect()
        .await?;
    Ok(PlatformClient::new(channel))
}

pub async fn execute(action: &str, label: &str, executor: &str) -> Result<Value> {
    let dir = home()?;
    match action {
        "start"|"stop"|"restart"|"reset"|"open"=>{
            state(&dir)?;
            control(action)?;
        }
        "status"|"diagnose"|"gpu-on"|"gpu-off"=>{},
        _=>return Err("Expected start, status, diagnose NAME [cpu|gpu|extension|extension-gpu], gpu-on, gpu-off, stop, restart or reset".into())
    }
    let info = state(&dir)?;
    if info["state"] != "running" {
        if matches!(action, "diagnose" | "gpu-on" | "gpu-off") {
            return Err("Start the backend first".into());
        }
        return Ok(json!({"state":info["state"],"reason":info["reason"]}));
    }
    if action == "diagnose" {
        let saved = prepare(&dir, label, executor)?;
        let reply = connect(&dir)
            .await?
            .submit_diagnostic(authenticated(&dir, saved)?)
            .await?
            .into_inner();
        return Ok(serde_json::to_value(reply)?);
    }
    let mut client = connect(&dir).await?;
    let health = if matches!(action, "gpu-on" | "gpu-off") {
        client
            .set_gpu(authenticated(
                &dir,
                GpuRequest {
                    enabled: action == "gpu-on",
                },
            )?)
            .await?
            .into_inner()
    } else {
        client
            .get_health(authenticated(&dir, Empty {})?)
            .await?
            .into_inner()
    };
    if health.contract_major != 1 {
        return Err("Incompatible API. Existing backend left running.".into());
    }
    if matches!(action, "start" | "open")
        && health.provider_enabled
            != env::var("ENABLE_PYTHIA_CORE")
                .unwrap_or_default()
                .eq_ignore_ascii_case("true")
    {
        return Err(
            "Configuration conflict. Stop the running backend before switching deployments.".into(),
        );
    }
    let mut data = serde_json::to_value(health)?;
    data["state"] = json!("running");
    Ok(data)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn saves_before_network_and_refuses_rebinding() -> Result<()> {
        let dir = env::temp_dir().join(Uuid::new_v4().to_string());
        fs::create_dir(&dir)?;
        fs::write(dir.join("dataset"), "fixture-1")?;
        let first = prepare(&dir, "sample", "cpu")?;
        assert_eq!(first, prepare(&dir, "sample", "cpu")?);
        assert!(prepare(&dir, "sample", "gpu").is_err());
        assert!(prepare(&dir, "../escape", "cpu").is_err());
        fs::write(dir.join("dataset"), "fixture-2")?;
        assert!(prepare(&dir, "sample", "cpu").is_err());
        fs::remove_file(dir.join("requests/request-sample.json"))?;
        fs::remove_dir(dir.join("requests"))?;
        fs::remove_file(dir.join("dataset"))?;
        fs::remove_dir(dir)?;
        Ok(())
    }
}
