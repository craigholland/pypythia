//! One desktop connection. A view can observe or request an action, never start a poller.
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    sync::{mpsc, Arc, Mutex},
    thread,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tauri::ipc::Channel;

type Reply = Result<Value, String>;

#[derive(Default)]
struct Connection {
    revision: u64,
    acting: bool,
    latest: Option<Value>,
    views: HashMap<String, Channel<Value>>,
}

impl Connection {
    // Tauri channels order messages per view. Serialize replay with publication.
    fn publish(&mut self, reply: Reply) {
        let mut snapshot =
            reply.unwrap_or_else(|reason| json!({"state":"unavailable","reason":reason}));
        // Classify samples at native receipt. Replaying to a later subscriber
        // must not reset that clock or make identical observations disagree.
        if snapshot["state"] == "running" && snapshot["resources"].is_object() {
            let received = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default();
            snapshot["desktop_received_at_unix_ms"] = json!(received.as_millis().to_string());
        }
        self.views
            .retain(|_, channel| channel.send(snapshot.clone()).is_ok());
        self.latest = Some(snapshot);
    }
}

pub struct Runtime {
    connection: Arc<Mutex<Connection>>,
    stop: mpsc::Sender<()>,
}

impl Runtime {
    pub fn start() -> std::io::Result<Self> {
        Self::monitor(Duration::from_secs(4), |action| {
            tauri::async_runtime::block_on(pythia_client::execute(action, "", ""))
                .map_err(|err| err.to_string())
        })
    }

    fn monitor(
        period: Duration,
        observe: impl Fn(&str) -> Reply + Send + 'static,
    ) -> std::io::Result<Self> {
        let (stop, done) = mpsc::channel();
        let connection = Arc::new(Mutex::new(Connection::default()));
        let shared = connection.clone();
        thread::Builder::new()
            .name("desktop-health".into())
            .spawn(move || {
                // Never hold the lock across transport. Only the current revision
                // may publish, even if a user acts before this thread starts.
                let observe_at = |action, revision| {
                    #[cfg(debug_assertions)]
                    if crate::smoke::enabled() {
                        println!("OBSERVE {action}");
                    }
                    let result = observe(action);
                    let mut state = shared.lock().unwrap();
                    if state.revision == revision {
                        state.publish(result);
                    }
                };
                observe_at("open", 0);
                // An explicit stop survives reconnects. Only startup uses open.
                while matches!(
                    done.recv_timeout(period),
                    Err(mpsc::RecvTimeoutError::Timeout)
                ) {
                    let revision = {
                        let state = shared.lock().unwrap();
                        if state.acting {
                            continue;
                        }
                        state.revision
                    };
                    observe_at("status", revision);
                }
            })?;
        Ok(Self { connection, stop })
    }

    pub fn subscribe(&self, label: &str, updates: Channel<Value>) -> Result<(), String> {
        let mut state = self.connection.lock().unwrap();
        if let Some(snapshot) = &state.latest {
            updates.send(snapshot.clone()).map_err(|e| e.to_string())?;
        }
        // A reload can replace the entire document without running React cleanup.
        state.views.insert(label.to_owned(), updates);
        Ok(())
    }

    pub fn detach(&self, label: &str, id: Option<u32>) {
        let mut state = self.connection.lock().unwrap();
        if id.is_none() || state.views.get(label).map(Channel::id) == id {
            state.views.remove(label);
        }
    }

    pub fn shutdown(&self) {
        let _ = self.stop.send(());
        self.connection.lock().unwrap().views.clear();
    }

    #[cfg(debug_assertions)]
    pub fn subscriber_count(&self) -> usize {
        self.connection.lock().unwrap().views.len()
    }

    pub async fn operate(&self, action: &str, label: &str, executor: &str) -> Reply {
        if !matches!(
            action,
            "status"
                | "start"
                | "restart"
                | "stop"
                | "reset"
                | "gpu-on"
                | "gpu-off"
                | "diagnose"
                | "receipt"
        ) {
            return Err("Unknown desktop action".into());
        }
        self.begin()?;
        let reply = pythia_client::execute(action, label, executor)
            .await
            .map_err(|e| e.to_string());
        self.finish(action, reply)
    }

    fn begin(&self) -> Result<(), String> {
        let mut state = self.connection.lock().unwrap();
        if state.acting {
            return Err("Another desktop action is pending. Try again.".into());
        }
        state.acting = true;
        state.revision += 1;
        Ok(())
    }

    fn finish(&self, action: &str, reply: Reply) -> Reply {
        let mut state = self.connection.lock().unwrap();
        state.acting = false;
        if matches!(action, "diagnose" | "receipt") {
            return reply;
        }
        state.publish(reply);
        Ok(Value::Null)
    }
}

#[cfg(test)]
mod tests;
