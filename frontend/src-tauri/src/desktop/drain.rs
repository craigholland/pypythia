//! A primary operation needs an acknowledgement from each *other* WebView.
//! Never hold the arrangement lock while those views are finishing their writes.
use super::Result;
use std::{
    collections::BTreeSet,
    sync::{Condvar, Mutex},
    time::Duration,
};
use tauri::{AppHandle, Emitter, Manager};
use uuid::Uuid;

#[derive(Default)]
struct Round {
    token: String,
    pending: BTreeSet<String>,
    failed: bool,
}
#[derive(Default)]
pub struct Drain {
    round: Mutex<Round>,
    ready: Condvar,
}

impl Drain {
    pub fn acknowledge(&self, label: &str, token: String, saved: bool) {
        let mut round = self.round.lock().unwrap();
        if round.token == token && round.pending.remove(label) {
            round.failed |= !saved;
            self.ready.notify_all();
        }
    }

    pub fn run<T>(&self, app: &AppHandle, action: impl FnOnce() -> Result<T>) -> Result<T> {
        let windows = app
            .webview_windows()
            .into_values()
            .filter(|w| w.label() != "main")
            .collect::<Vec<_>>();
        let token = Uuid::new_v4().to_string();
        {
            let mut round = self.round.lock().unwrap();
            if !round.token.is_empty() {
                return Err("Another layout operation is in progress.".into());
            }
            *round = Round {
                token: token.clone(),
                pending: windows.iter().map(|w| w.label().to_string()).collect(),
                failed: false,
            };
        }
        let result = (|| {
            for window in &windows {
                window.emit_to(window.label(), "layout-prepare", &token)?;
            }
            #[cfg(debug_assertions)]
            if crate::smoke::enabled() {
                crate::smoke::preparing();
            }
            let (round, _) = self
                .ready
                .wait_timeout_while(self.round.lock().unwrap(), Duration::from_secs(5), |r| {
                    !r.failed && !r.pending.is_empty()
                })
                .unwrap();
            if round.failed || !round.pending.is_empty() {
                return Err(
                    "Another window could not finish saving. Check that window and try again."
                        .into(),
                );
            }
            drop(round);
            action()
        })();
        for window in windows {
            let _ = window.emit_to(window.label(), "layout-release", &token);
        }
        *self.round.lock().unwrap() = Round::default();
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stale_duplicate_and_unrelated_acks_cannot_approve_a_failed_write() {
        let d = Drain::default();
        *d.round.lock().unwrap() = Round {
            token: "now".into(),
            pending: ["one".into(), "two".into()].into(),
            failed: false,
        };
        d.acknowledge("two", "old".into(), true);
        d.acknowledge("main", "now".into(), true);
        d.acknowledge("one", "now".into(), false);
        d.acknowledge("one", "now".into(), true);
        let r = d.round.lock().unwrap();
        assert!(r.failed && r.pending.contains("two") && r.pending.len() == 1);
    }
}
