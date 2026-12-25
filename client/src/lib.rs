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

mod decimal;
pub mod events;
pub mod market;

mod wire {
    tonic::include_proto!("pythia.v1");
}
use wire::{platform_client::PlatformClient, Empty, GpuRequest, Submission};

#[cfg(test)]
mod runtime_contract;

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

fn valid_id(s: &str) -> bool {
    s.len() == 32 && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

// Only expose confirmed offline identities. Missing or malformed state cannot
// supply a confirmation, even if a caller has observed a failed health probe.
fn confirmation(info: &Value) -> Option<Value> {
    let item = &info["transition"];
    let kind = match info["state"].as_str()? {
        "failed" => "backend_failed",
        "stopped" => "backend_stopped",
        _ => return None,
    };
    let id = item["event_id"].as_str()?;
    let at = item["occurred_at_unix_ms"].as_i64()?;
    let launch = item["launch"].as_str()?;
    if !valid_id(id)
        || at <= 0
        || item["kind"] != kind
        || info["launch"] != launch
        || !(valid_id(launch) || (kind == "backend_stopped" && launch.is_empty()))
    {
        return None;
    }
    Some(json!({"event_id":id, "occurred_at_unix_ms":at.to_string(), "launch":launch, "kind":kind}))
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
            return Ok(json!({"state":"stale","reason":reason,
                "history_incomplete":info["history_incomplete"] == true}));
        }
        if info["state"] == "running" && !owned(dir, "backend.lock")? {
            return Ok(
                json!({"state":"recovering","reason":"Waiting for the supervisor.",
                "history_incomplete":info["history_incomplete"] == true}),
            );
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

fn request_path(dir: &Path, label: &str) -> Result<PathBuf> {
    if label.is_empty()
        || label.len() > 60
        || !label
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"-_".contains(&c))
    {
        return Err("Use 1–60 letters, digits, hyphens or underscores for the request name".into());
    }
    Ok(dir.join("Requests").join(format!("request-{label}.json")))
}

fn validate_inputs(executor: &str, dataset: &str) -> Result<()> {
    if executor.is_empty()
        || executor.len() > 128
        || !executor.bytes().enumerate().all(|(i, b)| {
            b.is_ascii_alphanumeric() || b == b'_' || (i > 0 && matches!(b, b'.' | b'-'))
        })
    {
        return Err("Unknown executor".into());
    }
    if dataset.len() != 64
        || !dataset
            .bytes()
            .all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f'))
    {
        return Err("Invalid dataset version".into());
    }
    Ok(())
}

fn read_saved(path: &Path) -> Result<Submission> {
    let bytes = match fs::read(path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            return Err("No saved request with this name".into());
        }
        other => other?,
    };
    let saved: Submission = serde_json::from_slice(&bytes)?;
    validate_inputs(&saved.executor, &saved.dataset)?;
    if Uuid::parse_str(&saved.submission_id)?.to_string() != saved.submission_id {
        return Err("Invalid saved submission ID".into());
    }
    Ok(saved)
}

