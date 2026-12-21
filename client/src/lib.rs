//! Shared native transport. The WebView never sees local credentials.
use serde_json::{json, Value};
use std::{
    env, fs,
    io::{Read, Write},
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

fn runtime_root() -> Result<PathBuf> {
    let home = env::var_os("PYPYTHIA_HOME").filter(|s| !s.is_empty());
    let runtime = env::var_os("PYPYTHIA_RUNTIME").filter(|s| !s.is_empty());
    let root = match (home, runtime) {
        (Some(parent), None) => PathBuf::from(parent).join("Runtime"),
        (None, Some(dir)) => PathBuf::from(dir),
        _ => return Err("Set exactly one of PYPYTHIA_HOME or PYPYTHIA_RUNTIME".into()),
    };
    if !root.is_absolute() {
        return Err("Use an absolute runtime location".into());
    }
    Ok(root)
}

fn load(file: &Path) -> Result<Value> {
    Ok(serde_json::from_slice(&fs::read(file)?)?)
}

fn state(dir: &Path) -> Result<Value> {
    if !dir.join("Config/settings.json").is_file() {
        return Err("Initialize a fresh runtime with backend.database init first".into());
    }
    let file = dir.join("State/state.json");
    if !file.exists() {
        return Ok(json!({"state":"new"}));
    }
    let info = load(&file)?;
    if matches!(
        info["state"].as_str(),
        Some("starting" | "running" | "recovering")
    ) {
        if !owned(dir, "supervisor.lock")? {
            let reason = if owned(dir, "backend.lock")? {
                "Supervisor missing. Use stop to drain the remaining backend, then start."
            } else {
                "Supervisor missing. Use reset to confirm both processes are gone, then start."
            };
            return Ok(json!({"state":"stale","reason":reason}));
        }
        if info["state"] == "running" && !owned(dir, "backend.lock")? {
            return Ok(json!({"state":"recovering","reason":"Waiting for the supervisor."}));
        }
    }
    Ok(info)
}

// The Windows supervisor and backend hold exclusive byte-range locks. Read
// without creating files, acquiring a lock or trusting a PID from an old session.
fn owned(dir: &Path, name: &str) -> Result<bool> {
    let mut file = match fs::File::open(dir.join("State").join(name)) {
        Ok(file) => file,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(false),
        Err(e) => return Err(e.into()),
    };
    match file.read(&mut [0]) {
        Err(e) if e.raw_os_error() == Some(33) => Ok(true), // ERROR_LOCK_VIOLATION
        Err(e) => Err(e.into()),
        Ok(_) => Ok(false),
    }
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
fn prepare(dir: &Path, label: &str, executor: &str, active: &str) -> Result<Submission> {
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
    let queue = dir.join("Requests");
    fs::create_dir_all(&queue)?;
    let path = queue.join(format!("request-{label}.json"));
    if !path.exists() {
        let id = Uuid::new_v4().to_string();
        let temp = queue.join(format!("{id}.tmp"));
        let data = Submission {
            submission_id: id,
            dataset: active.to_owned(),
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
    if saved.executor != executor {
        return Err("Request name already bound to different inputs".into());
    }
    Ok(saved)
}

fn authenticated<T>(dir: &Path, message: T) -> Result<tonic::Request<T>> {
    let mut req = tonic::Request::new(message);
    req.metadata_mut().insert(
        "authorization",
        fs::read_to_string(dir.join("Credentials/token"))?.parse()?,
    );
    Ok(req)
}

async fn connect(dir: &Path) -> Result<PlatformClient<Channel>> {
    let cfg = load(&dir.join("Config/settings.json"))?;
    let tls = ClientTlsConfig::new().ca_certificate(Certificate::from_pem(fs::read(
        dir.join("Credentials/tls.pem"),
    )?));
    let channel = Channel::from_shared(format!("https://127.0.0.1:{}", cfg["port"]))?
        .tls_config(tls)?
        .connect_timeout(Duration::from_secs(3))
        .timeout(Duration::from_secs(30))
        .connect()
        .await?;
    Ok(PlatformClient::new(channel))
}

fn conflict(health: &wire::Health, configured: &str, launch: &str) -> Option<&'static str> {
    if health.contract_major != 1 {
        return Some("Incompatible API. Stop the backend and use a compatible build.");
    }
    if launch.is_empty() || health.launch != launch {
        return Some("Backend launch changed. Refresh status or stop the old backend.");
    }
    let required = match configured.to_ascii_lowercase().as_str() {
        "true" => true,
        "false" => false,
        _ => return Some("ENABLE_PYTHIA_CORE must be true or false."),
    };
    // A disconnected provider is still the requested deployment.
    (required != health.provider_enabled)
        .then_some("Configuration conflict. Stop the running backend before switching deployments.")
}

fn for_launch<T>(dir: &Path, message: T, launch: &str) -> Result<tonic::Request<T>> {
    let mut req = authenticated(dir, message)?;
    req.metadata_mut()
        .insert("x-pythia-launch", launch.parse()?);
    Ok(req)
}

async fn probe(dir: &Path) -> Result<(PlatformClient<Channel>, wire::Health)> {
    let mut client = connect(dir).await?;
    let health = client
        .get_health(authenticated(dir, Empty {})?)
        .await?
        .into_inner();
    Ok((client, health))
}

pub async fn execute(action: &str, label: &str, executor: &str) -> Result<Value> {
    let dir = runtime_root()?;
    let mut info = state(&dir)?;
    match action {
        "open" if info["state"] != "new" => {}
        "start" | "stop" | "restart" | "reset" | "open" => {
            control(action)?;
            info = state(&dir)?;
        }
        "status" | "diagnose" | "gpu-on" | "gpu-off" => {}
        _ => return Err("Expected start, status, diagnose NAME [cpu|gpu|extension|extension-gpu], gpu-on, gpu-off, stop, restart or reset".into()),
    }
    if info["state"] != "running" {
        if matches!(action, "diagnose" | "gpu-on" | "gpu-off") {
            return Err(info["reason"]
                .as_str()
                .unwrap_or("Start the backend first")
                .to_owned()
                .into());
        }
        return Ok(json!({"state":info["state"],"reason":info["reason"]}));
    }
    let launch = info["launch"].as_str().unwrap_or_default();
    let configured = env::var("ENABLE_PYTHIA_CORE").unwrap_or_else(|_| "false".into());
    let (mut client, mut health) = match probe(&dir).await {
        Ok(pair) => pair,
        Err(err) if matches!(action, "status" | "open") => {
            return Ok(json!({"state":"unavailable","reason":format!(
                "Backend health unavailable ({err}). Retry status or use stop and inspect backend.log."
            )}));
        }
        Err(err) => return Err(err),
    };
    if let Some(reason) = conflict(&health, &configured, launch) {
        if matches!(action, "open" | "status") {
            return Ok(json!({"state":"conflict","reason":reason}));
        }
        return Err(reason.into());
    }
    if action == "diagnose" {
        let saved = prepare(&dir, label, executor, &health.dataset)?;
        let reply = client
            .submit_diagnostic(for_launch(&dir, saved, launch)?)
            .await?
            .into_inner();
        return Ok(serde_json::to_value(reply)?);
    }
    if matches!(action, "gpu-on" | "gpu-off") {
        let message = GpuRequest {
            enabled: action == "gpu-on",
        };
        health = client
            .set_gpu(for_launch(&dir, message, launch)?)
            .await?
            .into_inner();
    }
    let mut data = serde_json::to_value(health)?;
    data["state"] = json!("running");
    Ok(data)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checks_the_deployment_not_transient_readiness() {
        let mut h = wire::Health {
            contract_major: 1,
            launch: "current".into(),
            ..Default::default()
        };
        assert!(conflict(&h, "true", "current").is_some());
        assert!(conflict(&h, "false", "current").is_none());
        assert!(conflict(&h, "invalid", "current").is_some());
        h.provider_enabled = true;
        assert!(conflict(&h, "true", "current").is_none());
        assert!(conflict(&h, "false", "current").is_some());
        assert!(conflict(&h, "true", "stale").is_some());
        h.contract_major += 1;
        assert!(conflict(&h, "true", "current").is_some());
    }

    #[test]
    fn saves_before_network_and_refuses_rebinding() -> Result<()> {
        let dir = env::temp_dir().join(Uuid::new_v4().to_string());
        fs::create_dir(&dir)?;
        let first = prepare(&dir, "sample", "cpu", "fixture-1")?;
        assert_eq!(first.dataset, "fixture-1");
        assert_eq!(first, prepare(&dir, "sample", "cpu", "fixture-2")?);
        assert!(prepare(&dir, "sample", "gpu", "fixture-2").is_err());
        assert!(prepare(&dir, "../escape", "cpu", "fixture-1").is_err());
        assert_eq!(
            prepare(&dir, "next", "cpu", "fixture-2")?.dataset,
            "fixture-2"
        );
        fs::remove_file(dir.join("Requests/request-sample.json"))?;
        fs::remove_file(dir.join("Requests/request-next.json"))?;
        fs::remove_dir(dir.join("Requests"))?;
        fs::remove_dir(dir)?;
        Ok(())
    }
}
