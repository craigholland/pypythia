//! One read-only delivery loop per application. Windows only subscribe to its projection.
use super::archive::Archive;
use crate::profile::Store;
use pythia_client::events::{self, Batch, RuntimeCursor, RuntimeEvent};
use serde::Serialize;
use serde_json::Value;
use std::{
    collections::HashMap,
    path::Path,
    sync::{
        mpsc::{self, Receiver, Sender},
        Arc,
    },
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tauri::ipc::Channel;

const POLL: Duration = Duration::from_secs(2);
const MAX_DELAY: Duration = Duration::from_secs(32);

#[derive(Clone, Copy, Default, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Status {
    #[default]
    Waiting,
    Offline,
    Unsupported,
    CatchingUp,
    Current,
    Unavailable,
}

#[derive(Clone, Default, Serialize, PartialEq)]
pub struct Inbox {
    history: Archive,
    status: Status,
    incomplete: bool,
    storage_failed: bool,
}

pub(super) enum Message {
    Observe(Value),
    Attach(String, u32, Channel<Inbox>),
    Detach(String, Option<u32>),
}

fn confirmation(status: &Value) -> Option<RuntimeEvent> {
    // Shared client already matched the transition to the state and launch.
    let item = &status["transition"];
    let (kind, severity) = match (status["state"].as_str()?, item["kind"].as_str()?) {
        ("stopped", "backend_stopped") => (3, 1),
        ("failed", "backend_failed") => (4, 3),
        _ => return None,
    };
    let event = RuntimeEvent {
        event_id: item["event_id"].as_str()?.into(),
        launch: item["launch"].as_str()?.into(),
        occurred_at_unix_ms: item["occurred_at_unix_ms"].as_str()?.parse().ok()?,
        component: "supervisor".into(),
        kind,
        severity,
        ..Default::default()
    };
    events::valid_content(&event).then_some(event)
}

#[derive(Default)]
struct Delivery {
    inbox: Inbox,
    launch: Option<String>,
    warning: bool,
    loaded: bool,
    dirty: bool,
}

impl Delivery {
    fn observe(&mut self, status: &Value, now: i64) {
        let online = status["state"] == "running";
        let feed = &status["event_feed"];
        self.warning = status["history_incomplete"] == true || feed["history_incomplete"] == true;
        // An ordinary health refresh cannot certify an earlier incomplete page.
        // A successful read below reconciles both sources.
        self.inbox.incomplete |= self.warning;
        if online && feed.is_object() {
            if self.launch.as_deref() != status["launch"].as_str() {
                self.launch = status["launch"].as_str().map(String::from);
                self.inbox.status = Status::CatchingUp;
            }
            if feed["available"] == false {
                self.inbox.status = Status::Unavailable;
            }
        } else {
            self.launch = None;
            self.inbox.status = if online {
                Status::Unsupported
            } else if !matches!(status["state"].as_str(), Some("stopped" | "failed" | "new")) {
                Status::Unavailable
            } else {
                Status::Offline
            };
            if let Some(event) = confirmation(status) {
                self.dirty |= self.inbox.history.confirm(event, now);
            }
        }
    }

    // Keep confirmed offline events visible even when the profile cannot be written.
    // Never overwrite an unreadable cache with an empty one.
    fn prepare(&mut self, dir: Option<&Path>, now: i64) -> std::io::Result<()> {
        self.dirty |= self.inbox.history.expire(now);
        let dir = dir.ok_or(std::io::ErrorKind::PermissionDenied)?;
        if !self.loaded {
            let mut history = Archive::load(dir)?;
            for row in self.inbox.history.events.drain(..) {
                history.confirm(row.event, now);
            }
            self.dirty |= history.expire(now);
            self.inbox.history = history;
            self.loaded = true;
        }
        if self.dirty {
            self.inbox.history.save(dir)?;
            self.dirty = false;
        }
        Ok(())
    }

    fn next_delay(&self, requested: Duration, delay: &mut Duration) -> Duration {
        if self.inbox.storage_failed
            || (self.launch.is_some()
                && matches!(self.inbox.status, Status::Unavailable | Status::Unsupported))
        {
            let wait = *delay;
            *delay = (*delay * 2).min(MAX_DELAY);
            wait
        } else {
            *delay = POLL;
            requested
        }
    }

    fn poll(
        &mut self,
        dir: Option<&Path>,
        now: i64,
        read: impl FnOnce(Option<RuntimeCursor>) -> pythia_client::Result<Batch>,
    ) -> Duration {
        self.inbox.storage_failed = self.prepare(dir, now).is_err();
        let Some(dir) = dir.filter(|_| !self.inbox.storage_failed && self.launch.is_some()) else {
            return POLL;
        };
        let batch = match read(self.inbox.history.next.clone()) {
            Ok(batch) => batch,
            Err(error) => {
                self.inbox.status = if error.is::<events::Unsupported>() {
                    Status::Unsupported
                } else {
                    Status::Unavailable
                };
                return POLL;
            }
        };
        let more = batch.page.has_more;
        self.inbox.incomplete = self.warning || batch.history_incomplete;
        if let Some(candidate) = self.inbox.history.receive(batch.page, now) {
            if candidate.save(dir).is_err() {
                self.inbox.storage_failed = true;
                return POLL;
            }
            self.inbox.history = candidate;
        }
        self.inbox.status = if more {
            Status::CatchingUp
        } else {
            Status::Current
        };
        if more {
            Duration::ZERO
        } else {
            POLL
        }
    }
}

fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as i64
}

pub(super) fn start(store: Arc<Store>) -> std::io::Result<Sender<Message>> {
    let (sender, incoming) = mpsc::channel();
    thread::Builder::new()
        .name("desktop-events".into())
        .spawn(move || {
            run(incoming, store.writer_directory(), |after| {
                tauri::async_runtime::block_on(events::read(256, after))
            });
        })?;
    Ok(sender)
}

fn run(
    incoming: Receiver<Message>,
    dir: Option<&Path>,
    mut read: impl FnMut(Option<RuntimeCursor>) -> pythia_client::Result<Batch>,
) {
    let mut delivery = Delivery::default();
    let mut views = HashMap::new();
    let mut deadline = Instant::now();
    let mut delay = POLL;
    let mut published = None;
    loop {
        match incoming.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
            Ok(Message::Attach(label, id, channel)) => {
                if channel.send(delivery.inbox.clone()).is_ok() {
                    views.insert(label, (id, channel));
                }
                continue;
            }
            Ok(Message::Detach(label, id)) => {
                if id.is_none() || views.get(&label).map(|(id, _)| *id) == id {
                    views.remove(&label);
                }
                continue;
            }
            Ok(Message::Observe(status)) => {
                let prior = delivery.launch.clone();
                let count = delivery.inbox.history.events.len();
                delivery.observe(&status, now());
                if prior != delivery.launch || delivery.inbox.history.events.len() != count {
                    deadline = Instant::now();
                    delay = POLL;
                }
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => return,
            Err(mpsc::RecvTimeoutError::Timeout) => {}
        }
        if Instant::now() >= deadline {
            let cadence = delivery.poll(dir, now(), &mut read);
            deadline = Instant::now() + delivery.next_delay(cadence, &mut delay);
        }
        if published.as_ref() != Some(&delivery.inbox) {
            views.retain(|_, (_, channel)| channel.send(delivery.inbox.clone()).is_ok());
            published = Some(delivery.inbox.clone());
        }
    }
}

#[cfg(test)]
mod tests;