// A named request is immutable. Publish a fully synced file without clobbering a
// concurrent writer. All contenders then use the winner's original UUID.
fn prepare(dir: &Path, label: &str, executor: &str, active: &str) -> Result<Submission> {
    let path = request_path(dir, label)?;
    validate_inputs(executor, active)?;
    if !path.exists() {
        let queue = dir.join("Requests");
        fs::create_dir_all(&queue)?;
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
    let saved = read_saved(&path)?;
    if saved.executor != executor {
        return Err("Request name already bound to different inputs".into());
    }
    Ok(saved)
}

fn checked_receipt(id: &str, reply: wire::Receipt) -> Result<Value> {
    if reply.submission_id != id || reply.worker_pid == 0 || reply.row_count == 0 {
        return Err("Invalid receipt for this submission".into());
    }
    Ok(serde_json::to_value(reply)?)
}

fn authenticated<T>(dir: &Path, message: T) -> Result<tonic::Request<T>> {
    let mut req = tonic::Request::new(message);
    req.metadata_mut().insert(
        "authorization",
        fs::read_to_string(dir.join("Credentials/token"))?.parse()?,
    );
    Ok(req)
}

async fn connect(dir: &Path) -> Result<Channel> {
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
    Ok(channel)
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
    let channel = connect(dir).await?;
    observe(dir, channel).await
}

async fn observe(dir: &Path, channel: Channel) -> Result<(PlatformClient<Channel>, wire::Health)> {
    let mut client = PlatformClient::new(channel);
    let health = client
        .get_health(authenticated(dir, Empty {})?)
        .await?
        .into_inner();
    Ok((client, health))
}

// A saved binding can outlive its original worker. Only check registration for
// a new name. The host still arbitrates eligibility and all durable replay.
fn validate_new_executor(health: &wire::Health, executor: &str) -> Result<()> {
    let Some(catalog) = &health.worker_catalog else {
        return match executor {
            "cpu" | "gpu" => Ok(()),
            _ => Err("Worker catalog unavailable. Use a built-in worker.".into()),
        };
    };
    let mut entries = catalog.types.iter().filter_map(|entry| {
        let req = entry.requirements.as_ref()?;
        (req.worker_type == executor).then_some((entry, req))
    });
    let Some((worker, req)) = entries.next() else {
        return Err("Unknown executor. Check status for registered worker keys.".into());
    };
    let gpu = req.gpu_slots == 1;
    let supported = match executor {
        "cpu" => {
            worker.owner == 1 && !worker.accepts_input_ref && !gpu && !health.cpu_pids.is_empty()
        }
        "gpu" => worker.owner == 1 && !worker.accepts_input_ref && gpu && health.gpu_pid != 0,
        _ => worker.owner == 2 && health.provider_ready && health.provider_enabled,
    };
    if entries.next().is_some()
        || !supported
        || !worker.available
        || worker.label.trim().is_empty()
        || req.cpu_slots != 1
        || req.memory_mib == 0
        || req.gpu_slots > 1
        || gpu != (req.vram_mib > 0)
        || (gpu && !health.gpu_enabled)
    {
        return Err("Worker unavailable or unsupported. Check status.".into());
    }
    Ok(())
}

// One JSON projection for the CLI and desktop. An observation can lose its
// launch while the RPC is in flight, including the reply to SetGpu.
fn health_view(
    mut health: wire::Health,
    configured: &str,
    launch: &str,
    current: &Value,
) -> Result<Value> {
    if current["state"] != "running" || current["launch"] != launch {
        return Ok(json!({"state":"conflict","reason":"Backend launch changed. Refresh status."}));
    }
    if let Some(reason) = conflict(&health, configured, launch) {
        return Ok(json!({"state":"conflict","reason":reason}));
    }
    if let Some(resources) = &mut health.resources {
        for scope in [
            &mut resources.machine,
            &mut resources.job,
            &mut resources.gpu,
        ] {
            if let Some(sample) = scope {
                if sample.observed_at_unix_ms <= 0 {
                    *scope = None;
                } else {
                    sample.utilization_percent = sample
                        .utilization_percent
                        .filter(|percent| (0.0..=100.0).contains(percent));
                }
            }
        }
    }
    let mut data = serde_json::to_value(health)?;
    data["state"] = json!("running");
    Ok(data)
}

pub async fn execute(action: &str, label: &str, executor: &str) -> Result<Value> {
    let dir = runtime_root()?;
    let warning = dir.join("State/history-incomplete");
    let info = state(&dir)?;
    let incomplete = info["history_incomplete"] == true;
    let mut result = request(dir, info, action, label, executor).await?;
    if !matches!(action, "diagnose" | "receipt")
        && (incomplete
            || result["event_feed"]["history_incomplete"] == true
            || warning.try_exists().unwrap_or(true))
    {
        result["history_incomplete"] = json!(true);
    }
    Ok(result)
}

async fn request(
    dir: PathBuf,
    mut info: Value,
    action: &str,
    label: &str,
    executor: &str,
) -> Result<Value> {
    match action {
        "open" if info["state"] != "new" => {}
        "start" | "stop" | "restart" | "reset" | "open" => {
            control(action)?;
            info = state(&dir)?;
        }
        "status" | "diagnose" | "receipt" | "gpu-on" | "gpu-off" => {}
        _ => return Err("Expected start, status, events [LIMIT [GENERATION SEQUENCE]], diagnose NAME [WORKER_KEY] (see status for worker_catalog), receipt NAME, gpu-on, gpu-off, stop, restart or reset".into()),
    }
    if info["state"] != "running" {
        if matches!(action, "diagnose" | "receipt" | "gpu-on" | "gpu-off") {
            return Err(info["reason"]
                .as_str()
                .unwrap_or("Start the backend first")
                .to_owned()
                .into());
        }
        let mut status = json!({"state":info["state"],"reason":info["reason"]});
        if let Some(item) = confirmation(&info) {
            status["transition"] = item;
        }
        return Ok(status);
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
    if matches!(action, "diagnose" | "receipt") {
        let lookup = action == "receipt";
        let saved = if lookup {
            read_saved(&request_path(&dir, label)?)?
        } else {
            if !request_path(&dir, label)?.try_exists()? {
                validate_new_executor(&health, executor)?;
            }
            prepare(&dir, label, executor, &health.dataset)?
        };
        let id = saved.submission_id.clone();
        let request = for_launch(&dir, saved, launch)?;
        let reply = if lookup {
            match client.get_receipt(request).await {
                Err(e) if e.code() == tonic::Code::Unimplemented => {
                    return Err("This backend does not support receipt lookup".into());
                }
                Err(e) if e.code() == tonic::Code::NotFound => {
                    return Err("No committed receipt for this request".into());
                }
                other => other?,
            }
        } else {
            client.submit_diagnostic(request).await?
        };
        return checked_receipt(&id, reply.into_inner());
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
    health_view(health, &configured, launch, &state(&dir)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn confirmations_require_matching_terminal_state_and_bounded_fields() {
        let mut item = json!({"event_id":"a".repeat(32), "occurred_at_unix_ms":42, "launch":"", "kind":"backend_stopped"});
        let mut info = json!({"state":"stopped","launch":"","transition":item});
        info["transition"]["unexpected"] = json!("private");
        item["occurred_at_unix_ms"] = json!("42");
        assert_eq!(confirmation(&info), Some(item));
        info["state"] = json!("unavailable");
        assert!(confirmation(&info).is_none());
        info["state"] = json!("stopped");
        info["transition"]["event_id"] = json!("invalid");
        assert!(confirmation(&info).is_none());
    }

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
        let a = "a".repeat(64);
        let b = "b".repeat(64);
        let path = request_path(&dir, "sample")?;
        assert!(read_saved(&path).is_err());
        assert!(!dir.join("Requests").exists());
        for invalid in ["", "../escape", "name.json", &"a".repeat(61)] {
            assert!(request_path(&dir, invalid).is_err());
        }
        let first = prepare(&dir, "sample", "sample.accelerator", &a)?;
        assert_eq!(first.dataset, a);
        assert_eq!(first, prepare(&dir, "sample", "sample.accelerator", &b)?);
        assert!(prepare(&dir, "sample", "cpu", &b).is_err());
        assert_eq!(first, read_saved(&path)?);
        assert_eq!(prepare(&dir, "next", "cpu", &b)?.dataset, b);
        for (field, invalid) in [
            ("dataset", "x".repeat(64)),
            ("dataset", "a".repeat(63)),
            ("executor", "../bad".to_owned()),
            ("input_ref", "unexpected".to_owned()),
            ("submission_id", first.submission_id.replace('-', "")),
            ("submission_id", "bad".to_owned()),
        ] {
            let mut data = serde_json::to_value(&first)?;
            data[field] = json!(invalid);
            fs::write(&path, data.to_string())?;
            assert!(read_saved(&path).is_err());
            assert_eq!(load(&path)?, data);
        }
        fs::remove_file(path)?;
        fs::remove_file(dir.join("Requests/request-next.json"))?;
        fs::remove_dir(dir.join("Requests"))?;
        fs::remove_dir(dir)?;
        Ok(())
    }

    #[test]
    fn checks_receipt_identity_and_keeps_cli_numbers() -> Result<()> {
        let id = Uuid::new_v4().to_string();
        let mut receipt = wire::Receipt {
            submission_id: id.clone(),
            worker_pid: 17,
            row_count: 9_007_199_254_740_993,
            checksum: u64::MAX,
        };
        let value = checked_receipt(&id, receipt.clone())?;
        assert_eq!(value["row_count"].as_u64(), Some(receipt.row_count));
        assert_eq!(value["checksum"].as_u64(), Some(u64::MAX));
        assert!(checked_receipt("different", receipt.clone()).is_err());
        receipt.worker_pid = 0;
        assert!(checked_receipt(&id, receipt.clone()).is_err());
        receipt.worker_pid = 17;
        receipt.row_count = 0;
        assert!(checked_receipt(&id, receipt).is_err());
        Ok(())
    }
}
